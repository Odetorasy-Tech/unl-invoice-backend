"""Service entries (SE): list, edit, link existing data, WCC balances and excess knock-offs."""
from decimal import Decimal

from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from rest_framework import serializers
from rest_framework.decorators import api_view
from rest_framework.response import Response

from api.lib import reconcile
from api.lib import service_entries as se_lib
from api.lib.errors import ApiError
from api.lib.validate import int_param, parse
from api.models import Client, Invoice, LocationInvoice, ServiceEntry, Wcc, WccExcessApplication
from api.lib.list_export import exportable


def _num(v):
    return float(v) if v is not None else None


def _se_json(se, invoices, wccs, clients):
    w = wccs.get(se.wcc_id)
    invs = invoices.get(se.se_number, [])
    billed = {"USD": 0.0, "NGN": 0.0}
    for i in invs:
        billed[i["currency"]] = billed.get(i["currency"], 0.0) + i["amount"]
    eff = se_lib.effective_amounts(se, invs)
    return {
        "id": se.id,
        "seNumber": se.se_number,
        "clientId": se.client_id,
        "clientName": clients.get(se.client_id),
        "wccId": se.wcc_id,
        "pfiId": se.pfi_id,
        "wccNumber": w.wcc_number if w else None,
        "wccDescription": (w.job_description or "") if w else None,
        "poNumber": se.po_number,
        "amountUsd": _num(se.amount_usd),
        "amountNgn": _num(se.amount_ngn),
        # the SE's amount, or what its invoices billed before VAT when it has none
        "effectiveUsd": float(eff["USD"]) if eff["USD"] is not None else None,
        "effectiveNgn": float(eff["NGN"]) if eff["NGN"] is not None else None,
        "amountFromInvoices": se.amount_usd is None and se.amount_ngn is None and bool(invs),
        "seDate": se.se_date.isoformat() if se.se_date else None,
        "notes": se.notes,
        "invoices": invs,
        "invoicedUsd": billed["USD"],
        "invoicedNgn": billed["NGN"],
    }


def _serialize(ses):
    ses = list(ses)
    invoices = se_lib.invoices_by_se([s.se_number for s in ses])
    wccs = {w.id: w for w in Wcc.objects.filter(id__in={s.wcc_id for s in ses if s.wcc_id})}
    clients = dict(Client.objects.filter(id__in={s.client_id for s in ses if s.client_id}).values_list("id", "name"))
    return [_se_json(s, invoices, wccs, clients) for s in ses]


class SeBody(serializers.Serializer):
    seNumber = serializers.CharField(max_length=60)
    clientId = serializers.IntegerField(required=False, allow_null=True)
    wccId = serializers.IntegerField(required=False, allow_null=True)
    poNumber = serializers.CharField(required=False, allow_blank=True, default="")
    amountUsd = serializers.DecimalField(max_digits=20, decimal_places=2, required=False, allow_null=True)
    amountNgn = serializers.DecimalField(max_digits=20, decimal_places=2, required=False, allow_null=True)
    seDate = serializers.DateField(required=False, allow_null=True)
    notes = serializers.CharField(required=False, allow_blank=True, default="")
    # moving an invoiced SE to the right WCC (it was linked to the wrong one): why
    correctionReason = serializers.CharField(required=False, allow_blank=True, default="")
    # the person saw the "looks like a duplicate" warning and chose to save anyway
    allowDuplicate = serializers.BooleanField(required=False, default=False)


def possible_duplicates(b, exclude_id=None) -> list:
    """Other SEs that look like this one: same WCC with the same amount, or same PO with the same amount."""
    usd, ngn = b.get("amountUsd"), b.get("amountNgn")
    if not usd and not ngn:
        return []
    amount_q = Q()
    if usd:
        amount_q |= Q(amount_usd=usd)
    if ngn:
        amount_q |= Q(amount_ngn=ngn)
    where = Q()
    if b.get("wccId"):
        where |= Q(wcc_id=b["wccId"])
    po = (b.get("poNumber") or "").strip()
    if po:
        where |= Q(po_number__iexact=po)
    if not where:
        return []
    out = []
    for se in ServiceEntry.objects.filter(where & amount_q).exclude(id=exclude_id or 0)[:10]:
        why = "same WCC and amount" if b.get("wccId") and se.wcc_id == b["wccId"] else "same PO and amount"
        out.append({"id": se.id, "seNumber": se.se_number, "reason": why,
                    "amountUsd": float(se.amount_usd) if se.amount_usd else None,
                    "amountNgn": float(se.amount_ngn) if se.amount_ngn else None})
    return out


def _duplicate_guard(b, exclude_id=None):
    if b.get("allowDuplicate"):
        return
    dups = possible_duplicates(b, exclude_id)
    if dups:
        raise ApiError("This SE looks like one already in the app.", 409,
                       extra={"code": "possible_duplicate", "duplicates": dups})


def _changes(se, b) -> list:
    """What an edit changes, for the SE's history."""
    out = []
    for label, old, new in (("USD amount", se.amount_usd, b.get("amountUsd")), ("NGN amount", se.amount_ngn, b.get("amountNgn")),
                            ("SE date", se.se_date, b.get("seDate")), ("PO", se.po_number, (b.get("poNumber") or "").strip())):
        if str(old or "") != str(new or ""):
            out.append(f"{label}: {old or '-'} to {new or '-'}")
    return out


def _guard_link(se, b, user=None):
    """
    An SE keeps the WCC/PFI it was issued against. A wrong link can still be corrected:
    - not invoiced yet: freely
    - invoiced: by an approver or admin, with a reason (kept in the SE's history)
    - never while its excess is used elsewhere (reverse those uses first)
    Returns the correction reason when one was needed.
    """
    new = b.get("wccId")
    if se.id is None or (se.wcc_id or None) == (new or None) or (not se.wcc_id and not se.pfi_id):
        return None
    from api.lib import reconcile
    from api.lib.permissions import denied_message, has_role

    if reconcile.active(se_id=se.id, kind="EXCESS").exists():
        raise ApiError(f"SE {se.se_number}'s excess is used on other WCCs. Reverse those uses first (Reconcile page, "
                       "Excess history), then change its WCC.", 400)
    if not se_lib.invoices_by_se([se.se_number]).get(se.se_number):
        return None
    reason = (b.get("correctionReason") or "").strip()
    if not reason:
        raise ApiError(f"SE {se.se_number} is already invoiced. To move it to the right WCC, say why the link was "
                       "wrong (it is kept in the SE's history).", 409)
    if not has_role(user, "APPROVER"):
        raise ApiError(denied_message(user, "APPROVER"), 403)
    return reason


def _apply(se, b):
    if b.get("wccId"):
        w = Wcc.objects.filter(id=b["wccId"]).first()
        if not w:
            raise ApiError("That WCC no longer exists. Pick another one.", 400)
        if b.get("clientId") and w.client_id != b["clientId"]:
            raise ApiError("The WCC belongs to a different client than the one chosen for this SE.", 400)
        se.client_id = w.client_id
    else:
        se.client_id = b.get("clientId")
    if b.get("wccId") or not se.pfi_id:
        se.wcc_id = b.get("wccId")
    if se.wcc_id:
        se.pfi_id = None
    se.po_number = (b.get("poNumber") or "").strip()
    se.amount_usd = b.get("amountUsd")
    se.amount_ngn = b.get("amountNgn")
    se.se_date = b.get("seDate")
    se.notes = b.get("notes") or ""
    se.updated_at = timezone.now()


@api_view(["GET", "POST"])
@exportable("service_entries")
def service_entries(request):
    if request.method == "GET":
        qs = ServiceEntry.objects.order_by("-id")
        q = (request.query_params.get("q") or "").strip()
        if q:
            wcc_ids = list(Wcc.objects.filter(wcc_number__icontains=q).values_list("id", flat=True))
            qs = qs.filter(Q(se_number__icontains=q) | Q(po_number__icontains=q) | Q(wcc_id__in=wcc_ids))
        if client_id := int_param(request.query_params.get("clientId")):
            qs = qs.filter(client_id=client_id)
        if wcc_id := int_param(request.query_params.get("wccId")):
            qs = qs.filter(wcc_id=wcc_id)
        if request.query_params.get("filter") == "no_wcc":
            qs = qs.filter(wcc_id__isnull=True, pfi_id__isnull=True)
        data = _serialize(qs[:50000 if request.query_params.get("format") == "xlsx" else 1000])
        if request.query_params.get("filter") == "no_invoice":
            data = [d for d in data if not d["invoices"]]
        return Response(data)

    b = parse(SeBody, request.data)
    number = se_lib.norm(b["seNumber"])
    if ServiceEntry.objects.filter(se_number=number).exists():
        raise ApiError(f"SE {number} already exists. Search for it and edit it instead.", 400)
    _duplicate_guard(b)
    se = ServiceEntry(se_number=number)
    _apply(se, b)
    se.save()
    from api.lib import reconcile

    reconcile.log(se.id, "RECORDED", "SE recorded" + (f" against WCC {se.wcc_id}" if se.wcc_id else ""), request.user)
    return Response(_serialize([se])[0], status=201)


@api_view(["GET", "PUT", "DELETE"])
def service_entry_item(request, se_id):
    se = ServiceEntry.objects.filter(id=se_id).first()
    if not se:
        raise ApiError("We could not find that SE. It may have been deleted.", 404)
    if request.method == "GET":
        return Response(_serialize([se])[0])
    if request.method == "DELETE":
        if se_lib.invoices_by_se([se.se_number]).get(se.se_number):
            raise ApiError("Invoices use this SE, so it can't be deleted. Change the SE on those invoices first.", 400)
        se.delete()
        return Response(status=204)
    b = parse(SeBody, request.data)
    number = se_lib.norm(b["seNumber"])
    if number != se.se_number and ServiceEntry.objects.filter(se_number=number).exists():
        raise ApiError(f"SE {number} already exists.", 400)
    moved = (b.get("wccId") or None) != (se.wcc_id or None) or (b.get("poNumber") or "").strip().upper() != (se.po_number or "").upper()
    if moved or _num(b.get("amountUsd")) != _num(se.amount_usd) or _num(b.get("amountNgn")) != _num(se.amount_ngn):
        _duplicate_guard(b, se.id)
    from api.lib import reconcile

    with transaction.atomic():
        reason = _guard_link(se, b, request.user)
        changes = _changes(se, b)
        old_number, old_wcc = se.se_number, se.wcc_id
        se_lib.rename(se, number)  # also updates invoices and WCC lines that carry the old number
        _apply(se, b)
        se.save()
        if number != old_number:
            changes.append(f"number: {old_number} to {number}")
        if (old_wcc or None) != (se.wcc_id or None):
            changes.append(f"WCC link corrected: {old_wcc or '-'} to {se.wcc_id or '-'}"
                           + (f" (reason: {reason})" if reason else ""))
        if changes:
            reconcile.log(se.id, "AMENDED", "; ".join(changes), request.user)
    return Response(_serialize([se])[0])


@api_view(["POST"])
def sync(request):
    """Creates and links SEs from the SE numbers already on WCCs and invoices."""
    return Response(se_lib.sync())


@api_view(["GET"])
def needs_linking(request):
    """What the automatic linking could not settle, for a person to fix."""
    ses = _serialize(ServiceEntry.objects.filter(wcc_id__isnull=True, pfi_id__isnull=True).order_by("se_number")[:500])
    with_se = set(ServiceEntry.objects.exclude(wcc_id__isnull=True).values_list("wcc_id", flat=True))
    clients = dict(Client.objects.values_list("id", "name"))
    wccs = [
        {"id": w.id, "wccNumber": w.wcc_number, "clientName": clients.get(w.client_id), "poNumber": w.po_number,
         "jobDescription": w.job_description, "totalUsd": _num(w.total_usd), "totalNgn": _num(w.total_ngn)}
        for w in Wcc.objects.exclude(id__in=with_se).order_by("-id")[:500]
    ]
    # WCC-based invoices without an SE: all location invoices, and normal invoices whose PO is on a WCC
    wcc_pos = {p.strip().upper() for p in Wcc.objects.exclude(po_number__isnull=True).values_list("po_number", flat=True) if p}
    no_se = Q(se_number__isnull=True) | Q(se_number="")
    invoices = [
        {"documentType": "LOCATION_INVOICE", "id": i.id, "invoiceNumber": i.invoice_number, "clientName": i.client_name,
         "poNumber": i.po_number, "invoiceDate": i.invoice_date}
        for i in LocationInvoice.objects.filter(no_se).order_by("-id")[:500]
    ] + [
        {"documentType": "INVOICE", "id": i.id, "invoiceNumber": i.invoice_number, "clientName": clients.get(i.client_id),
         "poNumber": i.po_number, "invoiceDate": i.invoice_date}
        for i in Invoice.objects.filter(no_se).exclude(po_number__isnull=True).order_by("-id")[:2000]
        if (i.po_number or "").strip().upper() in wcc_pos
    ]
    return Response({"serviceEntries": ses, "wccs": wccs, "invoices": invoices})


class InvoiceSeBody(serializers.Serializer):
    documentType = serializers.ChoiceField(choices=["INVOICE", "LOCATION_INVOICE"])
    id = serializers.IntegerField()
    seNumber = serializers.CharField(max_length=60)


@api_view(["POST"])
def link_invoice(request):
    """Puts an SE on an invoice that has none (from the Needs linking list)."""
    b = parse(InvoiceSeBody, request.data)
    model = Invoice if b["documentType"] == "INVOICE" else LocationInvoice
    inv = model.objects.filter(id=b["id"]).first()
    if not inv:
        raise ApiError("We could not find that invoice. It may have been deleted.", 404)
    se = se_lib.ensure(b["seNumber"], client_id=inv.client_id, po_number=inv.po_number)
    if se.client_id and se.client_id != inv.client_id:
        raise ApiError("This SE belongs to a different client than the invoice.", 400)
    inv.se_number = se.se_number
    inv.updated_at = timezone.now()
    inv.save(update_fields=["se_number", "updated_at"])
    return Response(_serialize([se])[0])


# ---------------------------------------------------------------- WCC balance and excess


def _wcc_json(w, clients=None):
    clients = clients or {}
    return {"id": w.id, "wccNumber": w.wcc_number, "clientId": w.client_id, "clientName": clients.get(w.client_id),
            "jobDescription": w.job_description, "poNumber": w.po_number}


def _app_json(a, wccs):
    return {
        "id": a.id, "fromWccId": a.from_wcc_id, "toWccId": a.to_wcc_id,
        "fromWccNumber": getattr(wccs.get(a.from_wcc_id), "wcc_number", None),
        "toWccNumber": getattr(wccs.get(a.to_wcc_id), "wcc_number", None),
        "currency": a.currency, "amount": float(a.amount), "note": a.note, "createdAt": a.created_at.isoformat(),
    }


@api_view(["GET"])
def wcc_service_entries(request, wcc_id):
    w = Wcc.objects.filter(id=wcc_id).first()
    if not w:
        raise ApiError("We could not find that WCC. It may have been deleted.", 404)
    ses = list(ServiceEntry.objects.filter(wcc_id=w.id).order_by("se_number"))
    apps = list(WccExcessApplication.objects.filter(Q(from_wcc_id=w.id) | Q(to_wcc_id=w.id)).order_by("-id"))
    wccs = {x.id: x for x in Wcc.objects.filter(id__in={a.from_wcc_id for a in apps} | {a.to_wcc_id for a in apps})}
    return Response({
        "summary": se_lib.wcc_summary(w),
        "serviceEntries": _serialize(ses),
        "excessUsed": [_app_json(a, wccs) for a in apps if a.from_wcc_id == w.id],
        "excessReceived": [_app_json(a, wccs) for a in apps if a.to_wcc_id == w.id],
        "reconcile": reconcile.view(reconcile.Doc("WCC", w)),
    })




@api_view(["GET"])
def billing(request):
    """
    How much of an SE is left to invoice in one currency (amounts before VAT):
    {found, seNumber, amount, invoiced, left, invoices}. SE values are compared
    with invoice values before VAT, like the WCC they come from.
    """
    number = se_lib.norm(request.query_params.get("seNumber") or "")
    currency = (request.query_params.get("currency") or "").upper()
    if not number or currency not in ("USD", "NGN"):
        return Response({"found": False})
    se = ServiceEntry.objects.filter(se_number=number).first()
    if not se:
        return Response({"found": False, "seNumber": number})
    amount = getattr(se, f"amount_{currency.lower()}")
    invoices = [i for i in se_lib.invoices_by_se([number]).get(number, []) if i["currency"] == currency]
    invoiced = sum(Decimal(str(i["beforeVat"])) for i in invoices)
    return Response({
        "found": True,
        "seNumber": number,
        "currency": currency,
        "amount": float(amount) if amount is not None else None,
        "invoiced": float(invoiced),
        "left": float(amount - invoiced) if amount is not None else None,
        "invoices": invoices,
    })


@api_view(["DELETE"])
def excess_item(request, application_id):
    """Undoes an excess move made the old way (before the Reconcile page). New moves cannot be made here."""
    WccExcessApplication.objects.filter(id=application_id).delete()
    return Response(status=204)
