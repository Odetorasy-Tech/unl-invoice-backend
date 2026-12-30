"""WCC / PFI <-> SE: linking SEs to what they were issued against, the reconciliation view, and using excess."""
from rest_framework import serializers
from rest_framework.decorators import api_view
from rest_framework.response import Response

from api.lib import reconcile as rc
from api.lib.errors import ApiError
from api.lib.validate import int_param, parse
from api.models import Invoice, SeCoverage, ServiceEntry, Wcc
from api.lib.list_export import exportable


def _se(se_id):
    se = ServiceEntry.objects.filter(id=se_id).first()
    if not se:
        raise ApiError("SE not found. Refresh the page.", 404)
    return se


def _kind(v):
    k = str(v or "WCC").upper()
    if k not in rc.KINDS:
        raise ApiError("Pick WCC or PFI.", 400)
    return k


def _summary(v):
    """A list row: everything but the SE details."""
    return {k: x for k, x in v.items() if k != "ses"}


# ---------------------------------------------------------------- linking


class LinkBody(serializers.Serializer):
    kind = serializers.ChoiceField(choices=list(rc.KINDS), required=False, default="WCC")
    id = serializers.IntegerField(required=False)
    wccId = serializers.IntegerField(required=False)  # older screens


@api_view(["POST"])
def link(request, se_id):
    """Links an SE to the WCC or PFI it was issued against (only while it has no link yet)."""
    se = _se(se_id)
    b = parse(LinkBody, request.data)
    kind, doc_id = b["kind"], b.get("id") or b.get("wccId")
    if not doc_id:
        raise ApiError("Pick the WCC or PFI.", 400)
    doc = rc.get_doc(kind, doc_id)
    current = ("WCC", se.wcc_id) if se.wcc_id else ("PFI", se.pfi_id) if se.pfi_id else None
    if current == (doc.kind, doc.id):
        return Response({"ok": True})
    if current:
        raise ApiError(f"SE {se.se_number} was issued against {current[0]} {rc.get_doc(*current).number}. "
                       "An SE keeps the document it was issued against; use its excess to cover other documents.", 400)
    if se.client_id and doc.client_id and se.client_id != doc.client_id:
        raise ApiError("That document belongs to another client.", 400)
    se.wcc_id = doc.id if doc.kind == "WCC" else None
    se.pfi_id = doc.id if doc.kind == "PFI" else None
    se.client_id = se.client_id or doc.client_id
    se.save(update_fields=["wcc_id", "pfi_id", "client_id"])
    rc.log(se.id, "LINKED", f"Issued against {doc.kind} {doc.number}", request.user)
    return Response({"ok": True})


@api_view(["GET"])
def candidates(request, se_id):
    """WCCs and PFIs this SE could have been issued against (same client; same PO first)."""
    se = _se(se_id)
    wccs = Wcc.objects.all()
    if se.client_id:
        wccs = wccs.filter(client_id=se.client_id)
    docs = rc.wcc_docs(wccs.order_by("-created_at")[:300]) + rc.pfi_docs(se.client_id)[-200:]
    views = rc.compute(docs)
    po = (se.po_number or "").strip().upper()

    def po_of(d):
        return (getattr(d.obj, "po_number", "") or "").strip().upper()

    rows = [{**_summary(views[(d.kind, d.id)]), "poNumber": getattr(d.obj, "po_number", "")} for d in docs]
    same = [r for r, d in zip(rows, docs, strict=True) if po and po_of(d) == po]
    others = [r for r in rows if r not in same and r["status"] in ("RAISED_SENT", "PARTIAL_SE")]
    return Response({"samePo": same, "others": others[:150]})


# ---------------------------------------------------------------- views


@api_view(["GET"])
@exportable("reconcile")
def overview(request):
    """Documents of one kind (WCC or PFI) with their reconciliation, plus totals."""
    kind = _kind(request.query_params.get("kind"))
    client_id = int_param(request.query_params.get("clientId"))
    if kind == "WCC":
        qs = Wcc.objects.all()
        if client_id:
            qs = qs.filter(client_id=client_id)
        docs = rc.wcc_docs(qs.order_by("-created_at")[:1000])
    else:
        docs = rc.pfi_docs(client_id)[::-1][:1000]
    computed = rc.compute(docs)
    views = [computed[(d.kind, d.id)] for d in docs]
    totals = rc.outstanding_totals(views)
    excess = {c: sum(v["availableExcess"][c] for v in views) for c in rc.CURRENCIES}
    return Response({"kind": kind, "docs": [_summary(v) for v in views], "outstanding": totals, "availableExcess": excess})


@api_view(["GET"])
def doc_detail(request, kind, doc_id):
    return Response(rc.view(rc.get_doc(_kind(kind), doc_id)))


@api_view(["GET"])
def se_detail(request, se_id):
    return Response(rc.se_story(_se(se_id)))


@api_view(["GET"])
def se_search(request):
    """Find an SE by number: what was it issued against, and what happened to it."""
    q = (request.query_params.get("q") or "").strip().upper()
    if not q:
        return Response([])
    ses = ServiceEntry.objects.filter(se_number__icontains=q).order_by("se_number")[:20]
    return Response([{"id": s.id, "seNumber": s.se_number, "wccId": s.wcc_id, "pfiId": s.pfi_id} for s in ses])


@api_view(["GET"])
def targets(request, se_id):
    """Documents this SE's excess may cover: same kind as its own, same client, still needing cover."""
    se = _se(se_id)
    kind = "WCC" if se.wcc_id else "PFI" if se.pfi_id else None
    if not kind:
        return Response([])
    own = se.wcc_id or se.pfi_id
    if kind == "WCC":
        qs = Wcc.objects.exclude(id=own)
        if se.client_id:
            qs = qs.filter(client_id=se.client_id)
        docs = rc.wcc_docs(qs.order_by("created_at"))
    else:
        docs = [d for d in rc.pfi_docs(se.client_id) if d.id != own]
    views = rc.compute(docs)
    out = [_summary(views[(d.kind, d.id)]) for d in docs]
    return Response([v for v in out if any(v["outstanding"][c] > 0 for c in rc.CURRENCIES)])


class UseBody(serializers.Serializer):
    seId = serializers.IntegerField()
    targetKind = serializers.ChoiceField(choices=list(rc.KINDS))
    targetId = serializers.IntegerField()
    targetCurrency = serializers.ChoiceField(choices=["USD", "NGN"])
    amount = serializers.DecimalField(max_digits=20, decimal_places=2)  # in targetCurrency: what it covers
    note = serializers.CharField(required=False, allow_blank=True, default="")
    dryRun = serializers.BooleanField(required=False, default=False)  # only show how it would be taken


@api_view(["POST"])
def use_excess(request):
    """Covers `amount` of the target in targetCurrency: the SE's same-currency excess first, then the
    other currency at the agreed rate. dryRun: return the split without saving."""
    b = parse(UseBody, request.data)
    se, target = _se(b["seId"]), rc.get_doc(b["targetKind"], b["targetId"])
    if b.get("dryRun"):
        plan = rc.plan_use(se, target, b["targetCurrency"], b["amount"])
        return Response({
            "parts": [{"seCurrency": c, "seAmount": float(a), "targetAmount": float(t), "fxRate": float(r) if r else None}
                      for c, a, t, r in plan["parts"]],
            "free": {c: float(v) for c, v in plan["free"].items()}, "need": float(plan["need"]),
        })
    rows = rc.use_excess_auto(se, target, target_currency=b["targetCurrency"], amount=b["amount"],
                              note=b.get("note", ""), user=request.user)
    return Response([rc.coverage_json(r) for r in rows], status=201)


class ReverseBody(serializers.Serializer):
    reason = serializers.CharField(required=False, allow_blank=True, default="")


@api_view(["POST"])
def reverse(request, coverage_id):
    r = SeCoverage.objects.filter(id=coverage_id).first()
    if not r:
        raise ApiError("Not found. Refresh the page.", 404)
    rc.reverse(r, request.user, parse(ReverseBody, request.data).get("reason", ""))
    return Response(rc.coverage_json(r))


@api_view(["GET"])
def pfi_for_invoice(request, invoice_id):
    """The reconciliation of a pro forma invoice (or the invoice it was converted into)."""
    inv = Invoice.all_objects.filter(id=invoice_id).first()
    if not inv or not rc.is_pfi(inv):
        return Response(None)
    return Response(rc.view(rc.get_doc("PFI", inv.id)))


@api_view(["GET"])
def document_flow(request, kind, doc_id):
    """WCC/PFI -> SE -> invoice -> SAP -> sent -> payment advice -> receipt -> paid, around one document."""
    from api.lib import flow

    k = str(kind).upper()
    if k not in ("WCC", "PFI", "SE", "INVOICE", "LOCATION_INVOICE"):
        raise ApiError("Unknown document type.", 400)
    return Response(flow.flow(k, doc_id))


# ---------------------------------------------------------------- where the excess came from (line by line)


@api_view(["GET"])
@exportable("excess")
def excess_breakdown(request, kind, doc_id):
    """The WCC/PFI line by line against what its SEs billed, suggestions, and the excess log."""
    from api.lib import excess_lines

    return Response(excess_lines.breakdown(rc.get_doc(_kind(kind), doc_id)))


class ExcessItemBody(serializers.Serializer):
    seId = serializers.IntegerField()
    wccLineId = serializers.IntegerField(required=False, allow_null=True)
    component = serializers.CharField(max_length=500)
    reason = serializers.ChoiceField(choices=["QTY", "RATE", "NOT_ON_DOC", "AMOUNT", "OTHER"], required=False, default="OTHER")
    currency = serializers.ChoiceField(choices=["USD", "NGN"])
    unit = serializers.CharField(max_length=40, required=False, allow_blank=True, default="")
    allowedQty = serializers.DecimalField(max_digits=14, decimal_places=4, required=False, allow_null=True)
    billedQty = serializers.DecimalField(max_digits=14, decimal_places=4, required=False, allow_null=True)
    excessQty = serializers.DecimalField(max_digits=14, decimal_places=4, required=False, allow_null=True)
    unitRate = serializers.DecimalField(max_digits=20, decimal_places=4, required=False, allow_null=True)
    amount = serializers.DecimalField(max_digits=20, decimal_places=2, required=False, allow_null=True)
    note = serializers.CharField(required=False, allow_blank=True, default="")


@api_view(["GET", "POST"])
def excess_items(request, kind, doc_id):
    """GET the excess log of a WCC/PFI (?all=1 with removed ones); POST logs one line."""
    from api.lib import excess_lines

    doc = rc.get_doc(_kind(kind), doc_id)
    if request.method == "POST":
        x = excess_lines.save_item(doc, parse(ExcessItemBody, request.data), request.user)
        return Response(excess_lines.item_json(x), status=201)
    return Response(excess_lines.items_for(doc.kind, doc.id, include_removed=request.query_params.get("all") == "1"))


@api_view(["PUT", "DELETE"])
def excess_item(request, item_id):
    from api.lib import excess_lines
    from api.models import SeExcessItem

    x = SeExcessItem.objects.filter(id=item_id, removed_at__isnull=True).first()
    if not x:
        raise ApiError("That excess line was not found. Refresh the page.", 404)
    doc = rc.get_doc(x.doc_kind, x.doc_id)
    if request.method == "DELETE":
        excess_lines.remove_item(x, request.user)
        return Response({"removed": True})
    x = excess_lines.save_item(doc, parse(ExcessItemBody, request.data), request.user, item=x)
    return Response(excess_lines.item_json(x))


class LineLinkBody(serializers.Serializer):
    lineRef = serializers.CharField(max_length=60)
    # a WCC / PFI line key; "" = not on the document; null = let the app match it again
    docLineKey = serializers.CharField(max_length=40, allow_blank=True, allow_null=True)


@api_view(["PUT"])
def line_link(request, kind, doc_id):
    """Says which WCC / PFI line an invoice line bills. Returns the new breakdown."""
    from api.lib import excess_lines

    b = parse(LineLinkBody, request.data)
    doc = rc.get_doc(_kind(kind), doc_id)
    excess_lines.set_line_link(doc, b["lineRef"], b["docLineKey"], user=request.user)
    return Response(excess_lines.breakdown(rc.get_doc(_kind(kind), doc_id)))


class LineCoverBody(serializers.Serializer):
    fromKey = serializers.CharField(max_length=40)
    toKey = serializers.CharField(max_length=40)
    # empty: as much as both lines allow
    amount = serializers.DecimalField(max_digits=20, decimal_places=2, required=False, allow_null=True)
    note = serializers.CharField(required=False, allow_blank=True, default="")


@api_view(["POST"])
def line_covers(request, kind, doc_id):
    """The excess on one line covers another line of the same WCC / PFI. Returns the new breakdown."""
    from api.lib import excess_lines

    b = parse(LineCoverBody, request.data)
    doc = rc.get_doc(_kind(kind), doc_id)
    excess_lines.add_cover(doc, b["fromKey"], b["toKey"], b.get("amount"), b.get("note") or "", user=request.user)
    return Response(excess_lines.breakdown(rc.get_doc(_kind(kind), doc_id)))


@api_view(["DELETE"])
def line_cover(request, kind, doc_id, cover_id):
    """Takes a cover back: the excess returns to its line, the other line is not invoiced again."""
    from api.lib import excess_lines

    doc = rc.get_doc(_kind(kind), doc_id)
    excess_lines.remove_cover(doc, cover_id, user=request.user)
    return Response(excess_lines.breakdown(rc.get_doc(_kind(kind), doc_id)))
