"""NEW: SAP ByD sales-order upload files (settings, preview, batches, results)."""
from datetime import date

from django.http import HttpResponse, HttpResponseRedirect
from django.utils import timezone
from rest_framework import serializers
from rest_framework.decorators import api_view, parser_classes
from rest_framework.parsers import MultiPartParser
from rest_framework.response import Response

from api.lib import storage
from api.lib.errors import ApiError
from api.lib.rows import row
from api.lib.validate import parse
from api.models import Client, SapClientConfig, SapUploadBatch
from api.sap import service

# ---------------------------------------------------------------- settings

GLOBAL_FIELDS = {
    "shipFrom": "ship_from",
    "itemType": "item_type",
    "locationSalesUnit": "location_sales_unit",
    "cateringProductUsd": "catering_product_usd",
    "cateringProductNgn": "catering_product_ngn",
    "rigRateProductUsd": "rig_rate_product_usd",
    "rigRateProductNgn": "rig_rate_product_ngn",
}
CLIENT_FIELDS = {
    "accountId": "account_id",
    "salesUnit": "sales_unit",
    "mainProduct": "main_product",
    "markupProduct": "markup_product",
    "noMarkupProduct": "no_markup_product",
    "locationSalesUnit": "location_sales_unit",
    "cateringProductUsd": "catering_product_usd",
    "cateringProductNgn": "catering_product_ngn",
    "rigRateProductUsd": "rig_rate_product_usd",
    "rigRateProductNgn": "rig_rate_product_ngn",
}


def _strings(data, mapping):
    out = {}
    for key, attname in mapping.items():
        if key in data:
            out[attname] = str(data[key] or "").strip()
    return out


@api_view(["GET", "PUT"])
def sap_settings(request):
    obj = service.sap_settings()
    if request.method == "PUT":
        for k, v in _strings(request.data, GLOBAL_FIELDS).items():
            setattr(obj, k, v)
        obj.updated_at = timezone.now()
        obj.save()
    return Response(row(obj))


@api_view(["GET"])
def client_configs(request):
    """Every client with its SAP config (null when not set yet)."""
    configs = {c.client_id: row(c) for c in SapClientConfig.objects.all()}
    return Response(
        [
            {"clientId": c.id, "clientCode": c.code, "clientName": c.name, "config": configs.get(c.id)}
            for c in Client.objects.order_by("name")
        ]
    )


@api_view(["GET", "PUT"])
def client_config(request, client_id):
    if not Client.objects.filter(id=client_id).exists():
        raise ApiError("Client not found", 404)
    obj = SapClientConfig.objects.filter(client_id=client_id).first()
    if request.method == "PUT":
        values = _strings(request.data, CLIENT_FIELDS)
        if not (values.get("account_id") or (obj and obj.account_id)):
            raise ApiError("SAP account ID is required", 400)
        obj = obj or SapClientConfig(client_id=client_id)
        for k, v in values.items():
            setattr(obj, k, v)
        obj.updated_at = timezone.now()
        obj.save()
    return Response(row(obj) if obj else None)


# ---------------------------------------------------------------- preview / generate


class DocRef(serializers.Serializer):
    documentType = serializers.ChoiceField(choices=["INVOICE", "LOCATION_INVOICE"])
    id = serializers.IntegerField()


class BatchBody(serializers.Serializer):
    items = DocRef(many=True, allow_empty=False)
    postingDate = serializers.DateField(required=False, allow_null=True)


def _posting_date(body) -> date:
    return body.get("postingDate") or timezone.localdate()


@api_view(["POST"])
def preview(request):
    """What each file will contain, and anything missing, before generating."""
    body = parse(BatchBody, request.data)
    planned = service.plan(body["items"], _posting_date(body))
    return Response(
        {"postingDate": _posting_date(body).isoformat(), "files": [p.as_json() for p in planned],
         "ready": all(not p.problems for p in planned)}
    )


@api_view(["GET", "POST"])
def batches(request):
    if request.method == "GET":
        return Response(
            [
                {
                    "id": b.id,
                    "postingDate": b.posting_date.isoformat(),
                    "fileCount": b.file_count,
                    "createdAt": b.created_at.isoformat(),
                    "invoiceNumbers": [i.invoice_number for i in b.items.all()],
                    "downloadable": bool(b.object_path),
                }
                for b in SapUploadBatch.objects.order_by("-created_at").prefetch_related("items")[:50]
            ]
        )
    body = parse(BatchBody, request.data)
    posting_date = _posting_date(body)
    planned = service.plan(body["items"], posting_date)
    problems = [{"invoiceNumber": p.invoice_number, "problems": p.problems} for p in planned if p.problems]
    if problems:
        raise ApiError("Some invoices can't go into SAP yet", 400, {"problems": problems})
    batch, data = service.create_batch(planned, posting_date, request.user.id)
    resp = HttpResponse(data, content_type="application/zip")
    resp["Content-Disposition"] = f'attachment; filename="{service.batch_zip_name(batch)}"'
    resp["X-Batch-Id"] = str(batch.id)
    resp["Access-Control-Expose-Headers"] = "Content-Disposition, X-Batch-Id"
    return resp


@api_view(["GET"])
def batch_download(request, batch_id):
    batch = SapUploadBatch.objects.filter(id=batch_id).first()
    if not batch or not batch.object_path:
        raise ApiError("Batch file not available", 404)
    return HttpResponseRedirect(
        storage.presigned_get(storage.private_key(batch.object_path), service.batch_zip_name(batch))
    )


@api_view(["POST"])
@parser_classes([MultiPartParser])
def import_results(request):
    """Upload the files after SAP has processed them (or a zip). Fills SO numbers and marks posted."""
    files = request.FILES.getlist("files")
    if not files:
        raise ApiError("Attach the .xlsx files (or a .zip) returned by the SAP upload", 400)
    results = service.import_results([(f.name, f.read()) for f in files])
    return Response({"results": results, "posted": sum(1 for r in results if r["status"] == "posted")})


# ---------------------------------------------------------------- direct to SAP (no Excel)


def _connection_json():
    from api.sap import direct

    c = direct.connection()
    return {
        "connected": c is not None,
        "endpointUrl": c.endpoint_url if c else None,
        "username": c.username if c else None,
        "connectedAt": c.connected_at.isoformat() if c else None,
        "lastUsedAt": c.last_used_at.isoformat() if c and c.last_used_at else None,
        "lastError": c.last_error if c else None,
    }


class ConnectBody(serializers.Serializer):
    endpointUrl = serializers.CharField(max_length=1000)
    username = serializers.CharField(max_length=200)
    password = serializers.CharField(max_length=500, trim_whitespace=False)


@api_view(["GET", "POST", "DELETE"])
def connection(request):
    """GET status, POST connect (checks the login with SAP), DELETE disconnect."""
    from api.sap import direct

    if request.method == "POST":
        b = parse(ConnectBody, request.data)
        try:
            direct.connect(b["endpointUrl"], b["username"].strip(), b["password"], request.user.id)
        except direct.SapError as exc:
            raise ApiError(str(exc), 400)
    elif request.method == "DELETE":
        direct.disconnect()
    return Response(_connection_json())


MAX_DIRECT = 8  # keeps each request well inside the 26 s proxy limit


@api_view(["POST"])
def send_direct(request):
    """Creates the sales orders in SAP now. Send at most 8 per call."""
    from api.sap import direct

    body = parse(BatchBody, request.data)
    if len(body["items"]) > MAX_DIRECT:
        raise ApiError(f"Send at most {MAX_DIRECT} invoices per request", 400)
    planned = service.plan(body["items"], _posting_date(body))
    try:
        results = direct.send(planned)
    except direct.SapError as exc:
        raise ApiError(str(exc), 400)
    return Response({"results": results, "posted": sum(r["status"] == "POSTED" for r in results)})
