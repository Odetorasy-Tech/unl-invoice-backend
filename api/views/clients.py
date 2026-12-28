from django.db import transaction
from django.utils import timezone
from rest_framework import serializers
from rest_framework.decorators import api_view
from rest_framework.response import Response

from api.lib import business
from api.lib import banks
from api.lib.errors import ApiError
from api.lib.rows import row
from api.lib.validate import parse
from api.models import BankAccount, Client, ClientDefaultBankAccount


class ClientBody(serializers.Serializer):
    code = serializers.CharField(min_length=1)
    name = serializers.CharField(min_length=1)
    paymentTermsDays = serializers.IntegerField(min_value=0)
    addressLines = serializers.ListField(child=serializers.CharField(allow_blank=True), required=False)
    usesWcc = serializers.BooleanField(required=False)
    usesCateringBreakdown = serializers.BooleanField(required=False)
    usesRigRateBreakdown = serializers.BooleanField(required=False)
    wccVendorNumber = serializers.CharField(required=False, allow_null=True, allow_blank=True)
    wccAgreementNo = serializers.CharField(required=False, allow_null=True, allow_blank=True)
    # invoice layout and form defaults (keys in api/lib/business.py CLIENT_DEFAULTS)
    invoiceProfile = serializers.DictField(required=False)

    def validate_invoiceProfile(self, value):
        from api.lib.business import CLIENT_DEFAULTS

        unknown = set(value) - set(CLIENT_DEFAULTS)
        if unknown:
            raise serializers.ValidationError(f"Unknown invoice settings: {', '.join(sorted(unknown))}")
        return value

    def validate(self, data):
        if data.get("usesCateringBreakdown") is True and data.get("usesWcc") is not True:
            raise serializers.ValidationError("usesCateringBreakdown requires usesWcc to be enabled")
        return data


FIELD_MAP = {
    "code": "code",
    "name": "name",
    "paymentTermsDays": "payment_terms_days",
    "addressLines": "address_lines",
    "usesWcc": "uses_wcc",
    "usesCateringBreakdown": "uses_catering_breakdown",
    "usesRigRateBreakdown": "uses_rig_rate_breakdown",
    "wccVendorNumber": "wcc_vendor_number",
    "wccAgreementNo": "wcc_agreement_no",
    "invoiceProfile": "invoice_profile",
}


def serialize(client, defaults=None):
    data = row(client)
    data["invoiceProfile"] = business.client_profile(client)  # stored values + defaults for missing ones
    data["defaultBankAccounts"] = defaults if defaults is not None else banks.client_defaults(client.id)
    return data


@api_view(["GET", "POST"])
def clients(request):
    if request.method == "GET":
        all_defaults = {}
        for d in ClientDefaultBankAccount.objects.all():
            all_defaults.setdefault(d.client_id, {"NGN": None, "USD": None})[d.currency] = d.bank_account_id
        return Response(
            [
                serialize(c, all_defaults.get(c.id, {"NGN": None, "USD": None}))
                for c in Client.objects.order_by("name")
            ]
        )

    body = parse(ClientBody, request.data)
    client = Client(created_at=timezone.now())
    for src, dst in FIELD_MAP.items():
        if src in body:
            setattr(client, dst, body[src])
    client.save(force_insert=True)
    return Response(serialize(client), status=201)


@api_view(["PUT"])
def client_detail(request, client_id):
    body = parse(ClientBody, request.data)
    client = Client.objects.filter(id=client_id).first()
    if not client:
        raise ApiError("Not found", 404)
    for src, dst in FIELD_MAP.items():
        if src in body:
            setattr(client, dst, body[src])
    # Breakdown flags only make sense with WCC on; switching WCC off clears them.
    client.uses_catering_breakdown = bool(body.get("usesWcc")) and bool(body.get("usesCateringBreakdown"))
    client.uses_rig_rate_breakdown = bool(body.get("usesWcc")) and bool(body.get("usesRigRateBreakdown"))
    old_terms = Client.objects.filter(id=client.id).values_list("payment_terms_days", flat=True).first()
    client.updated_at = timezone.now()
    client.save()
    if old_terms != client.payment_terms_days:
        _refresh_due_dates(client)
    return Response(serialize(client))


def _refresh_due_dates(client):
    """New default payment terms: unpaid invoices that follow the default get their due date moved."""
    from api.lib import due_dates
    from api.models import Invoice, LocationInvoice

    for model in (Invoice, LocationInvoice):
        for doc in model.objects.filter(client_id=client.id, paid=False, payment_terms_days__isnull=True):
            new = due_dates.due_date(doc, client)
            if new and new != doc.due_date:
                doc.due_date = new
                doc.save(update_fields=["due_date"])


class DefaultBanksBody(serializers.Serializer):
    NGN = serializers.IntegerField(required=False, allow_null=True)
    USD = serializers.IntegerField(required=False, allow_null=True)


@api_view(["GET", "PUT"])
def client_default_banks(request, client_id):
    """
    NEW. Default bank account per currency for a client.
    PUT {"NGN": <bankAccountId|null>, "USD": <bankAccountId|null>}; a key left
    out is unchanged, null removes that default.
    """
    if not Client.objects.filter(id=client_id).exists():
        raise ApiError("Client not found", 404)

    if request.method == "PUT":
        body = parse(DefaultBanksBody, request.data)
        with transaction.atomic():
            for currency in ("NGN", "USD"):
                if currency not in body:
                    continue
                bank_id = body[currency]
                if bank_id is None:
                    ClientDefaultBankAccount.objects.filter(client_id=client_id, currency=currency).delete()
                    continue
                account = BankAccount.objects.filter(id=bank_id).first()
                if not account:
                    raise ApiError(f"Bank account {bank_id} not found", 400)
                if account.currency != currency:
                    raise ApiError(
                        f"Bank account currency ({account.currency}) does not match the default being set ({currency})",
                        400,
                    )
                obj, created = ClientDefaultBankAccount.objects.get_or_create(
                    client_id=client_id,
                    currency=currency,
                    defaults={"bank_account_id": bank_id, "created_at": timezone.now()},
                )
                if not created:
                    obj.bank_account_id = bank_id
                    obj.updated_at = timezone.now()
                    obj.save(update_fields=["bank_account_id", "updated_at"])

    return Response(banks.client_defaults(client_id))
