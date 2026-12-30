"""Payment advices (our own ID PA-2026-0001): every payment has one. Log, list, edit, cancel."""
from django.utils import timezone
from rest_framework import serializers
from rest_framework.decorators import api_view
from rest_framework.response import Response

from api.lib import payment_advices as pa
from api.lib.errors import ApiError
from api.lib.validate import int_param, parse
from api.models import PaymentAdvice
from api.lib.list_export import exportable


class ItemBody(serializers.Serializer):
    documentType = serializers.ChoiceField(choices=list(pa.DOC_MODELS))
    documentId = serializers.IntegerField()
    gross = serializers.DecimalField(max_digits=20, decimal_places=2)
    vat = serializers.DecimalField(max_digits=20, decimal_places=2, required=False, default=0)  # VAT withheld
    wht = serializers.DecimalField(max_digits=20, decimal_places=2, required=False, default=0)
    ncd = serializers.DecimalField(max_digits=20, decimal_places=2, required=False, default=0)
    net = serializers.DecimalField(max_digits=20, decimal_places=2, required=False, allow_null=True)


class AdviceBody(serializers.Serializer):
    clientId = serializers.IntegerField()
    clientAdviceNumber = serializers.CharField(required=False, allow_blank=True, default="")
    adviceDate = serializers.DateField(required=False, allow_null=True)
    currency = serializers.ChoiceField(choices=["USD", "NGN"])
    notes = serializers.CharField(required=False, allow_blank=True, default="")
    items = ItemBody(many=True)


class AdviceDetailsBody(serializers.Serializer):
    """For an advice made from a payment: only these can change (the items follow the payment)."""
    clientAdviceNumber = serializers.CharField(required=False, allow_blank=True, default="")
    adviceDate = serializers.DateField(required=False, allow_null=True)
    notes = serializers.CharField(required=False, allow_blank=True, default="")


@api_view(["GET", "POST"])
@exportable("payment_advices")
def advices(request):
    if request.method == "POST":
        a = pa.save(None, parse(AdviceBody, request.data), request.user)
        return Response(pa.advice_json(a), status=201)
    qs = PaymentAdvice.objects.order_by("-created_at")
    # cancelled advices only when asked for: ?status=cancelled (or all)
    status = (request.query_params.get("status") or "").strip().lower()
    if status == "cancelled":
        qs = qs.filter(cancelled_at__isnull=False)
    elif status != "all":
        qs = qs.filter(cancelled_at__isnull=True)
    if client_id := int_param(request.query_params.get("clientId")):
        qs = qs.filter(client_id=client_id)
    source = (request.query_params.get("source") or "").strip().upper()
    if source in pa.SOURCE_LABELS:
        qs = qs.filter(source=source)
    q = (request.query_params.get("q") or "").strip()
    if q:
        qs = qs.filter(internal_id__icontains=q) | qs.filter(client_advice_number__icontains=q)
    return Response([pa.advice_json(a) for a in qs[:50000 if request.query_params.get("format") == "xlsx" else 500]])


@api_view(["GET", "PUT"])
def advice_item(request, advice_id):
    a = PaymentAdvice.objects.filter(id=advice_id).first()
    if not a:
        raise ApiError("Payment advice not found.", 404)
    if request.method == "PUT":
        if a.cancelled_at:
            raise ApiError("This advice is cancelled.", 400)
        if (a.source or "LOGGED") != "LOGGED":
            a = pa.save_details(a, parse(AdviceDetailsBody, request.data))
        else:
            a = pa.save(a, parse(AdviceBody, request.data), request.user)
    return Response(pa.advice_json(a))


@api_view(["POST"])
def advice_cancel(request, advice_id):
    a = PaymentAdvice.objects.filter(id=advice_id).first()
    if not a:
        raise ApiError("Payment advice not found.", 404)
    if (a.source or "LOGGED") == "DOCUMENT":
        raise ApiError("This advice belongs to a payment recorded on the document. It stays with that payment.", 400)
    if a.receipt_id:
        raise ApiError("This advice was used to knock off a bank receipt. Undo that receipt first.", 400)
    a.cancelled_at = timezone.now()
    a.save(update_fields=["cancelled_at"])
    # its documents no longer show this advice (they go back to plain unpaid)
    pa._relabel_documents(a, a.client_advice_number or a.internal_id, None)
    if a.client_advice_number:
        pa._relabel_documents(a, a.internal_id, None)
    return Response(pa.advice_json(a))


@api_view(["GET"])
def advice_pdf(request, advice_id):
    """The advice as a PDF, to print or send."""
    from django.http import HttpResponse

    from api.reports.payment_pdf import payment_advice_pdf

    a = PaymentAdvice.objects.filter(id=advice_id).first()
    if not a:
        raise ApiError("Payment advice not found.", 404)
    resp = HttpResponse(payment_advice_pdf(pa.advice_json(a)), content_type="application/pdf")
    resp["Content-Disposition"] = f'inline; filename="Payment_advice_{a.internal_id}.pdf"'
    return resp
