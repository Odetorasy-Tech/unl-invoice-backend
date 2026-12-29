from django.db import IntegrityError, transaction
from django.db.models import Sum
from django.utils import timezone
from rest_framework import serializers
from rest_framework.decorators import api_view
from rest_framework.response import Response

from api.lib.calc import D
from api.lib.errors import ApiError
from api.lib.rows import row
from api.lib.serial import dec
from api.lib.users import resolve_prepared_by
from api.lib.validate import Nullable, int_param, parse
from api.models import Client, DebitNote, DebitNotePayment

from .invoices import PaymentBody, payment_fields, serialize_payment


class DebitNoteBody(serializers.Serializer):
    clientId = serializers.IntegerField()
    date = serializers.CharField()
    description = serializers.CharField(allow_blank=True)
    amount = serializers.FloatField()
    currency = serializers.ChoiceField(choices=["NGN", "USD"])
    preparedBy = Nullable.str()
    debitNoteNumber = Nullable.str()


class DebitTrackingBody(serializers.Serializer):
    sentDate = Nullable.str()
    rejectedDate = Nullable.str()
    resubmittedDate = Nullable.str()
    paid = Nullable.bool()
    paidDate = Nullable.str()


def serialize(dn: DebitNote, client: Client | None = None) -> dict:
    client = client or Client.objects.filter(id=dn.client_id).first()
    data = row(dn)
    data["clientCode"] = client.code if client else None
    data["clientName"] = client.name if client else None
    return data


def next_number(client_code: str) -> str:
    """'UNL/{CODE}/{YY}{MM}' + next 2-digit sequence for this client and month."""
    now = timezone.localtime()
    prefix = f"UNL/{client_code}/{now:%y%m}"
    seqs = []
    for number in DebitNote.objects.filter(debit_note_number__startswith=prefix).values_list(
        "debit_note_number", flat=True
    ):
        tail = number[len(prefix):]
        if tail.isdigit():
            seqs.append(int(tail))
    return f"{prefix}{str((max(seqs) + 1) if seqs else 1).zfill(2)}"


@api_view(["GET"])
def next_debit_number(request):
    client = Client.objects.filter(id=int_param(request.query_params.get("clientId"))).first()
    if not client:
        raise ApiError("Client not found", 404)
    return Response({"debitNoteNumber": next_number(client.code)})


@api_view(["GET", "POST"])
def debit_notes(request):
    if request.method == "GET":
        qs = DebitNote.objects.order_by("-created_at")
        client_id = int_param(request.query_params.get("clientId"))
        if client_id:
            qs = qs.filter(client_id=client_id)
        if request.query_params.get("paid") in ("true", "false"):
            qs = qs.filter(paid=request.query_params["paid"] == "true")
        clients = {c.id: c for c in Client.objects.all()}
        return Response([serialize(d, clients.get(d.client_id)) for d in qs])

    body = parse(DebitNoteBody, request.data)
    client = Client.objects.filter(id=body["clientId"]).first()
    if not client:
        raise ApiError("Unknown client", 400)
    prepared = resolve_prepared_by(request.user, body.get("preparedBy"))
    number = body.get("debitNoteNumber") or next_number(client.code)
    for attempt in range(5):
        try:
            with transaction.atomic():
                dn = DebitNote.objects.create(
                    debit_note_number=number,
                    client_id=client.id,
                    date=body["date"],
                    description=body["description"],
                    amount=dec(body["amount"]),
                    currency=body["currency"],
                    paid=False,
                    **prepared,
                )
            return Response(serialize(dn, client), status=201)
        except IntegrityError:
            if attempt == 4:
                raise
            number = next_number(client.code)  # two saves raced for the same number
    raise ApiError("Bad request", 400)


@api_view(["GET", "PUT", "DELETE"])
def debit_note_item(request, debit_note_id):
    if request.method == "DELETE":
        DebitNote.objects.filter(id=debit_note_id).delete()
        return Response(status=204)
    dn = DebitNote.objects.filter(id=debit_note_id).first()
    if not dn:
        raise ApiError("Not found", 404)
    if request.method == "GET":
        return Response(serialize(dn))
    body = parse(DebitNoteBody, request.data)
    if body.get("debitNoteNumber"):
        dn.debit_note_number = body["debitNoteNumber"]
    dn.client_id = body["clientId"]
    dn.date = body["date"]
    dn.description = body["description"]
    dn.amount = dec(body["amount"])
    dn.currency = body["currency"]
    if "preparedBy" in body:
        for k, v in resolve_prepared_by(request.user, body.get("preparedBy")).items():
            setattr(dn, k, v)
    dn.updated_at = timezone.now()
    dn.save()
    return Response(serialize(dn))


@api_view(["PATCH"])
def tracking(request, debit_note_id):
    body = parse(DebitTrackingBody, request.data)
    dn = DebitNote.objects.filter(id=debit_note_id).first()
    if not dn:
        raise ApiError("Not found", 404)
    for src, dst in (("sentDate", "sent_date"), ("rejectedDate", "rejected_date"), ("resubmittedDate", "resubmitted_date")):
        if src in body:
            setattr(dn, dst, body[src])
    if body.get("paid") is not None:
        dn.paid = body["paid"]
        dn.paid_date = body.get("paidDate") if body["paid"] else None
    dn.updated_at = timezone.now()
    dn.save()
    return Response(serialize(dn))


@api_view(["GET", "POST"])
def payments(request, debit_note_id):
    if request.method == "GET":
        qs = DebitNotePayment.objects.filter(debit_note_id=debit_note_id).order_by("-payment_date")
        return Response([serialize_payment(p) for p in qs])
    body = parse(PaymentBody, request.data)
    dn = DebitNote.objects.filter(id=debit_note_id).first()
    if not dn:
        raise ApiError("Not found", 404)
    with transaction.atomic():
        payment = DebitNotePayment.objects.create(debit_note_id=debit_note_id, **payment_fields(body))
        all_payments = DebitNotePayment.objects.filter(debit_note_id=debit_note_id)
        received = all_payments.aggregate(s=Sum("gross_amount"))["s"] or 0
        dn.paid = D(received) >= D(dn.amount)
        dn.paid_date = max(p.payment_date for p in all_payments) if dn.paid else None
        dn.updated_at = timezone.now()
        dn.save(update_fields=["paid", "paid_date", "updated_at"])
        from api.lib import payment_advices

        payment_advices.record_document_payment("DEBIT_NOTE", dn, payment, request.user)  # every payment gets a PA number
    return Response(serialize_payment(payment), status=201)
