"""
Work Completion Certificates. Like the Express routes, these return the
raw rows (numeric columns as strings, e.g. "150639.50").
"""
from django.db import transaction
from django.db.models import Max
from django.utils import timezone
from rest_framework import serializers
from rest_framework.decorators import api_view
from rest_framework.response import Response

from api.lib import service_entries as se_lib
from api.lib.errors import ApiError
from api.lib.rows import camel, row
from api.lib.serial import dec
from api.lib.validate import int_param, parse
from api.lib import doc_processing, storage
from api.lib.pdf_optimize import NOT_ALLOWED, allowed
from api.lib import reconcile, wcc_currency
from api.models import ServiceEntry, Wcc, WccDocument, WccLineItem
from api.lib.list_export import exportable

VENDOR_NAME = "Uniterm Nigeria Limited"

HEADER_FIELDS = {
    camel(f.attname): f.attname
    for f in Wcc._meta.concrete_fields
    if f.attname not in ("id", "created_at", "updated_at", "vendor_name")
}
LINE_FIELDS = {
    camel(f.attname): f.attname for f in WccLineItem._meta.concrete_fields if f.attname not in ("id", "wcc_id")
}
NUMERIC_LINE_FIELDS = {
    "quantity", "actual_qty", "split_percent", "effective_qty", "rate_usd", "rate_ngn", "amount_usd", "amount_ngn"
}
NUMERIC_HEADER_FIELDS = {"total_usd", "total_ngn", "split_percent"}
COMPUTED_HEADER_FIELDS = {"fx_rate", "fx_rate_date", "alloc_usd", "alloc_ngn"}  # worked out, never typed


def _num_or_none(value):
    if value in ("", None):
        return None
    try:
        return dec(value)
    except Exception:  # noqa: BLE001
        return None


def has_line_data(item):
    """Description plus at least one positive number; blank slots are dropped."""
    if not isinstance(item, dict) or not item.get("description"):
        return False
    for key in ("quantity", "actualQty", "rateUsd", "rateNgn", "amountUsd", "amountNgn"):
        n = _num_or_none(item.get(key))
        if n is not None and n > 0:
            return True
    return False


def validate_line_roles(wcc_type, items):
    if wcc_type != "NORMAL":
        return None
    if sum(1 for i in items if i.get("lineRole") == "markup") > 1:
        return "A NORMAL WCC can have at most one markup line item"
    if sum(1 for i in items if i.get("lineRole") == "reimbursable") > 10:
        return "A NORMAL WCC can have at most 10 reimbursable line items"
    return None


def _header_values(data):
    out = {}
    for key, attname in HEADER_FIELDS.items():
        if key in data and attname not in COMPUTED_HEADER_FIELDS:
            value = data[key]
            if attname.endswith("_id") and value not in (None, ""):
                # links (client, location...) must be whole numbers: a bad one is a 400, not a crash
                try:
                    value = int(value)
                except (TypeError, ValueError):
                    raise ApiError(f"{key} must be a number.", 400) from None
            elif attname.endswith("_id"):
                value = None
            out[attname] = _num_or_none(value) if attname in NUMERIC_HEADER_FIELDS else value
    return out


def _line(item, wcc_id):
    values = {"wcc_id": wcc_id}
    for key, attname in LINE_FIELDS.items():
        if key in item:
            value = item[key]
            values[attname] = _num_or_none(value) if attname in NUMERIC_LINE_FIELDS else value
    values.setdefault("converted_to_po", False)
    if values.get("converted_to_po") is None:
        values["converted_to_po"] = False
    return WccLineItem(**values)


def wcc_row(w):
    return row(w, decimals="string")


def wcc_detail(w):
    data = wcc_row(w)
    data["lineItems"] = [row(l, decimals="string") for l in WccLineItem.objects.filter(wcc_id=w.id).order_by("id")]
    data["documents"] = [row(d, decimals="string") for d in WccDocument.objects.filter(wcc_id=w.id).order_by("sort_order")]
    # every SE of this WCC (the header field holds only one, often blank)
    numbers = [n for n in ServiceEntry.objects.filter(wcc_id=w.id).order_by("se_number").values_list("se_number", flat=True)]
    for li in data["lineItems"]:
        n = (li.get("serviceEntryNumber") or "").strip().upper()
        if n and n not in numbers:
            numbers.append(n)
    data["serviceEntryNumbers"] = numbers
    return data


@api_view(["GET", "POST"])
@exportable("wccs")
def wccs(request):
    if request.method == "GET":
        qs = Wcc.objects.all().order_by("id")
        client_id = int_param(request.query_params.get("clientId"))
        if client_id:
            qs = qs.filter(client_id=client_id)
        items = list(qs)
        # reconciliation status from the invoiced value of its SEs
        cover = reconcile.statuses(items)
        data = []
        for w in items:
            r = wcc_row(w)
            st = cover.get(w.id, "RAISED_SENT")
            r["seStatus"] = st
            r["seStatusLabel"] = reconcile.STATUS_LABELS[st]
            data.append(r)
        if request.query_params.get("seStatus"):
            data = [r for r in data if r["seStatus"] == request.query_params["seStatus"]]
        return Response(data)

    data = dict(request.data)
    from_se_id = data.pop("fromSeId", None)  # creating the missing WCC of an SE
    rate_override = data.pop("fxRateOverride", None)  # a rate typed for this WCC instead of the location's
    items = [i for i in (data.pop("lineItems", None) or []) if has_line_data(i)]
    if not items:
        raise ApiError("At least one line item with data is required", 400)
    error = validate_line_roles(data.get("wccType") or "NORMAL", items)
    if error:
        raise ApiError(error, 400)
    values = _header_values(data)
    if not values.get("client_id"):
        raise ApiError("Failed to create WCC", 400)
    if not values.get("location_id"):
        raise ApiError("Pick the location this WCC is for.", 400)
    values["wcc_number"] = values.get("wcc_number") or f"WCC-{int(timezone.now().timestamp() * 1000)}"
    values["wcc_type"] = values.get("wcc_type") or "NORMAL"
    w = Wcc(**values, vendor_name=VENDOR_NAME)
    wcc_currency.apply(w, refresh_rate=True, rate_override=rate_override)
    with transaction.atomic():
        se = None
        if from_se_id:
            se = ServiceEntry.objects.select_for_update().filter(id=from_se_id).first()
            if not se:
                raise ApiError("That SE no longer exists. Refresh the page.", 404)
            if se.wcc_id or se.pfi_id:
                raise ApiError(f"SE {se.se_number} is already linked to the WCC or PFI it was issued against.", 400)
        w.save(force_insert=True)
        if se is not None:
            se.wcc_id, se.client_id = w.id, se.client_id or w.client_id
            se.save(update_fields=["wcc_id", "client_id"])
            reconcile.log(se.id, "LINKED", f"Issued against WCC {w.wcc_number or w.id} (WCC created from the SE)", request.user)
        WccLineItem.objects.bulk_create([_line(i, w.id) for i in items])
    return Response(wcc_row(w), status=201)


@api_view(["GET", "PUT", "DELETE"])
def wcc_item(request, wcc_id):
    if request.method == "DELETE":
        Wcc.objects.filter(id=wcc_id).delete()
        return Response(status=204)
    w = Wcc.objects.filter(id=wcc_id).first()
    if not w:
        raise ApiError("WCC not found", 404)
    if request.method == "GET":
        return Response(wcc_detail(w))

    data = dict(request.data)
    items = data.pop("lineItems", None)
    refresh_rate = bool(data.pop("refreshRate", False))
    rate_override = data.pop("fxRateOverride", None)
    with transaction.atomic():
        old_location = w.location_id
        for attname, value in _header_values(data).items():
            setattr(w, attname, value)
        if not w.location_id:
            raise ApiError("Pick the location this WCC is for.", 400)
        # a new location (or a first split) takes that location's current rate
        wcc_currency.apply(w, refresh_rate=refresh_rate or w.location_id != old_location, rate_override=rate_override)
        w.vendor_name = VENDOR_NAME
        w.updated_at = timezone.now()
        w.save()
        if isinstance(items, list):
            valid = [i for i in items if has_line_data(i)]
            error = validate_line_roles(data.get("wccType") or w.wcc_type, valid)
            if error:
                raise ApiError(error, 400)
            WccLineItem.objects.filter(wcc_id=w.id).delete()
            WccLineItem.objects.bulk_create([_line(i, w.id) for i in valid])
    return Response(wcc_row(w))


class AssignPoBody(serializers.Serializer):
    lineItemIds = serializers.ListField(child=serializers.IntegerField(), allow_empty=False)
    poNumber = serializers.CharField()
    serviceEntryNumber = serializers.CharField(required=False, allow_null=True, allow_blank=True)


@api_view(["POST"])
def assign_po(request, wcc_id):
    """Put several line items of a saved WCC on one PO / service entry."""
    body = parse(AssignPoBody, request.data)
    if not Wcc.objects.filter(id=wcc_id).exists():
        raise ApiError("WCC not found", 404)
    existing = set(WccLineItem.objects.filter(wcc_id=wcc_id).values_list("id", flat=True))
    invalid = [i for i in body["lineItemIds"] if i not in existing]
    if invalid:
        raise ApiError(f"Line item(s) {', '.join(map(str, invalid))} do not belong to this WCC", 400)
    with transaction.atomic():
        WccLineItem.objects.filter(wcc_id=wcc_id, id__in=body["lineItemIds"]).update(
            po_number=body["poNumber"].strip(),
            service_entry_number=se_lib.norm(body.get("serviceEntryNumber")) or None,
            converted_to_po=True,
        )
        if se_lib.norm(body.get("serviceEntryNumber")):  # the SE now belongs to this WCC
            w = Wcc.objects.get(id=wcc_id)
            se_lib.ensure(body["serviceEntryNumber"], client_id=w.client_id, wcc_id=w.id, po_number=body["poNumber"])
    rows = WccLineItem.objects.filter(id__in=body["lineItemIds"]).order_by("id")
    return Response([row(l, decimals="string") for l in rows])


class InvoicingSourceBody(serializers.Serializer):
    invoicingSourceType = serializers.ChoiceField(choices=["SERVICE_ENTRY", "SIGNED_WCC"])
    invoicingSourceDate = serializers.CharField()


@api_view(["PATCH"])
def invoicing_source(request, wcc_id):
    body = parse(InvoicingSourceBody, request.data)
    w = Wcc.objects.filter(id=wcc_id).first()
    if not w:
        raise ApiError("WCC not found", 404)
    w.invoicing_source_type = body["invoicingSourceType"]
    w.invoicing_source_date = body["invoicingSourceDate"]
    w.updated_at = timezone.now()
    w.save()
    return Response(wcc_row(w))


# ---------------------------------------------------------------- documents


@api_view(["GET", "POST"])
def documents(request, wcc_id):
    if request.method == "GET":
        return Response(
            [row(d, decimals="string") for d in WccDocument.objects.filter(wcc_id=wcc_id).order_by("sort_order")]
        )
    data = request.data
    if not data.get("objectPath") or not data.get("filename"):
        raise ApiError("Failed to attach document", 400)
    if not allowed(data["filename"], data.get("contentType") or ""):
        raise ApiError(NOT_ALLOWED, 400)
    storage.check_upload(data["objectPath"])
    current = WccDocument.objects.filter(wcc_id=wcc_id).aggregate(m=Max("sort_order"))["m"]
    doc = WccDocument.objects.create(
        wcc_id=wcc_id,
        object_path=data["objectPath"],
        filename=data["filename"],
        content_type=data.get("contentType") or "application/octet-stream",
        sort_order=0 if current is None else current + 1,
    )
    doc_processing.schedule(WccDocument, doc.id)  # shrink / turn into PDF in the background
    return Response(row(doc), status=201)


@api_view(["PUT"])
def reorder_documents(request, wcc_id):
    ids = request.data.get("orderedIds") or []
    with transaction.atomic():
        for index, doc_id in enumerate(ids):
            WccDocument.objects.filter(id=doc_id, wcc_id=wcc_id).update(sort_order=index)
    return Response([row(d) for d in WccDocument.objects.filter(wcc_id=wcc_id).order_by("sort_order")])


@api_view(["DELETE"])
def delete_document(request, wcc_id, document_id):
    WccDocument.objects.filter(id=document_id, wcc_id=wcc_id).delete()
    return Response(status=204)
