"""
Receiving payments.

A client pays one bank credit for several invoices. Two routes:
  1. Deductions known (payment advice in hand): pick the invoices, the app
     works out VAT / WHT / NCD per invoice, compares the net payable with the
     money received and knocks them off.
  2. Deductions not known yet: log the money as a receipt AWAITING_ADVICE,
     optionally email the client's vendor-services address for the payment
     advice, and knock it off later (route 1) when the advice comes.

Deductions per invoice (client defaults, each payment can change them):
  VAT  the invoice's own VAT, when the client keeps it
  WHT  wht% (default 5%) of the mark-up, the reimbursable part, or both
       (= the amount before VAT); an invoice with no mark-up is all reimbursable
  NCD  1% of the base, when it applies to the client
       base = the mark-up when the invoice has one, else the amount before VAT
       (or always the amount before VAT, by client setting)
  Debit notes never have deductions.

Knock-off modes when the money received differs from the net payable:
  SETTLE  every picked invoice is fully paid; the difference is spread over
          them in proportion and kept as bank charges (negative = paid more)
  ACTUAL  the net actually paid is given per invoice; an invoice is paid only
          when net + deductions cover what it owes, else it stays part-paid
"""
from decimal import ROUND_HALF_UP, Decimal

from django.db import transaction
from django.db.models import Sum
from django.utils import timezone

from api.lib.errors import ApiError
from api.lib.tracking import _description, invoice_amount_due
from api.models import (
    Client,
    ClientPaymentSettings,
    DebitNote,
    DebitNotePayment,
    Invoice,
    InvoicePayment,
    LocationInvoice,
    LocationInvoicePayment,
    Receipt,
)

ZERO = Decimal(0)
CENT = Decimal("0.01")
HUNDRED = Decimal(100)
TYPES = {
    "INVOICE": (Invoice, InvoicePayment, "invoice_id"),
    "LOCATION_INVOICE": (LocationInvoice, LocationInvoicePayment, "location_invoice_id"),
    "DEBIT_NOTE": (DebitNote, DebitNotePayment, "debit_note_id"),
}


def r2(v) -> Decimal:
    return Decimal(str(v or 0)).quantize(CENT, rounding=ROUND_HALF_UP)


def settings_for(client_id) -> ClientPaymentSettings:
    s = ClientPaymentSettings.objects.filter(client_id=client_id).first()
    return s or ClientPaymentSettings(client_id=client_id)


def settings_json(s: ClientPaymentSettings) -> dict:
    return {
        "clientId": s.client_id,
        "deductsVat": s.deducts_vat,
        "whtPercent": float(s.wht_percent),
        "ncdApplies": s.ncd_applies,
        "ncdPercent": float(s.ncd_percent),
        "deductionBase": s.deduction_base,
        "whtOn": s.wht_on,
    }


# ---------------------------------------------------------------- one document


def _doc(doc_type, doc_id):
    if doc_type not in TYPES:
        raise ApiError(f"Unknown document type {doc_type}", 400)
    model = TYPES[doc_type][0]
    obj = model.objects.filter(id=doc_id).first()
    if not obj:
        raise ApiError(f"{doc_type.replace('_', ' ').lower()} {doc_id} was not found. Refresh the page.", 404)
    return obj


def _figures(doc_type, obj):
    """(number, currency, amount due, vat, amount before VAT, mark-up part) of the document."""
    if doc_type == "INVOICE":
        due = r2(invoice_amount_due(obj))
        cur = obj.split_currency if obj.is_split and obj.split_currency else obj.currency
        vat = r2(obj.vat)
        before = due - vat
        markup = ZERO
        if obj.service_charge and obj.sub_total_b:
            markup = r2(Decimal(obj.service_charge) * before / Decimal(obj.sub_total_b))  # a split part's share
        return obj.invoice_number, cur, due, vat, before, markup
    if doc_type == "LOCATION_INVOICE":
        due, vat = r2(obj.total), r2(obj.vat)
        return obj.invoice_number, obj.currency, due, vat, due - vat, ZERO
    due = r2(obj.amount)
    return obj.debit_note_number, obj.currency, due, ZERO, due, ZERO


def _paid_so_far(doc_type, doc_id):
    _, pmodel, fk = TYPES[doc_type]
    return r2(pmodel.objects.filter(**{fk: doc_id}).aggregate(s=Sum("gross_amount"))["s"])


def open_item(doc_type, obj, s: ClientPaymentSettings) -> dict:
    """A document with what is still owed and the suggested deductions on it."""
    number, cur, due, vat, before, markup = _figures(doc_type, obj)
    paid = _paid_so_far(doc_type, obj.id)
    outstanding = max(due - paid, ZERO)
    share = outstanding / due if due else ZERO  # part-paid: deductions on the part still owed
    base_full = markup if (s.deduction_base == "MARKUP_ELSE_NET" and markup > 0) else before
    is_note = doc_type == "DEBIT_NOTE"
    return {
        "type": doc_type,
        "id": obj.id,
        "number": number,
        "currency": cur,
        "date": getattr(obj, "invoice_date", None) or getattr(obj, "date", None),
        "description": _description(doc_type, obj),
        "amountDue": float(due),
        "paidSoFar": float(paid),
        "outstanding": float(outstanding),
        "vat": float(r2(vat * share)),
        "base": float(r2(base_full * share)),  # NCD base
        "baseIsMarkup": bool(s.deduction_base == "MARKUP_ELSE_NET" and markup > 0),
        "markupPart": float(r2(markup * share)),
        "reimPart": float(r2((before - markup) * share)),
        "noDeductions": is_note,
        # suggested switches (debit notes are reimbursements: never any deductions)
        "deductVat": bool(s.deducts_vat and vat > 0 and not is_note),
        "whtPercent": 0.0 if is_note else float(s.wht_percent),
        "whtOn": (s.wht_on if markup > 0 else "BOTH") if not is_note else "BOTH",
        "ncdPercent": float(s.ncd_percent) if (s.ncd_applies and not is_note) else 0.0,
        "sentDate": getattr(obj, "sent_date", None),
    }


def wht_base(item: dict, wht_on) -> Decimal:
    markup, reim = Decimal(str(item.get("markupPart", 0))), Decimal(str(item.get("reimPart", 0)))
    if wht_on == "MARKUP":
        return markup
    if wht_on == "REIM":
        return reim
    return markup + reim  # BOTH


def deductions(item: dict, deduct_vat: bool, wht_percent, ncd_percent, wht_on="BOTH"):
    if item.get("noDeductions"):
        return ZERO, ZERO, ZERO, r2(item["outstanding"])
    vat = r2(item["vat"]) if deduct_vat else ZERO
    base = Decimal(str(item["base"]))
    wht = r2(wht_base(item, wht_on) * Decimal(str(wht_percent or 0)) / HUNDRED)
    ncd = r2(base * Decimal(str(ncd_percent or 0)) / HUNDRED)
    net = r2(item["outstanding"]) - vat - wht - ncd
    return vat, wht, ncd, net


def open_items(client_id, currency=None):
    s = settings_for(client_id)
    out = []
    for doc_type, (model, _, _) in TYPES.items():
        qs = model.objects.filter(client_id=client_id, paid=False)
        for obj in qs:
            item = open_item(doc_type, obj, s)
            if item["outstanding"] <= 0 or (currency and item["currency"] != currency):
                continue
            out.append(item)
    out.sort(key=lambda i: (str(i["sentDate"] or i["date"] or ""), i["number"]))
    return out


# ---------------------------------------------------------------- knock off


def _payment(doc_type, obj, *, date, gross, vat, wht, ncd, bank_charges, net, reference, receipt_id, pa_number):
    _, pmodel, fk = TYPES[doc_type]
    pmodel.objects.create(**{fk: obj.id}, payment_date=str(date), gross_amount=gross, vat_deducted=vat or None,
                          wht_amount=wht or None, ncd_amount=ncd or None, bank_charges=bank_charges or None,
                          net_amount_received=net, reference=reference or None, receipt_id=receipt_id)
    _, _, due, *_ = _figures(doc_type, obj)
    obj.paid = _paid_so_far(doc_type, obj.id) >= due - CENT
    fields = ["paid", "updated_at"]
    if hasattr(obj, "paid_date"):
        obj.paid_date = str(date) if obj.paid else None
        fields.append("paid_date")
    if pa_number and hasattr(obj, "payment_advice_number") and not obj.payment_advice_number:
        obj.payment_advice_number = pa_number
        fields.append("payment_advice_number")
    obj.updated_at = timezone.now()
    obj.save(update_fields=fields)


def knock_off(receipt: Receipt, rows, mode, pa_number=""):
    """
    rows: [{type, id, deductVat, whtPercent, whtOn, ncdPercent, net?}] ; net only in ACTUAL mode.
    Creates one payment per document, all tied to the receipt.
    """
    if mode not in ("SETTLE", "ACTUAL"):
        raise ApiError("Choose how to treat the difference.", 400)
    if not rows:
        raise ApiError("Pick at least one invoice.", 400)
    s = settings_for(receipt.client_id)
    plan = []
    for r in rows:
        obj = _doc(r["type"], r["id"])
        if obj.client_id != receipt.client_id:
            raise ApiError(f"{_figures(r['type'], obj)[0]} belongs to another client.", 400)
        item = open_item(r["type"], obj, s)
        if item["currency"] != receipt.currency:
            raise ApiError(f"{item['number']} is in {item['currency']}, the money came in {receipt.currency}.", 400)
        if item["outstanding"] <= 0:
            raise ApiError(f"{item['number']} is already fully paid.", 400)
        vat, wht, ncd, net = deductions(item, r.get("deductVat"), r.get("whtPercent"), r.get("ncdPercent"),
                                        r.get("whtOn") or item["whtOn"])
        plan.append({"obj": obj, "type": r["type"], "item": item, "vat": vat, "wht": wht, "ncd": ncd,
                     "expected": net, "given": r2(r["net"]) if r.get("net") not in (None, "") else None})

    received = r2(receipt.amount)
    if mode == "ACTUAL":
        if any(p["given"] is None for p in plan):
            raise ApiError("Enter the amount actually paid on every invoice.", 400)
        total = sum(p["given"] for p in plan)
        if total != received:
            raise ApiError(f"The amounts paid per invoice add up to {total:,.2f}, but {received:,.2f} was received.", 400)
        for p in plan:
            p["net"], p["charges"] = p["given"], ZERO
            p["gross"] = min(p["given"] + p["vat"] + p["wht"] + p["ncd"], r2(p["item"]["outstanding"]))
    else:
        expected = sum(p["expected"] for p in plan)
        diff = expected - received  # > 0: received less than payable
        spread = ZERO
        for i, p in enumerate(plan):
            if i == len(plan) - 1:
                part = diff - spread
            else:
                part = r2(diff * p["expected"] / expected) if expected else ZERO
                spread += part
            p["net"], p["charges"] = p["expected"] - part, part
            p["gross"] = r2(p["item"]["outstanding"])

    reference = pa_number or receipt.bank_reference
    with transaction.atomic():
        for p in plan:
            _payment(p["type"], p["obj"], date=receipt.received_date, gross=p["gross"], vat=p["vat"], wht=p["wht"],
                     ncd=p["ncd"], bank_charges=p["charges"], net=p["net"], reference=reference,
                     receipt_id=receipt.id, pa_number=pa_number)
        receipt.status = "ALLOCATED"
        receipt.payment_advice_number = pa_number or receipt.payment_advice_number
        receipt.items = [{"type": p["type"], "id": p["obj"].id} for p in plan]
        receipt.updated_at = timezone.now()
        receipt.save()
        from api.lib import payment_advices

        payment_advices.link_receipt(receipt, receipt.payment_advice_number,
                                     [(p["type"], p["obj"].id, p["gross"], p["vat"], p["wht"], p["ncd"], p["net"]) for p in plan])
    return {"paid": sum(1 for p in plan if p["obj"].paid), "partPaid": sum(1 for p in plan if not p["obj"].paid)}


def undo(receipt: Receipt):
    """Removes the payments made from this receipt; the receipt goes back to awaiting advice."""
    with transaction.atomic():
        for doc_type, (model, pmodel, fk) in TYPES.items():
            ids = list(pmodel.objects.filter(receipt_id=receipt.id).values_list(fk, flat=True))
            pmodel.objects.filter(receipt_id=receipt.id).delete()
            for obj in model.objects.filter(id__in=set(ids)):
                _, _, due, *_ = _figures(doc_type, obj)
                obj.paid = _paid_so_far(doc_type, obj.id) >= due - CENT
                fields = ["paid", "updated_at"]
                if hasattr(obj, "paid_date") and not obj.paid:
                    obj.paid_date = None
                    fields.append("paid_date")
                obj.updated_at = timezone.now()
                obj.save(update_fields=fields)
        receipt.status = "AWAITING_ADVICE"
        receipt.updated_at = timezone.now()
        receipt.save()
        from api.lib import payment_advices

        payment_advices.unlink_receipt(receipt)


def receipt_json(r: Receipt) -> dict:
    client = Client.objects.filter(id=r.client_id).first()
    return {
        "id": r.id,
        "internalId": r.internal_id or f"#{r.id}",  # payment ID, e.g. PMT-2026-0001
        "clientId": r.client_id,
        "clientCode": client.code if client else "",
        "clientName": client.name if client else "",
        "currency": r.currency,
        "amount": float(r.amount),
        "receivedDate": r.received_date.isoformat(),
        "bankReference": r.bank_reference,
        "paymentAdviceNumber": r.payment_advice_number,
        "status": r.status,
        "items": r.items,
        "notes": r.notes,
        "adviceRequestedAt": r.advice_requested_at.isoformat() if r.advice_requested_at else None,
        "createdAt": r.created_at.isoformat(),
    }


# ---------------------------------------------------------------- ask for the payment advice


def advice_email(receipt: Receipt, user=None) -> dict:
    from api.lib import templating
    from api.lib.document_email import require_template
    from api.reports.ageing import recipients
    from api.reports.common import sender_values

    client = Client.objects.get(id=receipt.client_id)
    lines = []
    for it in receipt.items or []:
        try:
            obj = _doc(it["type"], it["id"])
        except ApiError:
            continue
        number, cur, due, *_ = _figures(it["type"], obj)
        lines.append(f"- {number}: {cur} {due:,.2f}")
    values = {
        "clientName": client.name,
        "clientCode": client.code,
        "amount": f"{receipt.currency} {Decimal(receipt.amount):,.2f}",
        "receivedDate": receipt.received_date.strftime("%d %b %Y"),
        "bankReference": receipt.bank_reference or "-",
        "invoiceList": "\n".join(lines) or "(not yet matched)",
        **sender_values(user),
    }
    tpl = require_template("PAYMENT_ADVICE", client)  # the client's own; never the default
    to, cc = recipients(client.id)  # the vendor-services (statement) address, else the invoice address
    return {
        "to": to,
        "cc": cc,
        "subject": templating.render(tpl.subject, values),
        "body": templating.render(tpl.body, values),
    }


def request_advice(receipt: Receipt, user=None, to=None, cc=None, subject=None, body=None):
    from api.reports.common import send_email

    e = advice_email(receipt, user)
    to = to or e["to"]
    if not to:
        raise ApiError("This client has no vendor-services or invoice email address. Add one in Settings > Clients.", 400)
    ok, err = send_email(document_type="PAYMENT_ADVICE", to=to, cc=cc if cc is not None else e["cc"],
                         subject=subject or e["subject"], body=body or e["body"], attachments=[],
                         client_id=receipt.client_id, document_ids=[i["id"] for i in receipt.items or []])
    if not ok:
        raise ApiError(f"The email was not sent: {err}", 502)
    receipt.advice_requested_at = timezone.now()
    receipt.save(update_fields=["advice_requested_at"])
    return to
