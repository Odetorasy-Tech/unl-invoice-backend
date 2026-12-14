"""NEW: pending postings / pending payments, and bulk 'mark posted'."""
from django.http import HttpResponse
from django.utils import timezone
from rest_framework import serializers
from rest_framework.decorators import api_view
from rest_framework.response import Response

from api.lib import tracking
from api.lib.validate import Nullable, int_param, parse
from api.lib.xlsx_report import build_report
from api.models import Invoice, LocationInvoice

XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def _filters(request):
    p = request.query_params
    cur = p.get("currency")
    return int_param(p.get("clientId")), cur if cur in ("NGN", "USD") else None


def _xlsx(data, name):
    resp = HttpResponse(data, content_type=XLSX)
    resp["Content-Disposition"] = f'attachment; filename="{name}"'
    return resp


@api_view(["GET"])
def pending_postings(request):
    """?clientId= &currency= &status=PENDING|UPLOADED &format=xlsx"""
    client_id, currency = _filters(request)
    status = request.query_params.get("status")
    rows = tracking.pending_postings(client_id, currency, status if status in ("PENDING", "UPLOADED") else None)
    if request.query_params.get("format") == "xlsx":
        cols = [
            ("invoiceNumber", "Invoice No", 20), ("invoiceDate", "Date", 12), ("clientCode", "Client", 10),
            ("description", "Description", 50), ("currency", "Cur", 6), ("amount", "Amount", 16),
            ("sentDate", "Sent", 12), ("postingStatus", "Status", 12), ("uploadBatchId", "Batch", 8),
        ]
        stamp = timezone.localdate().strftime("%Y%m%d")
        return _xlsx(build_report("Pending postings", cols, rows, {"amount"}), f"Pending_Postings_{stamp}.xlsx")
    return Response({"rows": rows, "totals": tracking.totals(rows, "amount")})


@api_view(["GET"])
def pending_payments(request):
    """?clientId= &currency= &stage=all|sent|posted &format=xlsx"""
    client_id, currency = _filters(request)
    stage = request.query_params.get("stage", "all")
    rows = tracking.pending_payments(client_id, currency, stage if stage in ("all", "sent", "posted") else "all")
    if request.query_params.get("format") == "xlsx":
        cols = [
            ("number", "Document No", 20), ("documentType", "Type", 16), ("date", "Date", 12),
            ("clientCode", "Client", 10), ("description", "Description", 45), ("currency", "Cur", 6),
            ("amountDue", "Amount due", 16), ("received", "Received", 16), ("outstanding", "Outstanding", 16),
            ("sentDate", "Sent", 12), ("dueDate", "Due", 12), ("daysOverdue", "Days overdue", 10),
            ("aging", "Aging", 14), ("sapSalesOrderNumber", "SAP SO", 12),
        ]
        stamp = timezone.localdate().strftime("%Y%m%d")
        return _xlsx(
            build_report("Pending payments", cols, rows, {"amountDue", "received", "outstanding"}),
            f"Pending_Payments_{stamp}.xlsx",
        )
    return Response(
        {"rows": rows, "totals": tracking.totals(rows, "outstanding"), "aging": tracking.aging_totals(rows)}
    )


class MarkPostedItem(serializers.Serializer):
    documentType = serializers.ChoiceField(choices=["INVOICE", "LOCATION_INVOICE"])
    id = serializers.IntegerField()
    sapSalesOrderNumber = Nullable.str()
    sapInvoiceNumber = Nullable.str()


class MarkPostedBody(serializers.Serializer):
    items = MarkPostedItem(many=True)
    posted = serializers.BooleanField(default=True)


@api_view(["POST"])
def mark_posted(request):
    body = parse(MarkPostedBody, request.data)
    updated = 0
    for item in body["items"]:
        model = Invoice if item["documentType"] == "INVOICE" else LocationInvoice
        obj = model.objects.filter(id=item["id"]).first()
        if not obj:
            continue
        obj.posted = body["posted"]
        if item.get("sapSalesOrderNumber"):
            obj.sap_sales_order_number = item["sapSalesOrderNumber"].strip()
        if item.get("sapInvoiceNumber"):
            obj.sap_invoice_number = item["sapInvoiceNumber"].strip()
        obj.updated_at = timezone.now()
        obj.save(update_fields=["posted", "sap_sales_order_number", "sap_invoice_number", "updated_at"])
        updated += 1
    return Response({"updated": updated})
