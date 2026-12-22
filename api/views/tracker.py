"""Offline tracker upload: preview, import, and the uploaded rows next to the app's own data."""
from django.http import HttpResponse
from rest_framework.decorators import api_view, parser_classes
from rest_framework.parsers import FormParser, MultiPartParser
from rest_framework.response import Response

from api.lib import tracker_import as ti
from api.lib import tracker_schedule as sched
from api.lib.errors import ApiError
from api.models import Client, DebitNote, Invoice, LocationInvoice, TrackerImport, TrackerRow

XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def _client_ids(source, required=True):
    """Client ids from 'clientIds' ("3,7" or a list)."""
    raw = source.get("clientIds") if hasattr(source, "get") else None
    if hasattr(source, "getlist") and len(source.getlist("clientIds")) > 1:
        raw = ",".join(source.getlist("clientIds"))
    parts = raw if isinstance(raw, list) else str(raw or "").split(",")
    ids = sorted({int(p) for p in (str(x).strip() for x in parts) if p.isdigit()})
    if required and not ids:
        raise ApiError("Pick who this tracker is for (the client) first.", 400)
    found = set(Client.objects.filter(id__in=ids).values_list("id", flat=True))
    if missing := [i for i in ids if i not in found]:
        raise ApiError(f"Client {missing[0]} no longer exists. Refresh the page and pick again.", 400)
    return ids


def _add_missing(data) -> bool:
    return str(data.get("addMissing", "")).strip().lower() in ("1", "true", "yes", "on")

MAX_BYTES = 15 * 1024 * 1024


def _type(source, allow_full=False) -> str:
    t = str(source.get("trackerType") or "INVOICES").strip().upper()
    if allow_full and t == "FULL":
        return t
    if t not in ti.TRACKER_TYPES:
        raise ApiError("Pick which tracker this is: the invoice tracker or the WCC tracker.", 400)
    return t


def _split(sheets, tracker_type):
    """(sheets of this tracker, [names of sheets that belong to the other tracker])"""
    kinds = ti.TRACKER_TYPES[tracker_type]
    mine = [s for s in sheets if s[1] in kinds]
    other = [s[0] for s in sheets if s[1] not in kinds]
    if not mine:
        other_type = next(t for t in ti.TRACKER_TYPES if t != tracker_type)
        found = ", ".join(other) or "none"
        raise ApiError(
            f"This file has no {ti.TRACKER_TYPE_LABELS[tracker_type]} sheets (sheets found: {found}). "
            f"If it is the {ti.TRACKER_TYPE_LABELS[other_type]}, upload it on that tab.", 400)
    return mine, other


def _sheets(request):
    f = request.FILES.get("file")
    if not f:
        raise ApiError("Choose the tracker Excel file first.", 400)
    if not f.name.lower().endswith((".xlsx", ".xlsm")):
        raise ApiError("The tracker must be an Excel file (.xlsx). Open it in Excel and use Save As > .xlsx.", 400)
    if f.size > MAX_BYTES:
        raise ApiError("The file is over 15 MB. Remove old years or pictures and try again.", 400)
    try:
        sheets = ti.read_workbook(f.read())
    except Exception:  # noqa: BLE001
        raise ApiError("We could not read this Excel file. Check that it opens in Excel and is not password-protected.", 400)
    if not sheets:
        raise ApiError(
            "No tracker sheet was found. The header row (S/N, Month of Service, Customer Name ...) must be in the first 20 rows.",
            400,
        )
    return f.name, sheets


@api_view(["POST"])
@parser_classes([MultiPartParser, FormParser])
def preview(request):
    ids = _client_ids(request.data)
    tracker_type = _type(request.data)
    _, sheets = _sheets(request)
    sheets, skipped = _split(sheets, tracker_type)
    items = ti.plan(sheets, ids, tracker_type == "INVOICES" and _add_missing(request.data))
    return Response({
        "sheets": [{"sheet": s, "kind": k, "label": ti.KIND_LABELS[k], "rows": len(r)} for s, k, r in sheets],
        "skipped": skipped,
        "changes": sum(len(i["changes"]) for i in items),
        "added": sum(1 for i in items for c in i["changes"] if ": added to the app" in c),
        "notFound": sorted({p for i in items for p in i["problems"]}),
        "keptPaid": sorted({k for i in items for k in i.get("kept", [])}),
        "unpaid": sum(1 for i in items for c in i["changes"] if ": marked unpaid" in c),
        "items": [i for i in items if i["changes"]][:500],
    })


@api_view(["POST"])
@parser_classes([MultiPartParser, FormParser])
def do_import(request):
    ids = _client_ids(request.data)
    tracker_type = _type(request.data)
    name, sheets = _sheets(request)
    sheets, _ = _split(sheets, tracker_type)
    add = tracker_type == "INVOICES" and _add_missing(request.data)
    return Response(ti.apply(sheets, name, request.user, ids, add, tracker_type))


@api_view(["GET"])
def schedule(request):
    """How many rows each schedule sheet would have, and how many the app adds."""
    ids = _client_ids(request.query_params)
    tracker_type = _type(request.query_params, allow_full=True)
    data = sched.build(ids)
    return Response({"sheets": sched.summary(data, tracker_type),
                     "fileName": sched.file_name(data["_clients"], tracker_type)})


@api_view(["GET"])
def schedule_download(request):
    ids = _client_ids(request.query_params)
    tracker_type = _type(request.query_params, allow_full=True)
    data = sched.build(ids)
    resp = HttpResponse(sched.excel(data, tracker_type), content_type=XLSX)
    resp["Content-Disposition"] = f'attachment; filename="{sched.file_name(data["_clients"], tracker_type)}"'
    return resp


def _app_status(matched: str):
    """What the app says about the matched documents."""
    out = []
    for token in [t.strip() for t in matched.split(",") if t.strip()]:
        kind, _, id_ = token.partition(":")
        model = {"INVOICE": Invoice, "LOCATION_INVOICE": LocationInvoice, "DEBIT_NOTE": DebitNote}.get(kind)
        obj = model.objects.filter(id=int(id_)).first() if model and id_.isdigit() else None
        if not obj:
            continue
        number = getattr(obj, "invoice_number", None) or getattr(obj, "debit_note_number", "")
        out.append({
            "documentType": kind, "id": obj.id, "number": number,
            "sent": bool(getattr(obj, "sent_date", None)), "paid": bool(getattr(obj, "paid", False)),
            "posted": bool(getattr(obj, "posted", False)),
        })
    return out


@api_view(["GET"])
def rows(request):
    tracker_type = _type(request.query_params)
    qs = TrackerRow.objects.filter(kind__in=ti.TRACKER_TYPES[tracker_type]).order_by("kind", "customer", "row_number")
    ids = _client_ids(request.query_params, required=False)
    if ids:
        qs = qs.filter(client_key=ti.client_key(ids))
    if kind := request.query_params.get("kind"):
        qs = qs.filter(kind=kind)
    if customer := request.query_params.get("customer"):
        qs = qs.filter(customer_key=customer.upper())
    data = []
    for r in qs[:3000]:
        data.append({
            "id": r.id, "kind": r.kind, "sheet": r.sheet_name, "row": r.row_number, "customer": r.customer,
            "month": r.month_of_service, "serviceType": r.service_type, "rig": r.rig,
            "invoiceNumbers": r.invoice_numbers, "data": r.data, "app": _app_status(r.matched),
        })
    imports = TrackerImport.objects.order_by("-id")
    last = next((i for i in imports[:200] if (not ids or sorted(i.client_ids or []) == ids)
                 and (i.counts or {}).get("type", "INVOICES") == tracker_type), None)
    return Response({
        "rows": data,
        "kinds": ti.KIND_LABELS,
        "customers": sorted(set(qs.values_list("customer", flat=True))),
        "lastImport": {"filename": last.filename, "at": last.created_at.isoformat(), "counts": last.counts} if last else None,
    })
