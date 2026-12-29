"""
GET /api/documents: invoices, location invoices, pro formas and debit notes in one paged list.

Filtering, counting and totals happen in the database; only one page of rows is sent. Params:
  kind      ALL | INVOICE | LOCATION | PROFORMA | DEBIT_NOTE
  q         words matched against number, client code/name, PO, SE, period, rig/location
  clientId, status (ALL | UNPAID | PAID | OVERDUE | NOT_SENT | SENT | REJECTED | CHECK_SAP),
  from, to  document date (yyyy-mm-dd), min, max (total)
  sort      date | -date | number | -number | total | -total | client | -client
  page (from 1), pageSize (10-100)
  kinds     optional comma list: only these tables (e.g. INVOICE,LOCATION,DEBIT_NOTE for tracking)
  full=1    each row also carries "record": the same object the table's own list endpoint returns
  stats=1   also "stats": tracking counts over those tables (total, posted, paid, rejected,
            awaitingSap, overdue), ignoring the other filters
"""
from django.db.models import Count, F, Q, Sum
from django.utils import timezone
from rest_framework.decorators import api_view
from rest_framework.response import Response

from api.lib.serial import num
from api.models import DebitNote, Invoice, LocationInvoice
from api.views.dashboard import stage
from api.lib.list_export import exportable

KINDS = ("INVOICE", "LOCATION", "PROFORMA", "DEBIT_NOTE")


class Source:
    """How one table maps onto the shared list."""

    def __init__(self, kind, qs, number, date, total, search, href, client_name=None):
        self.kind, self.qs, self.number, self.date, self.total = kind, qs, number, date, total
        self.search, self.href, self.client_name = search, href, client_name


def _sources():
    return [
        Source("INVOICE", Invoice.objects.select_related("client"), "invoice_number", "invoice_date", "total",
               ["invoice_number", "client__code", "client__name", "po_number", "se_number", "period", "rig_well_name",
                "non_po_ref_no"], "/invoices/{id}"),
        Source("LOCATION", LocationInvoice.objects.select_related("client"), "invoice_number", "invoice_date", "total",
               ["invoice_number", "client__code", "client_name", "po_number", "se_number", "period", "location_name"],
               "/location-invoices/{id}", "client_name"),
        Source("PROFORMA", Invoice.all_objects.filter(is_proforma=True).select_related("client"), "invoice_number",
               "invoice_date", "total", ["invoice_number", "client__code", "client__name", "po_number", "period"],
               "/invoices/{id}"),
        Source("DEBIT_NOTE", DebitNote.objects.select_related("client"), "debit_note_number", "date", "amount",
               ["debit_note_number", "client__code", "client__name", "description"], "/debit-notes/{id}"),
    ]


def _has(src: Source, field: str) -> bool:
    return field in {x.name for x in src.qs.model._meta.get_fields()}


def _status_q(src: Source, status: str, today: str):
    has = lambda f: _has(src, f)  # noqa: E731
    if status == "PAID":
        return Q(paid=True)
    if status == "UNPAID":
        return Q(paid=False)
    if status == "OVERDUE":
        return Q(paid=False, due_date__lt=today) if has("due_date") else None
    if status == "NOT_SENT":
        return Q(paid=False, sent_date__isnull=True)
    if status == "SENT":
        return Q(sent_date__isnull=False)
    if status == "REJECTED":
        return Q(rejected_date__isnull=False) & (Q(resubmitted_date__isnull=True) | Q(resubmitted_date__lt=F("rejected_date")))
    if status == "CHECK_SAP":
        return Q(sap_send_state="UNCERTAIN") if has("sap_send_state") else None
    return Q()


def _filtered(src: Source, p, today: str):
    qs = src.qs
    client_id = p.get("clientId")
    if client_id and str(client_id).isdigit():
        qs = qs.filter(client_id=int(client_id))
    for word in (p.get("q") or "").split()[:6]:
        cond = Q()
        for f in src.search:
            cond |= Q(**{f"{f}__icontains": word})
        qs = qs.filter(cond)
    if p.get("from"):
        qs = qs.filter(**{f"{src.date}__gte": p["from"][:10]})
    if p.get("to"):
        qs = qs.filter(**{f"{src.date}__lte": p["to"][:10] + "\uffff"})
    for key, op in (("min", "gte"), ("max", "lte")):
        try:
            if p.get(key) not in (None, ""):
                qs = qs.filter(**{f"{src.total}__{op}": float(p[key])})
        except ValueError:
            pass
    sq = _status_q(src, p.get("status") or "ALL", today)
    return None if sq is None else qs.filter(sq)


def _row(src: Source, obj) -> dict:
    client = getattr(obj, "client", None) if getattr(obj, "client_id", None) else None
    sub = []
    if src.kind == "LOCATION":
        sub = [obj.location_name or "", obj.period or ""]
    elif src.kind == "DEBIT_NOTE":
        sub = [(obj.description or "")[:60]]
    else:
        ref = (f"PO {obj.po_number}" if obj.po_number else "") or (f"SE {obj.se_number}" if obj.se_number else "")
        sub = [ref, obj.rig_well_name or "", obj.period or ""]
    return {
        "kind": src.kind,
        "id": obj.id,
        "number": getattr(obj, src.number),
        "clientId": getattr(obj, "client_id", None),
        "clientCode": getattr(client, "code", "") if client else "",
        "clientName": (getattr(obj, "client_name", None) or getattr(client, "name", "")) if client or src.client_name else "",
        "sub": " · ".join(x for x in sub if x),
        "date": (getattr(obj, src.date) or "")[:10],
        "dueDate": (getattr(obj, "due_date", None) or "")[:10] or None,
        "sentDate": (obj.sent_date or "")[:10] or None,
        "rejectedDate": (getattr(obj, "rejected_date", None) or "")[:10] or None,
        "resubmittedDate": (getattr(obj, "resubmitted_date", None) or "")[:10] or None,
        "currency": obj.currency or "NGN",
        "total": num(getattr(obj, src.total)),
        "paid": bool(obj.paid),
        "stage": "RAISED" if src.kind == "PROFORMA" else stage(obj),
        "href": src.href.format(id=obj.id),
        "createdAt": obj.created_at.isoformat() if obj.created_at else "",
    }


def _record(src: Source, obj) -> dict:
    """The full object, as GET /api/invoices, /api/location-invoices or /api/debit-notes returns it."""
    if src.kind in ("INVOICE", "PROFORMA"):
        from api.views.invoices import serialize_invoice
        return serialize_invoice(obj)
    if src.kind == "LOCATION":
        from api.views.location_invoices import serialize_location_invoice
        return serialize_location_invoice(obj)
    from api.views.debit_notes import serialize
    return serialize(obj, obj.client if obj.client_id else None)


def _stats(sources, today: str) -> dict:
    out = {"total": 0, "posted": 0, "paid": 0, "rejected": 0, "awaitingSap": 0, "overdue": 0}
    for src in sources:
        qs = src.qs
        out["total"] += qs.count()
        out["paid"] += qs.filter(paid=True).count()
        out["rejected"] += qs.filter(rejected_date__isnull=False).exclude(rejected_date="").count()
        sent = qs.filter(sent_date__isnull=False).exclude(sent_date="")
        if _has(src, "posted"):
            out["posted"] += qs.filter(posted=True).count()
            sent = sent.filter(posted=False)
        out["awaitingSap"] += sent.count()
        if _has(src, "due_date"):
            out["overdue"] += qs.filter(paid=False, due_date__isnull=False, due_date__lt=today).exclude(due_date="").count()
    return out


SORTS = {"date": "date", "number": "number", "total": "total", "client": "clientCode"}


@api_view(["GET"])
@exportable("documents")
def documents(request):
    p = request.query_params
    today = timezone.localdate().isoformat()
    kind = p.get("kind") or "ALL"
    try:
        page = max(1, int(p.get("page") or 1))
        size = min(50000 if p.get("format") == "xlsx" else 100, max(10, int(p.get("pageSize") or 25)))
    except ValueError:
        page, size = 1, 25
    sort = p.get("sort") or "-date"
    desc = sort.startswith("-")
    key = SORTS.get(sort.lstrip("-"), "date")

    sources = _sources()
    only = {k.strip().upper() for k in (p.get("kinds") or "").split(",") if k.strip()}
    if only:
        sources = [s for s in sources if s.kind in only]
    full = p.get("full") in ("1", "true")

    counts, totals, picked = {}, {}, []
    for src in sources:
        qs = _filtered(src, p, today)
        if qs is None:
            counts[src.kind] = 0
            continue
        counts[src.kind] = qs.count()
        if kind not in ("ALL", src.kind):
            continue
        for r in qs.values("currency").annotate(amount=Sum(src.total), n=Count("id")):
            slot = totals.setdefault(r["currency"] or "NGN", {"amount": 0.0, "count": 0})
            slot["amount"] = round(slot["amount"] + (num(r["amount"]) or 0), 2)
            slot["count"] += r["n"]
        order_field = {"date": src.date, "number": src.number, "total": src.total, "clientCode": "client__code"}[key]
        ordered = qs.order_by(f"-{order_field}" if desc else order_field, "-created_at", "-id")
        for o in ordered[: page * size]:  # enough of each table for this page
            r = _row(src, o)
            if full:
                r["_obj"], r["_src"] = o, src
            picked.append(r)

    def sort_key(r):
        v = r[key]
        return (v is None, v if v is not None else 0)

    picked.sort(key=lambda r: r["createdAt"], reverse=True)  # tie-break: newest first
    picked.sort(key=sort_key, reverse=desc)
    total_rows = sum(counts.values()) if kind == "ALL" else counts.get(kind, 0)
    rows = picked[(page - 1) * size: page * size]
    sent_rows = {id(r) for r in rows}
    for r in picked:
        o, s = r.pop("_obj", None), r.pop("_src", None)
        if o is not None and id(r) in sent_rows:
            r["record"] = _record(s, o)  # only the rows sent are serialised in full
    extra = {"stats": _stats(sources, today)} if p.get("stats") in ("1", "true") else {}
    return Response({
        "rows": rows,
        "total": total_rows,
        "page": page,
        "pageSize": size,
        "counts": {**counts, "ALL": sum(counts.values())},
        "totals": totals,
        **extra,
    })
