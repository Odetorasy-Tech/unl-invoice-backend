"""Receive payments: open invoices with suggested deductions, receipts, knock-off, payment-advice requests."""
from django.db import transaction
from django.utils import timezone
from rest_framework import serializers
from rest_framework.decorators import api_view
from rest_framework.response import Response

from api.lib import payment_report
from api.lib import receipts as rc
from api.lib.errors import ApiError
from api.lib.validate import currency_param, int_param, parse
from api.models import Client, ClientPaymentSettings, Receipt
from api.lib.list_export import exportable


class SettingsBody(serializers.Serializer):
    deductsVat = serializers.BooleanField()
    whtPercent = serializers.DecimalField(max_digits=6, decimal_places=3, min_value=0, max_value=100)
    ncdApplies = serializers.BooleanField()
    ncdPercent = serializers.DecimalField(max_digits=6, decimal_places=3, min_value=0, max_value=100)
    deductionBase = serializers.ChoiceField(choices=["MARKUP_ELSE_NET", "NET"])
    whtOn = serializers.ChoiceField(choices=["MARKUP", "REIM", "BOTH"], required=False, default="MARKUP")


class ItemBody(serializers.Serializer):
    type = serializers.ChoiceField(choices=list(rc.TYPES))
    id = serializers.IntegerField()
    deductVat = serializers.BooleanField(required=False, default=False)
    whtPercent = serializers.DecimalField(max_digits=6, decimal_places=3, min_value=0, max_value=100, required=False, default=0)
    whtOn = serializers.ChoiceField(choices=["MARKUP", "REIM", "BOTH"], required=False, allow_null=True)
    ncdPercent = serializers.DecimalField(max_digits=6, decimal_places=3, min_value=0, max_value=100, required=False, default=0)
    net = serializers.DecimalField(max_digits=20, decimal_places=2, required=False, allow_null=True)


class ReceiptBody(serializers.Serializer):
    clientId = serializers.IntegerField()
    currency = serializers.ChoiceField(choices=["NGN", "USD"])
    amount = serializers.DecimalField(max_digits=20, decimal_places=2, min_value=0.01)
    receivedDate = serializers.DateField()
    bankReference = serializers.CharField(required=False, allow_blank=True, default="")
    notes = serializers.CharField(required=False, allow_blank=True, default="")
    items = ItemBody(many=True, required=False)
    # knock off now (deductions known), or keep awaiting the payment advice
    knockOff = serializers.BooleanField(required=False, default=False)
    mode = serializers.ChoiceField(choices=["SETTLE", "ACTUAL"], required=False, default="SETTLE")
    paymentAdviceNumber = serializers.CharField(required=False, allow_blank=True, default="")
    requestAdvice = serializers.BooleanField(required=False, default=False)


class KnockOffBody(serializers.Serializer):
    items = ItemBody(many=True)
    mode = serializers.ChoiceField(choices=["SETTLE", "ACTUAL"])
    paymentAdviceNumber = serializers.CharField(required=False, allow_blank=True, default="")


class AdviceBody(serializers.Serializer):
    to = serializers.ListField(child=serializers.EmailField(), required=False)
    cc = serializers.ListField(child=serializers.EmailField(), required=False)
    subject = serializers.CharField(required=False, allow_blank=True)
    body = serializers.CharField(required=False, allow_blank=True)


def _client(client_id):
    if not Client.objects.filter(id=client_id).exists():
        raise ApiError("That client was not found. Refresh the page.", 404)


@api_view(["GET", "PUT"])
def payment_settings(request, client_id):
    _client(client_id)
    if request.method == "GET":
        return Response(rc.settings_json(rc.settings_for(client_id)))
    body = parse(SettingsBody, request.data)
    s, _ = ClientPaymentSettings.objects.get_or_create(client_id=client_id)
    s.deducts_vat, s.wht_percent = body["deductsVat"], body["whtPercent"]
    s.ncd_applies, s.ncd_percent = body["ncdApplies"], body["ncdPercent"]
    s.deduction_base, s.wht_on, s.updated_at = body["deductionBase"], body["whtOn"], timezone.now()
    s.save()
    return Response(rc.settings_json(s))


@api_view(["GET"])
def open_items(request):
    client_id = int_param(request.query_params.get("clientId"))
    if not client_id:
        raise ApiError("Pick the client.", 400)
    _client(client_id)
    currency = currency_param(request.query_params.get("currency"))
    return Response({
        "settings": rc.settings_json(rc.settings_for(client_id)),
        "items": rc.open_items(client_id, currency),
    })


@api_view(["GET", "POST"])
@exportable("receipts")
def receipts(request):
    if request.method == "GET":
        qs = Receipt.objects.order_by("-received_date", "-id")
        if status := request.query_params.get("status"):
            qs = qs.filter(status=status)
        if client_id := int_param(request.query_params.get("clientId")):
            qs = qs.filter(client_id=client_id)
        return Response([rc.receipt_json(r) for r in qs[:50000 if request.query_params.get("format") == "xlsx" else 200]])

    body = parse(ReceiptBody, request.data)
    _client(body["clientId"])
    items = [dict(i) for i in body.get("items") or []]
    if body["knockOff"] and not items:
        raise ApiError("Pick the invoices this money paid for.", 400)
    with transaction.atomic():  # holds the payment-ID lock until the payment is saved
        receipt = Receipt.objects.create(
            internal_id=payment_report.next_payment_id(body["receivedDate"]),
            client_id=body["clientId"], currency=body["currency"], amount=body["amount"],
            received_date=body["receivedDate"], bank_reference=body["bankReference"].strip(),
            notes=body["notes"], items=[{"type": i["type"], "id": i["id"]} for i in items],
            created_by_user_id=str(getattr(request.user, "id", "") or ""),
        )
    out = {"receipt": None, "result": None, "adviceSentTo": None}
    try:
        if body["knockOff"]:
            out["result"] = rc.knock_off(receipt, items, body["mode"], body["paymentAdviceNumber"].strip())
    except ApiError:
        receipt.delete()  # nothing half-saved
        raise
    if body["requestAdvice"] and not body["knockOff"]:
        try:
            out["adviceSentTo"] = rc.request_advice(receipt, request.user)
        except ApiError as exc:
            out["adviceError"] = str(exc.detail)
    out["receipt"] = rc.receipt_json(receipt)
    return Response(out, status=201)


def _receipt(receipt_id):
    r = Receipt.objects.filter(id=receipt_id).first()
    if not r:
        raise ApiError("That payment was not found. Refresh the page.", 404)
    return r


@api_view(["GET", "DELETE"])
def receipt_item(request, receipt_id):
    r = _receipt(receipt_id)
    if request.method == "GET":
        return Response(rc.receipt_json(r))
    if r.status == "ALLOCATED":
        raise ApiError("Undo the knock-off first, then delete.", 400)
    r.delete()
    return Response(status=204)


@api_view(["POST"])
def receipt_knock_off(request, receipt_id):
    r = _receipt(receipt_id)
    if r.status == "ALLOCATED":
        raise ApiError("This payment is already knocked off. Undo it first to change it.", 400)
    body = parse(KnockOffBody, request.data)
    result = rc.knock_off(r, [dict(i) for i in body["items"]], body["mode"], body["paymentAdviceNumber"].strip())
    return Response({"receipt": rc.receipt_json(r), "result": result})


@api_view(["POST"])
def receipt_undo(request, receipt_id):
    r = _receipt(receipt_id)
    if r.status != "ALLOCATED":
        raise ApiError("This payment is not knocked off.", 400)
    rc.undo(r)
    return Response(rc.receipt_json(r))


@api_view(["GET", "POST"])
def receipt_advice(request, receipt_id):
    """GET: the email that would go out. POST: send it (to/cc/subject/body may be changed)."""
    r = _receipt(receipt_id)
    if request.method == "GET":
        return Response(rc.advice_email(r, request.user))
    body = parse(AdviceBody, request.data)
    sent_to = rc.request_advice(r, request.user, body.get("to"), body.get("cc"), body.get("subject"), body.get("body"))
    return Response({"sentTo": sent_to, "receipt": rc.receipt_json(r)})


# ---------------------------------------------------------------- payment detail and report

def _xlsx(data: bytes, filename: str):
    from django.http import HttpResponse

    resp = HttpResponse(data, content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    resp["Content-Disposition"] = f'attachment; filename="{filename}"'
    return resp


def _pdf(data: bytes, filename: str):
    from django.http import HttpResponse

    resp = HttpResponse(data, content_type="application/pdf")
    resp["Content-Disposition"] = f'inline; filename="{filename}"'
    return resp


def _day(value, name):
    from datetime import date

    try:
        return date.fromisoformat(value[:10]) if value else None
    except ValueError:
        raise ApiError(f"{name} must be a date (YYYY-MM-DD).", 400)


@api_view(["GET"])
def receipt_detail(request, receipt_id):
    """One payment: what came in, what it paid, and what the client withheld (VAT, WHT, NCD, other). ?format=xlsx|pdf"""
    r = _receipt(receipt_id)
    data = payment_report.detail(r)
    if request.query_params.get("format") == "pdf":
        from api.reports.payment_pdf import payment_record_pdf

        return _pdf(payment_record_pdf(data), f"Payment_{data['internalId']}.pdf")
    if request.query_params.get("format") == "xlsx":
        one = {"payments": [{
            "paymentId": data["internalId"], "date": data["receivedDate"], "bankReference": data["bankReference"],
            "adviceNumbers": ", ".join(a["clientAdviceNumber"] or a["internalId"] for a in data["advices"]),
            "currency": data["currency"], "lines": data["lines"],
        }], "totals": {data["currency"]: {"count": 1, **data["totals"]}}}
        return _xlsx(payment_report.workbook(one, f"Payment {data['internalId']}"), f"Payment_{data['internalId']}.xlsx")
    return Response(data)


@api_view(["GET"])
def payment_report_view(request):
    """Payments between two dates: ?from=&to=&clientId=&currency=&format=xlsx|pdf (from/to = date of payment)."""
    p = request.query_params
    date_from, date_to = _day(p.get("from"), "from"), _day(p.get("to"), "to")
    if date_from and date_to and date_to < date_from:
        raise ApiError("The end date is before the start date.", 400)
    data = payment_report.report(date_from=date_from, date_to=date_to, client_id=int_param(p.get("clientId")),
                                 currency=currency_param(p.get("currency")))
    span = f"{date_from or 'start'}_to_{date_to or timezone.localdate()}"
    if p.get("format") == "xlsx":
        return _xlsx(payment_report.workbook(data, "Payment report"), f"Payment_report_{span}.xlsx")
    if p.get("format") == "pdf":
        from api.reports.payment_pdf import payment_report_pdf

        bits = []
        if int_param(p.get("clientId")):
            c = Client.objects.filter(id=int_param(p.get("clientId"))).first()
            bits.append(c.name if c else "")
        if currency_param(p.get("currency")):
            bits.append(f"{currency_param(p.get('currency'))} only")
        return _pdf(payment_report_pdf(data, "  ·  ".join(b for b in bits if b)), f"Payment_report_{span}.pdf")
    return Response(data)
