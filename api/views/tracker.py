"""Offline tracker upload: preview, import, and the uploaded rows next to the app's own data."""
from rest_framework.decorators import api_view
from rest_framework.response import Response

from api.lib import tracker_import as ti
from api.lib.errors import ApiError
from api.models import DebitNote, Invoice, LocationInvoice, TrackerImport, TrackerRow

MAX_BYTES = 15 * 1024 * 1024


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
def preview(request):
    _, sheets = _sheets(request)
    items = ti.plan(sheets)
    return Response({
        "sheets": [{"sheet": s, "kind": k, "label": ti.KIND_LABELS[k], "rows": len(r)} for s, k, r in sheets],
        "changes": sum(len(i["changes"]) for i in items),
        "notFound": sorted({p for i in items for p in i["problems"]}),
        "items": [i for i in items if i["changes"]][:500],
    })


@api_view(["POST"])
def do_import(request):
    name, sheets = _sheets(request)
    return Response(ti.apply(sheets, name, request.user))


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
    qs = TrackerRow.objects.order_by("kind", "customer", "row_number")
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
    last = TrackerImport.objects.order_by("-id").first()
    return Response({
        "rows": data,
        "kinds": ti.KIND_LABELS,
        "customers": sorted(set(TrackerRow.objects.values_list("customer", flat=True))),
        "lastImport": {"filename": last.filename, "at": last.created_at.isoformat(), "counts": last.counts} if last else None,
    })
