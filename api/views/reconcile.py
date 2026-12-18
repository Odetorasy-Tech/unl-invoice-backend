"""WCC <-> SE: manual linking of what the automatic linking missed, and reconciliation (covering)."""
from rest_framework import serializers
from rest_framework.decorators import api_view
from rest_framework.response import Response

from api.lib import reconcile as rc
from api.lib.errors import ApiError
from api.lib.validate import int_param, parse
from api.models import Client, SeCoverage, ServiceEntry, Wcc


def _se(se_id):
    se = ServiceEntry.objects.filter(id=se_id).first()
    if not se:
        raise ApiError("SE not found. Refresh the page.", 404)
    return se


def _wcc(wcc_id):
    w = Wcc.objects.filter(id=wcc_id).first()
    if not w:
        raise ApiError("WCC not found. Refresh the page.", 404)
    return w


def _wcc_brief(w, pair=None, locations=None):
    bal, st = pair or rc.balances([w])[w.id]
    rate = rc.rate_for(w, locations)
    return {"fxRate": float(rate) if rate else None,"id": w.id, "wccNumber": w.wcc_number, "clientId": w.client_id, "poNumber": w.po_number,
            "wellName": w.well_name, "jobDescription": w.job_description,
            "createdAt": w.created_at.isoformat() if w.created_at else None,
            "status": st, "statusLabel": rc.STATUS_LABELS[st], "balance": rc._f(bal)}


# ---------------------------------------------------------------- linking


class LinkBody(serializers.Serializer):
    wccId = serializers.IntegerField()


@api_view(["POST"])
def link(request, se_id):
    """Links an SE the automatic linking could not match to its WCC."""
    se = _se(se_id)
    w = _wcc(parse(LinkBody, request.data)["wccId"])
    if se.wcc_id == w.id:
        return Response({"ok": True})
    if se.wcc_id and rc.active(se_id=se.id).exists():
        raise ApiError(f"SE {se.se_number} is already reconciled against WCC {se.wcc_id}. Reverse those covers first.", 400)
    if se.client_id and w.client_id and se.client_id != w.client_id:
        raise ApiError("That WCC belongs to another client.", 400)
    se.wcc_id, se.client_id = w.id, se.client_id or w.client_id
    se.po_number = se.po_number or (w.po_number or "")
    se.save(update_fields=["wcc_id", "client_id", "po_number"])
    return Response({"ok": True})


@api_view(["GET"])
def wcc_candidates(request, se_id):
    """WCCs that could be this SE's (same client; same PO first). Before creating a new WCC, reuse one of these."""
    se = _se(se_id)
    qs = Wcc.objects.all()
    if se.client_id:
        qs = qs.filter(client_id=se.client_id)
    wccs = list(qs.order_by("-created_at")[:300])
    po = (se.po_number or "").strip().upper()
    pairs = rc.balances(wccs)
    locs = rc.locations_for(wccs)
    same_po = [w for w in wccs if po and (w.po_number or "").strip().upper() == po]
    others = [w for w in wccs if w not in same_po and pairs[w.id][1] not in ("COVERED", "COVERED_BY_EXCESS")]
    return Response({
        "samePo": [_wcc_brief(w, pairs[w.id], locs) for w in same_po],
        "others": [_wcc_brief(w, pairs[w.id], locs) for w in others[:100]],
    })


# ---------------------------------------------------------------- reconciliation


@api_view(["GET"])
def overview(request):
    """SEs with money left to use, WCCs not covered, and the total outstanding WCC value."""
    client_id = int_param(request.query_params.get("clientId"))
    ses = ServiceEntry.objects.all()
    if client_id:
        ses = ses.filter(client_id=client_id)
    ses = list(ses.order_by("-created_at")[:500])
    rows = list(rc.active(se_id__in=[s.id for s in ses]))
    by_se = {}
    for r in rows:
        by_se.setdefault(r.se_id, []).append(r)
    clients = dict(Client.objects.values_list("id", "code"))
    wcc_numbers = dict(Wcc.objects.filter(id__in=[s.wcc_id for s in ses if s.wcc_id]).values_list("id", "wcc_number"))
    se_out = []
    for s in ses:
        bal = rc.se_balance(s, by_se.get(s.id, []))
        se_out.append({
            "id": s.id, "seNumber": s.se_number, "clientId": s.client_id, "clientCode": clients.get(s.client_id, ""),
            "wccId": s.wcc_id, "wccNumber": wcc_numbers.get(s.wcc_id, "") if s.wcc_id else "",
            "poNumber": s.po_number, "balance": rc._f(bal),
            "hasLeft": any(bal[c]["left"] > 0 for c in rc.CURRENCIES),
        })
    return Response({"ses": se_out, "outstanding": rc.outstanding_totals(client_id)})


@api_view(["GET"])
def se_detail(request, se_id):
    """One SE: what it has left, its own WCC, and the client's WCCs still needing cover."""
    se = _se(se_id)
    own = Wcc.objects.filter(id=se.wcc_id).first() if se.wcc_id else None
    qs = Wcc.objects.all()
    if se.client_id:
        qs = qs.filter(client_id=se.client_id)
    others = [w for w in qs.order_by("created_at") if not own or w.id != own.id]
    every = others + ([own] if own else [])
    pairs = rc.balances(every)
    locs = rc.locations_for(every)
    open_others = [_wcc_brief(w, pairs[w.id], locs) for w in others
                   if pairs[w.id][1] not in ("COVERED", "COVERED_BY_EXCESS")]
    own_brief = _wcc_brief(own, pairs[own.id], locs) if own else None
    return Response({
        "se": {"id": se.id, "seNumber": se.se_number, "clientId": se.client_id, "wccId": se.wcc_id,
               "poNumber": se.po_number, "balance": rc._f(rc.se_balance(se))},
        "ownWcc": own_brief,
        "ownCovered": bool(own_brief and own_brief["status"] in ("COVERED", "COVERED_BY_EXCESS")),
        "otherWccs": open_others[:200],
        "coverages": [rc.coverage_json(r, ses={se.id: se}) for r in SeCoverage.objects.filter(se_id=se.id).order_by("-created_at")],
    })


@api_view(["GET"])
def wcc_detail(request, wcc_id):
    return Response(rc.wcc_view(_wcc(wcc_id)))


class CoverBody(serializers.Serializer):
    seId = serializers.IntegerField()
    wccId = serializers.IntegerField()
    seCurrency = serializers.ChoiceField(choices=["USD", "NGN"])
    wccCurrency = serializers.ChoiceField(choices=["USD", "NGN"])
    amount = serializers.DecimalField(max_digits=20, decimal_places=2)
    note = serializers.CharField(required=False, allow_blank=True, default="")


class CoverManyBody(serializers.Serializer):
    covers = CoverBody(many=True, allow_empty=False)


@api_view(["POST"])
def cover(request):
    """Records covers (one or several ticked WCCs). All or nothing."""
    from django.db import transaction

    body = parse(CoverManyBody, request.data)
    made = []
    with transaction.atomic():
        for c in body["covers"]:
            made.append(rc.cover(_se(c["seId"]), _wcc(c["wccId"]), se_currency=c["seCurrency"],
                                 wcc_currency_=c["wccCurrency"], amount=c["amount"], note=c.get("note", ""),
                                 user=request.user))
    return Response({"coverages": [rc.coverage_json(r) for r in made]}, status=201)


class ReverseBody(serializers.Serializer):
    reason = serializers.CharField(required=False, allow_blank=True, default="")


@api_view(["POST"])
def reverse(request, coverage_id):
    r = SeCoverage.objects.filter(id=coverage_id).first()
    if not r:
        raise ApiError("Cover not found. Refresh the page.", 404)
    rc.reverse(r, request.user, parse(ReverseBody, request.data).get("reason", ""))
    return Response(rc.coverage_json(r))
