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
from api.models import Client, Invoice, LocationInvoice, SapClientConfig, SapUploadBatch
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
    postingDate = serializers.DateField(required=False, allow_null=True)  # bulk posting: this invoice's own date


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
        # live "is it in SAP?" checks (Query Sales Orders service)
        "queryEndpointUrl": (c.query_endpoint_url or None) if c else None,
        "queryReady": bool(c and (c.query_details or {}).get("ok")),
    }


class ConnectBody(serializers.Serializer):
    endpointUrl = serializers.CharField(max_length=1000)
    username = serializers.CharField(max_length=200)
    password = serializers.CharField(max_length=500, trim_whitespace=False)


class QueryLinkBody(serializers.Serializer):
    queryEndpointUrl = serializers.CharField(max_length=1000, required=False, allow_blank=True, default="")


@api_view(["GET", "POST", "PUT", "DELETE"])
def connection(request):
    """GET status, POST connect (checks the login with SAP), PUT the Query Sales Orders link (tests it), DELETE disconnect."""
    from api.sap import direct, lookup

    if request.method == "PUT":
        conn = direct.connection()
        if not conn:
            raise ApiError("Connect SAP first.", 400)
        b = parse(QueryLinkBody, request.data)
        try:
            lookup.prepare(conn, b["queryEndpointUrl"].strip() or None)
        except direct.SapError as exc:
            raise ApiError(str(exc), 400)
        return Response(_connection_json())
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
    attach = serializers.BooleanField(required=False, default=True)


class DirectBody(BatchBody):
    check = serializers.BooleanField(required=False, default=False)  # SAP checks only, saves nothing
    attachPdf = serializers.BooleanField(required=False, default=True)
    # the invoice package made in the browser and uploaded; blank = the server draws it
    pdfObjectPath = serializers.CharField(required=False, allow_blank=True, default="", max_length=500)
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
                              pdf_object_path=body.get("pdfObjectPath") or None,
                              parts=body.get("parts"))
    except direct.SapError as exc:
        raise ApiError(str(exc), 400)
    return Response({"results": results, "posted": sum(r["status"] == "POSTED" for r in results)})


class CheckItem(serializers.Serializer):
    documentType = serializers.ChoiceField(choices=["INVOICE", "LOCATION_INVOICE"])
    id = serializers.IntegerField()


class CheckBody(serializers.Serializer):
    items = CheckItem(many=True)


MAX_CHECK = 1000


@api_view(["POST"])
def check_in_sap(request):
    """Asks SAP whether these invoices are already there (by invoice number = external reference).
    Found: the SO number is saved and the invoice marked posted. Nothing is created in SAP."""
    from api.sap import direct, lookup

    body = parse(CheckBody, request.data)
    if not body["items"]:
        raise ApiError("Pick at least one invoice.", 400)
    if len(body["items"]) > MAX_CHECK:
        raise ApiError(f"Check at most {MAX_CHECK} invoices at a time.", 400)
    try:
        results = lookup.check_documents([(i["documentType"], i["id"]) for i in body["items"]], request.user)
    except direct.SapError as exc:
        raise ApiError(str(exc), 400)
    return Response({
        "results": results,
        "found": sum(1 for r in results if r["status"] in ("posted", "already set")),
        "notInSap": sum(1 for r in results if r["status"] == "not in SAP"),
    })


class ResolveBody(serializers.Serializer):
    documentType = serializers.ChoiceField(choices=["INVOICE", "LOCATION_INVOICE"])
    id = serializers.IntegerField()
    # the SO number found in SAP; empty = "not in SAP, allow sending again"
    salesOrderNumber = serializers.CharField(required=False, allow_blank=True, default="", max_length=40)


@api_view(["POST"])
def resolve_uncertain(request):
    """After an unclear SAP answer: record the SO number found in SAP, or allow sending again."""
    from api.sap import direct

    b = parse(ResolveBody, request.data)
    model = Invoice if b["documentType"] == "INVOICE" else LocationInvoice
    try:
        obj = direct.resolve_uncertain(model, b["id"], b["salesOrderNumber"].strip() or None)
    except direct.SapError as exc:
        raise ApiError(str(exc), 404)
    return Response({"id": obj.id, "sapSalesOrderNumber": obj.sap_sales_order_number, "sapSendState": None})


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
    from api.models import SAP_CATEGORIES, SapProduct, SapSalesUnit

    return Response(
        {
            "categories": [{"code": k, "name": v} for k, v in SAP_CATEGORIES.items()],
            "salesUnits": [_unit_json(u) for u in SapSalesUnit.objects.order_by("code")],
            "products": [_product_json(p) for p in SapProduct.objects.select_related("sales_unit").order_by("code")],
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


# ---------------------------------------------------------------- SAP choices on one invoice


class InvoiceSapBody(serializers.Serializer):
    salesUnit = serializers.CharField(required=False, allow_blank=True, allow_null=True)
    markupProduct = serializers.CharField(required=False, allow_blank=True, allow_null=True)
    lineProducts = serializers.ListField(child=serializers.CharField(allow_blank=True, allow_null=True), required=False)


class LocationSapBody(serializers.Serializer):
    salesUnit = serializers.CharField(required=False, allow_blank=True, allow_null=True)
    product = serializers.CharField(required=False, allow_blank=True, allow_null=True)
    lineProducts = serializers.ListField(child=serializers.CharField(allow_blank=True, allow_null=True), required=False)


def _clean(v):
    return (v or "").strip() or None


def _choices_json(doc_type, inv):
    """The choices saved on the invoice (blank = default) and the defaults, so the page can show
    every box filled in with what will actually be used."""
    from api.models import SapClientConfig

    planned = service.plan([{"documentType": doc_type, "id": inv.id}])[0]
    cfg = SapClientConfig.objects.filter(client_id=inv.client_id).first()
    out = {"plan": planned.as_json(), "salesUnit": inv.sap_sales_unit or ""}
    if doc_type == "INVOICE":
        d = service.invoice_defaults(inv, cfg)
        out["markupProduct"] = inv.sap_markup_product or ""
        out["hasMarkup"] = service.invoice_shape(inv) == "with_markup"
        out["defaults"] = {"salesUnit": d["salesUnit"], "markupProduct": d["markupProduct"]}
        out["lines"] = [
            {"serialNo": li.get("serialNo") or n, "description": li.get("description") or "",
             "amount": li.get("amount"), "sapProduct": li.get("sapProduct") or "", "defaultProduct": d["lineProduct"]}
            for n, li in enumerate([x or {} for x in (inv.line_items or [])], start=1)
        ]
    else:
        glob = service.sap_settings()
        default_product = service.location_default_product(inv, cfg, glob)
        line_default = inv.sap_product or default_product
        out["product"] = inv.sap_product or ""
        out["defaults"] = {"salesUnit": service.location_default_unit(inv, line_default, cfg, glob),
                           "product": default_product}
        out["lines"] = [
            {"serialNo": n, "description": getattr(li, "rate_name", None) or getattr(li, "category", "") or "",
             "amount": float(li.amount or 0), "sapProduct": li.sap_product or "", "defaultProduct": line_default}
            for n, li in enumerate(service.location_lines(inv), start=1)
        ]
    return out


@api_view(["GET", "PUT"])
def invoice_sap(request, invoice_id):
    """The SAP sales unit (one per invoice) and the product of each line. Blank = automatic."""
    from api.models import Invoice

    inv = Invoice.objects.filter(id=invoice_id).first()
    if not inv:
        raise ApiError("Invoice not found. Refresh the page.", 404)
    if request.method == "PUT":
        if inv.posted:
            raise ApiError("This invoice is already in SAP. Its SAP choices can't change.", 400)
        b = parse(InvoiceSapBody, request.data)
        if "salesUnit" in b:
            inv.sap_sales_unit = _clean(b.get("salesUnit"))
        if "markupProduct" in b:
            inv.sap_markup_product = _clean(b.get("markupProduct"))
        if "lineProducts" in b:
            items = [dict(x or {}) for x in (inv.line_items or [])]
            picks = b["lineProducts"]
            if len(picks) != len(items):
                raise ApiError("The invoice lines changed. Refresh the page and pick again.", 409)
            for li, prod in zip(items, picks, strict=True):
                if _clean(prod):
                    li["sapProduct"] = _clean(prod)
                else:
                    li.pop("sapProduct", None)
            inv.line_items = items
        inv.save(update_fields=["sap_sales_unit", "sap_markup_product", "line_items"])
    return Response(_choices_json("INVOICE", inv))


@api_view(["GET", "PUT"])
def location_invoice_sap(request, invoice_id):
    from api.models import LocationInvoice

    inv = LocationInvoice.objects.filter(id=invoice_id).first()
    if not inv:
        raise ApiError("Location invoice not found. Refresh the page.", 404)
    if request.method == "PUT":
        if inv.posted:
            raise ApiError("This invoice is already in SAP. Its SAP choices can't change.", 400)
        b = parse(LocationSapBody, request.data)
        from django.db import transaction

        with transaction.atomic():
            if "salesUnit" in b:
                inv.sap_sales_unit = _clean(b.get("salesUnit"))
            if "product" in b:
                inv.sap_product = _clean(b.get("product"))
            inv.save(update_fields=["sap_sales_unit", "sap_product"])
            if "lineProducts" in b:
                lines = service.location_lines(inv)
                if len(b["lineProducts"]) != len(lines):
                    raise ApiError("The invoice lines changed. Refresh the page and pick again.", 409)
                for li, prod in zip(lines, b["lineProducts"], strict=True):
                    li.sap_product = _clean(prod)
                    li.save(update_fields=["sap_product"])
    return Response(_choices_json("LOCATION_INVOICE", inv))


class InvoiceSapPreviewBody(serializers.Serializer):
    clientId = serializers.IntegerField()
    description = serializers.CharField(required=False, allow_blank=True, allow_null=True, default="")
    markupPercent = serializers.FloatField(required=False, default=0)
    markupAmount = serializers.FloatField(required=False, allow_null=True)
    lineDescriptions = serializers.ListField(child=serializers.CharField(allow_blank=True), allow_empty=True)


@api_view(["POST"])
def invoice_sap_preview(request):
    """
    For a new invoice that is not saved yet: the SAP sales unit, service-charge product and line product
    it will post with by default, so the person can confirm (or change) them before saving.
    """
    from api.models import Client, Invoice, SapClientConfig

    b = parse(InvoiceSapPreviewBody, request.data)
    client = Client.objects.filter(id=b["clientId"]).first()
    if not client:
        raise ApiError("Pick a client first.", 400)
    draft = Invoice(  # never saved: only to work out the defaults
        client_id=client.id, description=b.get("description") or "",
        markup_percent=b.get("markupPercent") or 0, service_charge=b.get("markupAmount") or 0,
        line_items=[{"description": d} for d in b["lineDescriptions"]] or [{}],
    )
    cfg = SapClientConfig.objects.filter(client_id=client.id).first()
    d = service.invoice_defaults(draft, cfg)
    problems = []
    if cfg is None or not cfg.account_id:
        problems.append(f"No SAP account ID for client {client.code}. Add it in Settings > SAP.")
    return Response({
        "hasMarkup": service.invoice_shape(draft) == "with_markup",
        "defaults": {"salesUnit": d["salesUnit"], "markupProduct": d["markupProduct"], "lineProduct": d["lineProduct"]},
        "problems": problems,
    })
