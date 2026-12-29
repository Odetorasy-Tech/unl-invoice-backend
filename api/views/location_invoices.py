import time
import uuid

from django.db import transaction
from django.db.models import Sum
from django.utils import timezone
from rest_framework import serializers
from rest_framework.decorators import api_view
from rest_framework.response import Response

from api.lib import business, numbering
from api.lib import banks, due_dates
from api.lib import service_entries as se_lib
from api.lib.calc import (
    D,
    calc_catering_line,
    calc_rate_line,
    calc_splits,
    sum_amounts,
    to_json_numbers,
)
from api.lib.errors import ApiError
from api.lib.rows import row
from api.lib.serial import num0
from api.lib.users import resolve_prepared_by
from api.lib.validate import Nullable, int_param, parse
from api.models import (
    CATERING_CATEGORIES,
    BankAccount,
    Client,
    Location,
    LocationCateringPrice,
    LocationInvoice,
    LocationInvoiceCateringLine,
    LocationInvoicePayment,
    LocationInvoiceRateLine,
    LocationPaymentSplit,
    LocationRate,
)

from .invoices import PaymentBody, apply_tracking, payment_fields, serialize_payment


class RateHoursBody(serializers.Serializer):
    rateId = serializers.IntegerField()
    hoursWorked = serializers.FloatField(required=False)
    billableDays = serializers.FloatField(required=False)


class CateringQtyBody(serializers.Serializer):
    category = serializers.ChoiceField(choices=CATERING_CATEGORIES)
    quantity = serializers.FloatField()


class PreviewBody(serializers.Serializer):
    locationId = serializers.IntegerField()
    kind = serializers.ChoiceField(choices=["RIG_RATE", "CATERING"])
    seNumber = Nullable.str()
    poNumber = Nullable.str()
    period = serializers.CharField(allow_blank=True)
    invoiceDate = serializers.CharField(allow_blank=True)
    rateHours = RateHoursBody(many=True, required=False)
    cateringQuantities = CateringQtyBody(many=True, required=False)


class CreateBody(PreviewBody):
    preparedBy = Nullable.str()
    invoiceNumber = Nullable.str()
    # own payment terms (days); empty = the client's default
    paymentTermsDays = serializers.IntegerField(required=False, allow_null=True, min_value=0, max_value=3650)


class UpdateBody(serializers.Serializer):
    period = serializers.CharField(allow_blank=True)
    invoiceDate = serializers.CharField(allow_blank=True)
    kind = serializers.ChoiceField(choices=["RIG_RATE", "CATERING"])
    seNumber = Nullable.str()
    poNumber = Nullable.str()
    preparedBy = Nullable.str()
    invoiceNumber = Nullable.str()
    rateHours = RateHoursBody(many=True, required=False)
    cateringQuantities = CateringQtyBody(many=True, required=False)
    paymentTermsDays = serializers.IntegerField(required=False, allow_null=True, min_value=0, max_value=3650)


class LocationTrackingBody(serializers.Serializer):
    sentDate = Nullable.str()
    rejectedDate = Nullable.str()
    resubmittedDate = Nullable.str()
    posted = Nullable.bool()
    paid = Nullable.bool()
    paymentAdviceNumber = Nullable.str()
    sapSalesOrderNumber = Nullable.str()
    sapInvoiceNumber = Nullable.str()


# ---------------------------------------------------------------- calculation


def _currency_bank(currency, raw_splits, bank_accounts, client_id):
    """
    Bank for a currency paid 100% to one account:
    1. an explicit CURRENCY split for that currency on the location,
    2. NEW: the client's default bank account for that currency,
    3. the first active (then any) bank account in that currency.
    """
    by_id = {b.id: b for b in bank_accounts}
    explicit = next((s for s in raw_splits if s.split_type == "CURRENCY" and s.payable_in == currency), None)
    if explicit and explicit.bank_account_id in by_id:
        return by_id[explicit.bank_account_id]
    default = banks.client_default(client_id, currency)
    if default:
        return default
    return next((b for b in bank_accounts if b.currency == currency and b.active), None) or next(
        (b for b in bank_accounts if b.currency == currency), None
    )


def compute_invoice(location_id, kind, rate_hours=None, catering_quantities=None, period=None):
    """Shared by preview, create and update. Reads only; never writes."""
    for rh in rate_hours or []:
        if rh.get("hoursWorked") is not None and rh.get("billableDays") is not None:
            raise ApiError(
                f"Rate {rh['rateId']}: hoursWorked and billableDays cannot both be provided — choose one.", 400
            )

    location = Location.objects.filter(id=location_id).first()
    if not location:
        raise ApiError("Location not found", 400)
    client = Client.objects.filter(id=location.client_id).first()
    raw_splits = list(LocationPaymentSplit.objects.filter(location_id=location.id))
    bank_accounts = list(BankAccount.objects.all())
    by_id = {b.id: b for b in bank_accounts}
    warnings = []

    lines = {"USD": {"rate": [], "catering": []}, "NGN": {"rate": [], "catering": []}}
    share = location.company_share_percent

    if kind == "RIG_RATE":
        ids = [rh["rateId"] for rh in rate_hours or []]
        rates = {r.id: r for r in LocationRate.objects.filter(id__in=ids)}
        for rh in rate_hours or []:
            rate = rates.get(rh["rateId"])
            if not rate:
                raise ApiError(f"Rate {rh['rateId']} not found", 400)
            for currency, daily in (("USD", rate.usd_daily_rate), ("NGN", rate.ngn_daily_rate)):
                if D(daily) > 0:
                    line = calc_rate_line(
                        rate.id, rate.name, daily, share, rh.get("hoursWorked"), rh.get("billableDays")
                    )
                    line["currency"] = currency
                    lines[currency]["rate"].append(line)
    else:
        prices = {p.category: p for p in LocationCateringPrice.objects.filter(location_id=location.id)}
        for cq in catering_quantities or []:
            price = prices.get(cq["category"])
            if not price:
                raise ApiError(f"Catering category {cq['category']} not found", 400)
            for currency, unit in (("USD", price.usd_daily_rate), ("NGN", price.ngn_daily_rate)):
                if D(unit) > 0:
                    line = calc_catering_line(cq["category"], unit, cq["quantity"])
                    line["currency"] = currency
                    lines[currency]["catering"].append(line)

    present = [c for c in ("USD", "NGN") if lines[c]["rate"] or lines[c]["catering"]]
    if not present:
        return location, client, [], ["No billable rate or catering lines were provided."]

    # Billing the same activity in both currencies: simpler rate-line descriptions.
    if len(present) == 2 and kind == "RIG_RATE":
        for c in present:
            for line in lines[c]["rate"]:
                line["description"] = f"{line['rateName']} for {period or ''}"

    splits_out = []
    for currency in present:
        rate_lines, catering_lines = lines[currency]["rate"], lines[currency]["catering"]
        sub_total = sum_amounts([l["amount"] for l in rate_lines + catering_lines])
        percent_splits = [s for s in raw_splits if s.split_type == "PERCENT" and s.payable_in == currency]

        if percent_splits:
            total = sum_amounts([s.percent or 0 for s in percent_splits])
            if total != 100:
                warnings.append(
                    f"Percentage payment splits for {currency} must total 100%. Current total: {float(total):g}%."
                )
                continue
            bad = False
            for s in percent_splits:
                bank = by_id.get(s.bank_account_id)
                if not bank:
                    warnings.append("Payment split references a bank account that no longer exists.")
                    bad = True
                elif bank.currency != s.payable_in:
                    warnings.append(
                        f"Payment split payable currency ({s.payable_in}) does not match its bank account's currency ({bank.currency})."
                    )
                    bad = True
            if bad:
                continue
            computed = calc_splits(
                sub_total, [{"bankAccountId": s.bank_account_id, "percent": s.percent or 0} for s in percent_splits],
                business.vat_rate(),
            )
        else:
            bank = _currency_bank(currency, raw_splits, bank_accounts, location.client_id)
            if not bank:
                warnings.append(
                    f"This invoice includes {currency} amounts but no {currency} bank account is configured. "
                    "Add one in Settings before creating this invoice."
                )
                continue
            by_id.setdefault(bank.id, bank)
            computed = calc_splits(sub_total, [{"bankAccountId": bank.id, "percent": 100}], business.vat_rate())

        for s in computed:
            account = by_id.get(s["bankAccountId"])
            splits_out.append(
                {
                    **s,
                    "bankName": account.bank_name if account else "Unknown",
                    "accountNumber": account.account_number if account else "",
                    "currency": currency,
                    "rateLines": rate_lines,
                    "cateringLines": catering_lines,
                    "subTotal": sub_total,
                }
            )

    if warnings:
        return location, client, [], warnings
    return location, client, splits_out, warnings


def _preview_json(splits):
    out = []
    for s in splits:
        s = dict(s)
        s["rateLines"] = [{k: v for k, v in l.items() if k != "currency"} for l in s["rateLines"]]
        s["cateringLines"] = [{k: v for k, v in l.items() if k != "currency"} for l in s["cateringLines"]]
        out.append(to_json_numbers(s))
    return out


# ---------------------------------------------------------------- serialization


def serialize_location_invoice(inv):
    data = row(inv)
    data["splitPercent"] = None if inv.split_percent is None else float(inv.split_percent)
    return data


def serialize_rate_line(l):
    return {
        "rateId": 0,
        "rateName": l.rate_name,
        "dailyRate": num0(l.daily_rate),
        "hoursWorked": num0(l.hours_worked),
        "days": num0(l.days),
        "companySharePercent": num0(l.company_share_percent),
        "billableDays": num0(l.billable_days),
        "amount": num0(l.amount),
    }


def serialize_catering_line(l):
    return {"category": l.category, "unitPrice": num0(l.unit_price), "quantity": l.quantity, "amount": num0(l.amount)}


def detail(inv):
    data = serialize_location_invoice(inv)
    data["rateLines"] = (
        [serialize_rate_line(l) for l in LocationInvoiceRateLine.objects.filter(location_invoice_id=inv.id).order_by("id")]
        if inv.kind == "RIG_RATE"
        else []
    )
    data["cateringLines"] = (
        [
            serialize_catering_line(l)
            for l in LocationInvoiceCateringLine.objects.filter(location_invoice_id=inv.id).order_by("id")
        ]
        if inv.kind == "CATERING"
        else []
    )
    return data


def _old_line_products(invoice_id):
    """{(kind, index, name): sap product} of the lines before an edit, so a picked product survives it."""
    keep = {}
    for n, line in enumerate(LocationInvoiceRateLine.objects.filter(location_invoice_id=invoice_id).order_by("id")):
        if line.sap_product:
            keep[("R", n, line.rate_name)] = line.sap_product
    for n, line in enumerate(LocationInvoiceCateringLine.objects.filter(location_invoice_id=invoice_id).order_by("id")):
        if line.sap_product:
            keep[("C", n, line.category)] = line.sap_product
    return keep


def _write_lines(invoice_id, split, keep=None):
    keep = keep or {}
    LocationInvoiceRateLine.objects.bulk_create(
        [
            LocationInvoiceRateLine(
                location_invoice_id=invoice_id,
                rate_name=l["rateName"],
                currency=l.get("currency", split["currency"]),
                daily_rate=l["dailyRate"],
                hours_worked=l["hoursWorked"],
                days=l["days"],
                company_share_percent=l["companySharePercent"],
                billable_days=l["billableDays"],
                amount=l["amount"],
                sap_product=keep.get(("R", n, l["rateName"])),
            )
            for n, l in enumerate(split["rateLines"])
        ]
    )
    LocationInvoiceCateringLine.objects.bulk_create(
        [
            LocationInvoiceCateringLine(
                location_invoice_id=invoice_id,
                category=l["category"],
                currency=l.get("currency", split["currency"]),
                unit_price=l["unitPrice"],
                quantity=l["quantity"],
                amount=l["amount"],
                sap_product=keep.get(("C", n, l["category"])),
            )
            for n, l in enumerate(split["cateringLines"])
        ]
    )


# ---------------------------------------------------------------- endpoints


@api_view(["POST"])
def preview(request):
    body = parse(PreviewBody, request.data)
    _, _, splits, warnings = compute_invoice(
        body["locationId"], body["kind"], body.get("rateHours"), body.get("cateringQuantities"), body.get("period")
    )
    return Response({"splits": _preview_json(splits), "warnings": warnings})


@api_view(["GET", "POST"])
def location_invoices(request):
    if request.method == "GET":
        qs = LocationInvoice.objects.order_by("-created_at")
        location_id = int_param(request.query_params.get("locationId"))
        if location_id:
            qs = qs.filter(location_id=location_id)
        if request.query_params.get("kind") in ("RIG_RATE", "CATERING"):
            qs = qs.filter(kind=request.query_params["kind"])
        batch = request.query_params.get("splitBatchId")
        if batch:
            qs = qs.filter(split_batch_id=batch)
        return Response([serialize_location_invoice(i) for i in qs])

    body = parse(CreateBody, request.data)
    location, client, splits, warnings = compute_invoice(
        body["locationId"], body["kind"], body.get("rateHours"), body.get("cateringQuantities"), body.get("period")
    )
    if not splits or warnings:
        raise ApiError("Cannot generate invoices", 400, {"warnings": warnings})

    prepared = resolve_prepared_by(request.user, body.get("preparedBy"))
    batch = str(uuid.uuid4())
    prefix = "RR" if body["kind"] == "RIG_RATE" else "CAT"
    client_code = client.code if client else "LOC"
    custom = [n.strip() for n in (body.get("invoiceNumber") or "").split(",")] if body.get("invoiceNumber") else []
    seq = str(int(time.time() * 1000))[-6:]

    created = []
    with transaction.atomic():
        numbering.guard([c for c in custom if c])
        for i, split in enumerate(splits):
            if i < len(custom) and custom[i]:
                number = custom[i]
            else:
                number = f"{client_code}-{prefix}-{seq}-{i + 1}" if len(splits) > 1 else f"{client_code}-{prefix}-{seq}"
            account = BankAccount.objects.filter(id=split["bankAccountId"]).first()
            if body.get("seNumber"):
                se_lib.ensure(body["seNumber"], client_id=location.client_id, po_number=body.get("poNumber"))
            inv = LocationInvoice.objects.create(
                invoice_number=number,
                kind=body["kind"],
                location_id=location.id,
                location_name=location.name,
                client_id=location.client_id,
                client_name=client.name if client else "",
                period=body["period"],
                se_number=body.get("seNumber"),
                po_number=body.get("poNumber"),
                prepared_by=prepared["prepared_by"],
                prepared_by_position=prepared["prepared_by_position"],
                prepared_by_signature=prepared["prepared_by_signature"],
                invoice_date=body["invoiceDate"],
                currency=split["currency"],
                split_batch_id=batch,
                split_percent=split["percent"],
                bank_account_id=split["bankAccountId"],
                bank_account_snapshot=banks.snapshot(account) if account else {},
                sub_total=split["subTotal"],
                split_amount=split["splitAmount"],
                vat=split["vat"],
                vat_rate=business.vat_rate(),
                total=split["total"],
                posted=False,
                paid=False,
            )
            _write_lines(inv.id, split)
            inv.payment_terms_days = body.get("paymentTermsDays")
            due_dates.refresh(inv, client)
            inv.save(update_fields=["payment_terms_days", "due_date"])
            created.append(inv)
    return Response([detail(i) for i in created], status=201)


@api_view(["GET", "PATCH", "DELETE"])
def location_invoice_item(request, invoice_id):
    if request.method == "DELETE":
        LocationInvoice.objects.filter(id=invoice_id).delete()
        return Response(status=204)
    inv = LocationInvoice.objects.filter(id=invoice_id).first()
    if not inv:
        raise ApiError("Not found", 404)
    if request.method == "GET":
        return Response(detail(inv))

    body = parse(UpdateBody, request.data)
    _, _, splits, warnings = compute_invoice(
        inv.location_id, body["kind"], body.get("rateHours"), body.get("cateringQuantities"), body.get("period") or inv.period
    )
    if not splits or warnings:
        raise ApiError("Cannot recalculate invoice", 400, {"warnings": warnings})
    match = next((s for s in splits if s["bankAccountId"] == inv.bank_account_id and s["currency"] == inv.currency), None)
    if not match:
        raise ApiError(
            "Could not map recalculated amounts to the existing invoice currency and bank account.", 400
        )

    with transaction.atomic():
        inv.period = body["period"]
        inv.invoice_date = body["invoiceDate"]
        inv.kind = body["kind"]
        inv.currency = match["currency"]
        inv.se_number = body.get("seNumber")
        inv.po_number = body.get("poNumber")
        if inv.se_number:
            se_lib.ensure(inv.se_number, client_id=inv.client_id, po_number=inv.po_number)
        if "preparedBy" in body:
            p = resolve_prepared_by(request.user, body.get("preparedBy"))
            inv.prepared_by = p["prepared_by"]
            inv.prepared_by_position = p["prepared_by_position"]
            inv.prepared_by_signature = p["prepared_by_signature"]
        inv.sub_total = match["subTotal"]
        inv.split_amount = match["splitAmount"]
        inv.vat = match["vat"]
        inv.total = match["total"]
        if body.get("invoiceNumber") and body["invoiceNumber"] != inv.invoice_number:
            numbering.guard([body["invoiceNumber"]], exclude_location_id=inv.id)
            inv.invoice_number = body["invoiceNumber"]
        if "paymentTermsDays" in body:
            inv.payment_terms_days = body.get("paymentTermsDays")
        due_dates.refresh(inv, Client.objects.filter(id=inv.client_id).first())
        inv.updated_at = timezone.now()
        inv.save()
        keep = _old_line_products(inv.id)
        LocationInvoiceRateLine.objects.filter(location_invoice_id=inv.id).delete()
        LocationInvoiceCateringLine.objects.filter(location_invoice_id=inv.id).delete()
        _write_lines(inv.id, match, keep)
    return Response(detail(inv))


@api_view(["PATCH"])
def tracking(request, invoice_id):
    body = parse(LocationTrackingBody, request.data)
    inv = LocationInvoice.objects.filter(id=invoice_id).first()
    if not inv:
        raise ApiError("Not found", 404)
    client = Client.objects.filter(id=inv.client_id).first()
    apply_tracking(inv, body, client)
    return Response(detail(inv))


@api_view(["GET", "POST"])
def payments(request, invoice_id):
    if request.method == "GET":
        qs = LocationInvoicePayment.objects.filter(location_invoice_id=invoice_id).order_by("-payment_date")
        return Response([serialize_payment(p) for p in qs])
    body = parse(PaymentBody, request.data)
    inv = LocationInvoice.objects.filter(id=invoice_id).first()
    if not inv:
        raise ApiError("Not found", 404)
    with transaction.atomic():
        payment = LocationInvoicePayment.objects.create(location_invoice_id=invoice_id, **payment_fields(body))
        settled = (
            LocationInvoicePayment.objects.filter(location_invoice_id=invoice_id).aggregate(s=Sum("gross_amount"))["s"]
            or 0
        )
        inv.paid = D(settled) >= D(inv.total)
        inv.updated_at = timezone.now()
        inv.save(update_fields=["paid", "updated_at"])
        from api.lib import payment_advices

        payment_advices.record_document_payment("LOCATION_INVOICE", inv, payment, request.user)  # every payment gets a PA number
    return Response(serialize_payment(payment), status=201)
