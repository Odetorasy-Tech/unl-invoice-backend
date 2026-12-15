"""NEW: SAP ByD sales-order upload files (settings, preview, batches, results)."""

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
    "rigRateSalesUnit": "rig_rate_sales_unit",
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
    "rigRateSalesUnit": "rig_rate_sales_unit",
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


def _project_task_map(data: dict) -> dict:
    """{product code: task code}; blank tasks are dropped, unknown tasks refused."""
    from api.models import SapProjectTask

    out = {str(k).strip(): str(v or "").strip() for k, v in data.items() if str(k).strip() and str(v or "").strip()}
    known = set(SapProjectTask.objects.filter(code__in=out.values()).values_list("code", flat=True))
    bad = sorted(set(out.values()) - known)
    if bad:
        raise ApiError(f"Unknown project task: {', '.join(bad)}", 400)
    return out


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
        if isinstance(request.data.get("projectTasks"), dict):
            obj.project_tasks = _project_task_map(request.data["projectTasks"])
        obj.updated_at = timezone.now()
        obj.save()
    return Response(row(obj) if obj else None)


# ---------------------------------------------------------------- preview / generate


class DocRef(serializers.Serializer):
    documentType = serializers.ChoiceField(choices=["INVOICE", "LOCATION_INVOICE"])
    id = serializers.IntegerField()
    # project task per sales order line, as confirmed on the posting screen (optional)
    projectTasks = serializers.ListField(
        child=serializers.CharField(allow_blank=True, max_length=24), required=False, allow_null=True
    )


class BatchBody(serializers.Serializer):
    items = DocRef(many=True, allow_empty=False)
    postingDate = serializers.DateField(required=False, allow_null=True)


def _posting_date(body):
    """None = automatic per invoice: invoice date, or month-end if that month is over."""
    return body.get("postingDate") or None


@api_view(["POST"])
def preview(request):
    """What each file will contain, and anything missing, before generating."""
    body = parse(BatchBody, request.data)
    planned = service.plan(body["items"], _posting_date(body))
    return Response(
        {"postingDate": _posting_date(body).isoformat() if _posting_date(body) else "auto",
         "files": [p.as_json() for p in planned],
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


MAX_DIRECT = 1  # one order per request keeps each call inside the 26 s proxy limit


class PartsBody(serializers.Serializer):
    shipFrom = serializers.BooleanField(required=False, default=True)
    price = serializers.BooleanField(required=False, default=True)
    task = serializers.BooleanField(required=False, default=True)
    attach = serializers.BooleanField(required=False, default=True)


class DirectBody(BatchBody):
    check = serializers.BooleanField(required=False, default=False)  # SAP checks only, saves nothing
    attachPdf = serializers.BooleanField(required=False, default=True)
    # "Find the cause": check with some parts left out (check only)
    parts = PartsBody(required=False, allow_null=True)


@api_view(["POST"])
def send_direct(request):
    """Creates (or with check=true only checks) the sales order in SAP now. One invoice per call."""
    from api.sap import direct

    body = parse(DirectBody, request.data)
    if len(body["items"]) > MAX_DIRECT:
        raise ApiError(f"Send at most {MAX_DIRECT} invoice per request", 400)
    if body.get("parts") and not body["check"]:
        raise ApiError("Leaving parts out is only for checks", 400)
    planned = service.plan(body["items"], _posting_date(body))
    try:
        results = direct.send(planned, check=body["check"], attach=body["attachPdf"], user=request.user,
                              parts=body.get("parts"))
    except direct.SapError as exc:
        raise ApiError(str(exc), 400)
    return Response({"results": results, "posted": sum(r["status"] == "POSTED" for r in results)})


# ---------------------------------------------------------------- catalog: sales units + products


def _unit_json(u):
    return {"id": u.id, "code": u.code, "name": u.name, "active": u.active}


def _product_json(p):
    return {
        "id": p.id,
        "code": p.code,
        "name": p.name,
        "salesUnitId": p.sales_unit_id,
        "salesUnitCode": p.sales_unit.code,
        "salesUnitName": p.sales_unit.name,
        "categories": p.categories or [],
        "active": p.active,
    }


class UnitBody(serializers.Serializer):
    code = serializers.CharField(max_length=20)
    name = serializers.CharField(max_length=100)
    active = serializers.BooleanField(required=False, default=True)


class ProductBody(serializers.Serializer):
    code = serializers.CharField(max_length=20)
    name = serializers.CharField(max_length=150)
    salesUnitId = serializers.IntegerField()
    categories = serializers.ListField(child=serializers.CharField(), allow_empty=False)
    active = serializers.BooleanField(required=False, default=True)


@api_view(["GET"])
def catalog(request):
    """Sales units, products and categories in one call (for the pickers)."""
    from api.models import SAP_CATEGORIES, SapProduct, SapProjectTask, SapSalesUnit

    return Response(
        {
            "categories": [{"code": k, "name": v} for k, v in SAP_CATEGORIES.items()],
            "salesUnits": [_unit_json(u) for u in SapSalesUnit.objects.order_by("code")],
            "products": [_product_json(p) for p in SapProduct.objects.select_related("sales_unit").order_by("code")],
            "projectTasks": [_task_json(t) for t in SapProjectTask.objects.order_by("code")],
        }
    )


def _save_unit(obj, b):
    from api.models import SapSalesUnit

    code = b["code"].strip().upper()
    if SapSalesUnit.objects.filter(code=code).exclude(id=getattr(obj, "id", None)).exists():
        raise ApiError(f"Sales unit {code} already exists", 400)
    obj.code, obj.name, obj.active, obj.updated_at = code, b["name"].strip(), b["active"], timezone.now()
    obj.save()
    return obj


@api_view(["POST"])
def sales_units(request):
    from api.models import SapSalesUnit

    return Response(_unit_json(_save_unit(SapSalesUnit(), parse(UnitBody, request.data))), status=201)


@api_view(["PUT", "DELETE"])
def sales_unit_item(request, unit_id):
    from api.models import SapSalesUnit

    obj = SapSalesUnit.objects.filter(id=unit_id).first()
    if not obj:
        raise ApiError("Sales unit not found", 404)
    if request.method == "DELETE":
        if obj.products.exists():
            raise ApiError("Products use this sales unit. Move or delete them first.", 400)
        obj.delete()
        return Response(status=204)
    return Response(_unit_json(_save_unit(obj, parse(UnitBody, request.data))))


def _save_product(obj, b):
    from api.models import SAP_CATEGORIES, SapProduct, SapSalesUnit

    code = b["code"].strip()
    if SapProduct.objects.filter(code=code).exclude(id=getattr(obj, "id", None)).exists():
        raise ApiError(f"Product {code} already exists", 400)
    unit = SapSalesUnit.objects.filter(id=b["salesUnitId"]).first()
    if not unit:
        raise ApiError("Pick a sales unit", 400)
    bad = [c for c in b["categories"] if c not in SAP_CATEGORIES]
    if bad:
        raise ApiError(f"Unknown category: {', '.join(bad)}", 400)
    obj.code, obj.name, obj.sales_unit = code, b["name"].strip(), unit
    obj.categories, obj.active, obj.updated_at = list(dict.fromkeys(b["categories"])), b["active"], timezone.now()
    obj.save()
    return obj


@api_view(["POST"])
def products(request):
    from api.models import SapProduct

    return Response(_product_json(_save_product(SapProduct(), parse(ProductBody, request.data))), status=201)


@api_view(["PUT", "DELETE"])
def product_item(request, product_id):
    from api.models import SapProduct

    obj = SapProduct.objects.select_related("sales_unit").filter(id=product_id).first()
    if not obj:
        raise ApiError("Product not found", 404)
    if request.method == "DELETE":
        obj.delete()
        return Response(status=204)
    return Response(_product_json(_save_product(obj, parse(ProductBody, request.data))))


# ---------------------------------------------------------------- catalog: project tasks


def _task_json(t):
    return {"id": t.id, "code": t.code, "name": t.name, "active": t.active}


class TaskBody(serializers.Serializer):
    code = serializers.CharField(max_length=24)
    name = serializers.CharField(max_length=150)
    active = serializers.BooleanField(required=False, default=True)


def _save_task(obj, b):
    from api.models import SapProjectTask

    code = b["code"].strip().upper()
    if SapProjectTask.objects.filter(code=code).exclude(id=getattr(obj, "id", None)).exists():
        raise ApiError(f"Project task {code} already exists", 400)
    old_code = getattr(obj, "code", None)
    obj.code, obj.name, obj.active, obj.updated_at = code, b["name"].strip(), b["active"], timezone.now()
    obj.save()
    if old_code and old_code != code:  # renamed: keep client settings pointing at it
        for cfg in SapClientConfig.objects.all():
            tasks = cfg.project_tasks or {}
            if old_code in tasks.values():
                cfg.project_tasks = {k: (code if v == old_code else v) for k, v in tasks.items()}
                cfg.save(update_fields=["project_tasks"])
    return obj


@api_view(["POST"])
def project_tasks(request):
    from api.models import SapProjectTask

    return Response(_task_json(_save_task(SapProjectTask(), parse(TaskBody, request.data))), status=201)


@api_view(["PUT", "DELETE"])
def project_task_item(request, task_id):
    from api.models import SapProjectTask

    obj = SapProjectTask.objects.filter(id=task_id).first()
    if not obj:
        raise ApiError("Project task not found", 404)
    if request.method == "DELETE":
        used = [c.client_id for c in SapClientConfig.objects.all() if obj.code in (c.project_tasks or {}).values()]
        if used:
            raise ApiError("Clients use this project task. Change their SAP settings first.", 400)
        obj.delete()
        return Response(status=204)
    return Response(_task_json(_save_task(obj, parse(TaskBody, request.data))))
