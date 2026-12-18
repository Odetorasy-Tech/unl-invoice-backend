"""
Service entries (SE): WCC -> SE -> invoice.

- One WCC can give several SEs. One SE belongs to one WCC (or none yet).
- One SE can be billed by one or more invoices (e.g. USD and NGN parts);
  an invoice has at most one SE. Invoices link by their se_number text, so
  nothing on the invoice tables changes.
- A WCC's SEs may add up to more than the WCC. The excess is kept per
  currency and can be applied to another WCC later ("knock out").
"""
from collections import defaultdict
from decimal import Decimal

from django.db.models.functions import Trim, Upper
from django.utils import timezone

from api.models import (
    Invoice,
    LocationInvoice,
    ServiceEntry,
    Wcc,
    WccExcessApplication,
    WccLineItem,
)

ZERO = Decimal("0")
CURRENCIES = ("USD", "NGN")


def norm(number) -> str:
    return (number or "").strip().upper()


def ensure(number, *, client_id=None, wcc_id=None, po_number=None):
    """The SE with this number, created if new. Fills empty links only; never overwrites."""
    n = norm(number)
    if not n:
        return None
    se, created = ServiceEntry.objects.get_or_create(
        se_number=n,
        defaults={"client_id": client_id, "wcc_id": wcc_id, "po_number": (po_number or "").strip()},
    )
    if not created:
        changed = []
        if client_id and not se.client_id:
            se.client_id = client_id
            changed.append("client_id")
        if wcc_id and not se.wcc_id:
            se.wcc_id = wcc_id
            changed.append("wcc_id")
        if po_number and not se.po_number:
            se.po_number = po_number.strip()
            changed.append("po_number")
        if changed:
            se.updated_at = timezone.now()
            se.save(update_fields=[*changed, "updated_at"])
    return se


# ---------------------------------------------------------------- invoices of SEs


def _due(inv):
    """(currency, amount due) as on the invoice: a split part shows its own share."""
    if getattr(inv, "is_split", False) and inv.split_amount is not None:
        cur = inv.split_currency or inv.currency
        return cur, Decimal(str(inv.split_amount)) + Decimal(str(inv.vat or 0))
    return inv.currency, Decimal(str(inv.total or 0))


def invoices_by_se(numbers) -> dict:
    """{SE number: [invoice dicts]} for normal and location invoices (pro formas are left out)."""
    numbers = {norm(n) for n in numbers if norm(n)}
    out = defaultdict(list)
    if not numbers:
        return out
    for model, kind in ((Invoice, "INVOICE"), (LocationInvoice, "LOCATION_INVOICE")):
        qs = model.objects.annotate(_se=Upper(Trim("se_number"))).filter(_se__in=numbers)
        for inv in qs:
            cur, amount = _due(inv)
            out[inv._se].append(
                {
                    "documentType": kind,
                    "id": inv.id,
                    "invoiceNumber": inv.invoice_number,
                    "currency": cur,
                    "amount": float(amount),
                    "beforeVat": float(amount - Decimal(str(inv.vat or 0))),
                    "invoiceDate": inv.invoice_date,
                    "paid": bool(inv.paid),
                }
            )
    return out


# ---------------------------------------------------------------- WCC balance


def _dec(v):
    return Decimal(str(v)) if v is not None else ZERO


def effective_amounts(se, invs) -> dict:
    """
    {currency: Decimal or None}: the SE's own amount, or, when it has none, what
    its invoices billed before VAT (an SE is billed by its invoices).
    """
    out = {}
    for c in CURRENCIES:
        own = getattr(se, f"amount_{c.lower()}")
        if own is not None:
            out[c] = _dec(own)
            continue
        billed = [Decimal(str(i["beforeVat"])) for i in invs if i["currency"] == c]
        out[c] = sum(billed, ZERO) if billed else None
    return out


def wcc_summary(w: Wcc, ses=None) -> dict:
    """
    Per currency, from the reconciliation (SE covers):
      wcc        what the WCC needs (its currency split)
      se         total of its own SEs
      covered    covered so far (its own SEs, other SEs' excess, older excess records)
      coveredIn  of that, covered by other SEs' excess
      remaining  still to cover
      excess     its own SEs' money left over, once this WCC is fully covered
      appliedOut its own SEs' excess already used on other WCCs
      available  excess still free to use
    """
    from api.lib import reconcile

    ses = ses if ses is not None else list(ServiceEntry.objects.filter(wcc_id=w.id))
    bal = reconcile.wcc_balance(w)
    done = reconcile.fully_covered(bal)
    result = {}
    se_bals = [reconcile.se_balance(s) for s in ses]
    out_rows = list(reconcile.active(se_id__in=[s.id for s in ses], kind="EXCESS"))
    legacy_out = list(WccExcessApplication.objects.filter(from_wcc_id=w.id))
    for c in CURRENCIES:
        se_sum = sum((b[c]["amount"] for b in se_bals), ZERO)
        left = sum((b[c]["left"] for b in se_bals), ZERO)
        applied_out = sum((r.se_amount for r in out_rows if r.se_currency == c), ZERO) + sum(
            (a.amount for a in legacy_out if a.currency == c), ZERO)
        excess = (left + applied_out) if done else ZERO
        result[c] = {
            "wcc": float(bal[c]["needed"]),
            "se": float(se_sum),
            "covered": float(bal[c]["covered"]),
            "coveredIn": float(bal[c]["excess"] + bal[c]["legacy"]),
            "remaining": float(bal[c]["outstanding"]),
            "excess": float(excess),
            "appliedOut": float(applied_out),
            "available": float(left if done else ZERO),
        }
    return result


# ---------------------------------------------------------------- link existing data


def sync() -> dict:
    """
    Builds SEs from the SE numbers already typed in the app and links them:
    1. WCC lines and WCC headers -> SE with that WCC (and the lines' amounts as the SE amount, if empty)
    2. invoices and location invoices -> SE with the invoice's client
    Safe to run again: existing SEs are only filled in, never overwritten.
    """
    before = ServiceEntry.objects.count()
    linked_wcc = 0

    wccs = {w.id: w for w in Wcc.objects.all()}
    line_amounts = defaultdict(lambda: {"USD": ZERO, "NGN": ZERO, "wcc": None, "po": ""})
    for li in WccLineItem.objects.exclude(service_entry_number__isnull=True).exclude(service_entry_number=""):
        n = norm(li.service_entry_number)
        a = line_amounts[n]
        a["wcc"] = a["wcc"] or li.wcc_id
        a["po"] = a["po"] or (li.po_number or "")
        a["USD"] += _dec(li.amount_usd)
        a["NGN"] += _dec(li.amount_ngn)
    for w in wccs.values():
        n = norm(w.service_entry_number)
        if n and n not in line_amounts:
            line_amounts[n] = {"USD": ZERO, "NGN": ZERO, "wcc": w.id, "po": w.po_number or ""}

    for n, a in line_amounts.items():
        w = wccs.get(a["wcc"])
        had_wcc = ServiceEntry.objects.filter(se_number=n, wcc_id__isnull=False).exists()
        se = ensure(n, client_id=w.client_id if w else None, wcc_id=a["wcc"], po_number=a["po"])
        if se and not had_wcc and se.wcc_id:
            linked_wcc += 1
        changed = []
        if se and se.amount_usd is None and a["USD"] > 0:
            se.amount_usd = a["USD"]
            changed.append("amount_usd")
        if se and se.amount_ngn is None and a["NGN"] > 0:
            se.amount_ngn = a["NGN"]
            changed.append("amount_ngn")
        if changed:
            se.save(update_fields=changed)

    for model in (Invoice, LocationInvoice):
        for inv in model.objects.exclude(se_number__isnull=True).exclude(se_number=""):
            ensure(inv.se_number, client_id=inv.client_id, po_number=inv.po_number)

    return {
        "created": ServiceEntry.objects.count() - before,
        "linkedToWcc": linked_wcc,
        "total": ServiceEntry.objects.count(),
    }


def rename(se: ServiceEntry, new_number: str):
    """Changes an SE number everywhere it is typed (invoices, location invoices, WCC lines/headers)."""
    old, new = se.se_number, norm(new_number)
    if not new or new == old:
        return
    for model, field in (
        (Invoice, "se_number"),
        (LocationInvoice, "se_number"),
        (WccLineItem, "service_entry_number"),
        (Wcc, "service_entry_number"),
    ):
        manager = model.all_objects if model is Invoice else model.objects
        ids = list(manager.annotate(_se=Upper(Trim(field))).filter(_se=old).values_list("id", flat=True))
        if ids:
            manager.filter(id__in=ids).update(**{field: new})
    se.se_number = new


# ---------------------------------------------------------------- WCC status (for lists)

STATUS_LABELS = {
    "NO_SE": "No SE yet",
    "PARTLY_SE": "Partly SE'd",
    "FULLY_SE": "Fully SE'd",
    "INVOICED": "Invoiced",
    "PAID": "Paid",
}


def wcc_statuses(wccs) -> dict:
    """{wcc id: status code} for many WCCs in a few queries."""
    wccs = list(wccs)
    ids = [w.id for w in wccs]
    ses_by = defaultdict(list)
    for se in ServiceEntry.objects.filter(wcc_id__in=ids):
        ses_by[se.wcc_id].append(se)
    covered = defaultdict(lambda: {"USD": ZERO, "NGN": ZERO})
    for a in WccExcessApplication.objects.filter(to_wcc_id__in=ids):
        covered[a.to_wcc_id][a.currency] += a.amount
    invoices = invoices_by_se([se.se_number for ses in ses_by.values() for se in ses])
    out = {}
    for w in wccs:
        ses = ses_by.get(w.id, [])
        if not ses:
            out[w.id] = "NO_SE"
            continue
        remaining = False
        for c, total in (("USD", _dec(w.total_usd)), ("NGN", _dec(w.total_ngn))):
            se_sum = sum((_dec(getattr(se, f"amount_{c.lower()}")) for se in ses), ZERO)
            if total > 0 and total - se_sum - covered[w.id][c] > Decimal("0.005"):
                remaining = True
        if remaining:
            out[w.id] = "PARTLY_SE"
            continue
        invs = [i for se in ses for i in invoices.get(se.se_number, [])]
        if not invs or any(not invoices.get(se.se_number) for se in ses):
            out[w.id] = "FULLY_SE"
        elif all(i["paid"] for i in invs):
            out[w.id] = "PAID"
        else:
            out[w.id] = "INVOICED"
    return out
