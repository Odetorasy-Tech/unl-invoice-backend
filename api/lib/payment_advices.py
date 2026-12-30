"""
Payment advices. Every payment has one, with our own ID (PA-2026-0001):
- LOGGED: logged by hand, possibly before the client's own advice number is known. Logging does
  not move money; when the bank receipt is knocked off with that advice, the two are linked.
- RECEIPT: made when a bank receipt is knocked off and no logged advice matches (with or without
  the client's advice number).
- DOCUMENT: made when a payment is recorded straight on an invoice or debit note.
Items list the documents it pays (gross, WHT, NCD, net). Advices made from a payment can't be
cancelled or have their items changed: undo the payment instead. Their client number, date and
note can still be edited.
"""
from decimal import Decimal

from django.db import transaction
from django.db import connection
from django.utils import timezone

from api.lib.errors import ApiError
from api.models import Client, DebitNote, Invoice, LocationInvoice, PaymentAdvice, PaymentAdviceItem

DOC_MODELS = {"INVOICE": Invoice, "LOCATION_INVOICE": LocationInvoice, "DEBIT_NOTE": DebitNote}
ZERO = Decimal(0)


def _d(v) -> Decimal:
    return Decimal(str(v or 0)).quantize(Decimal("0.01"))


def next_internal_id(year=None) -> str:
    """PA-<year>-<4 digits>, the next free one (called inside a transaction)."""
    year = year or timezone.localdate().year
    prefix = f"PA-{year}-"
    # row locks do nothing when no advice exists yet this year: lock the year's sequence itself
    if connection.vendor == "postgresql":
        with connection.cursor() as cur:
            cur.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", [f"payment-advice:{year}"])
    last = (PaymentAdvice.objects.select_for_update().filter(internal_id__startswith=prefix)
            .order_by("-internal_id").values_list("internal_id", flat=True).first())
    n = int(last.rsplit("-", 1)[1]) + 1 if last else 1
    return f"{prefix}{n:04d}"


def _doc(doc_type, doc_id):
    model = DOC_MODELS.get(doc_type)
    if not model:
        raise ApiError("Unknown document type.", 400)
    obj = model.objects.filter(id=doc_id).first()
    if not obj:
        raise ApiError(f"{doc_type.replace('_', ' ').title()} {doc_id} not found.", 404)
    return obj


def doc_number(doc_type, obj):
    return getattr(obj, "invoice_number", None) or getattr(obj, "debit_note_number", None) or str(obj.id)


def save(advice: PaymentAdvice | None, body: dict, user=None) -> PaymentAdvice:
    """Creates (advice None) or updates an advice with its items."""
    client_id = body["clientId"]
    if not Client.objects.filter(id=client_id).exists():
        raise ApiError("Client not found.", 400)
    items = body.get("items") or []
    if not items:
        raise ApiError("Add at least one invoice or debit note this advice pays.", 400)
    number = (body.get("clientAdviceNumber") or "").strip()
    with transaction.atomic():
        if number:
            dup = PaymentAdvice.objects.filter(client_id=client_id, client_advice_number__iexact=number,
                                               cancelled_at__isnull=True)
            if advice:
                dup = dup.exclude(id=advice.id)
            if dup.exists():
                raise ApiError(f"Payment advice {number} is already logged as {dup.first().internal_id}.", 400)
        rows = []
        for it in items:
            obj = _doc(it["documentType"], it["documentId"])
            if obj.client_id != client_id:
                raise ApiError(f"{doc_number(it['documentType'], obj)} belongs to another client.", 400)
            gross, vat, wht, ncd = _d(it.get("gross")), _d(it.get("vat")), _d(it.get("wht")), _d(it.get("ncd"))
            net = _d(it["net"]) if it.get("net") not in (None, "") else gross - vat - wht - ncd
            rows.append((it["documentType"], obj.id, gross, vat, wht, ncd, net))
        if advice is None:
            advice = PaymentAdvice(internal_id=next_internal_id(), created_by_user_id=str(getattr(user, "id", "") or ""))
        advice.client_id = client_id
        advice.client_advice_number = number
        advice.advice_date = body.get("adviceDate")
        advice.currency = body["currency"]
        advice.amount = sum((r[6] for r in rows), ZERO)
        advice.notes = body.get("notes") or ""
        if advice.pk:  # documents taken off this advice lose its number
            kept = {(t, i) for t, i, *_ in rows}
            old_label = PaymentAdvice.objects.filter(id=advice.pk).values_list("client_advice_number", flat=True).first() \
                or advice.internal_id
            for it in PaymentAdviceItem.objects.filter(advice_id=advice.pk):
                model = DOC_MODELS.get(it.document_type)
                if (it.document_type, it.document_id) not in kept and model is not None:
                    model.objects.filter(id=it.document_id, payment_advice_number__in=[old_label, advice.internal_id]) \
                        .update(payment_advice_number=None)
        advice.updated_at = timezone.now()
        advice.save()
        PaymentAdviceItem.objects.filter(advice_id=advice.id).delete()
        PaymentAdviceItem.objects.bulk_create([
            PaymentAdviceItem(advice_id=advice.id, document_type=t, document_id=i, gross=g, vat=v, wht=w, ncd=n, net=net)
            for t, i, g, v, w, n, net in rows
        ])
        _stamp_documents(advice, rows)
    return advice


def save_details(advice: PaymentAdvice, body: dict) -> PaymentAdvice:
    """An advice made from a payment: the client's number, date and note can change, not the items."""
    number = (body.get("clientAdviceNumber") or "").strip()
    if number:
        dup = (PaymentAdvice.objects.filter(client_id=advice.client_id, client_advice_number__iexact=number,
                                            cancelled_at__isnull=True).exclude(id=advice.id).first())
        if dup:
            raise ApiError(f"Payment advice {number} is already logged as {dup.internal_id}.", 400)
    old_label = advice.client_advice_number or advice.internal_id
    advice.client_advice_number = number
    _relabel_documents(advice, old_label, number or advice.internal_id)
    advice.advice_date = body.get("adviceDate") or advice.advice_date
    advice.notes = body.get("notes") or ""
    advice.updated_at = timezone.now()
    advice.save(update_fields=["client_advice_number", "advice_date", "notes", "updated_at"])
    return advice


def _relabel_documents(advice, old, new):
    """Documents stamped with this advice's old number get the new one (new = None clears it)."""
    if old == new:
        return
    for it in PaymentAdviceItem.objects.filter(advice_id=advice.id):
        model = DOC_MODELS.get(it.document_type)
        if model is not None and hasattr(model, "payment_advice_number"):
            model.objects.filter(id=it.document_id, payment_advice_number=old).update(payment_advice_number=new)


def _stamp_documents(advice, rows):
    """Documents without an advice number get this advice's number (the client's, else ours)."""
    label = advice.client_advice_number or advice.internal_id
    for t, i, *_ in rows:
        model = DOC_MODELS.get(t)
        if model is None:
            continue
        if hasattr(model, "payment_advice_number"):
            model.objects.filter(id=i).filter(payment_advice_number__isnull=True).update(payment_advice_number=label)
            model.objects.filter(id=i, payment_advice_number="").update(payment_advice_number=label)


def _create(fields: dict, items, user=None) -> PaymentAdvice:
    """items: [(type, document id, gross, vat, wht, ncd, net)]. Call inside a transaction."""
    day = fields.get("advice_date")
    year = day.year if hasattr(day, "year") else None  # numbered in the year of the payment
    advice = PaymentAdvice.objects.create(internal_id=next_internal_id(year),
                                          created_by_user_id=str(getattr(user, "id", "") or ""), **fields)
    PaymentAdviceItem.objects.bulk_create([
        PaymentAdviceItem(advice_id=advice.id, document_type=t, document_id=i, gross=_d(g), vat=_d(v), wht=_d(w), ncd=_d(n),
                          net=_d(net))
        for t, i, g, v, w, n, net in items])
    _stamp_documents(advice, items)
    return advice


def link_receipt(receipt, pa_number, items, user=None):
    """
    Called when a receipt is knocked off. Links the logged advice with that number, or makes one
    (source RECEIPT) so every payment has an advice. items = [(type, document id, gross, vat, wht, ncd, net)].
    """
    pa_number = (pa_number or "").strip()
    advice = None
    if pa_number:
        advice = (PaymentAdvice.objects.filter(client_id=receipt.client_id, cancelled_at__isnull=True)
                  .filter(client_advice_number__iexact=pa_number).first()
                  or PaymentAdvice.objects.filter(internal_id__iexact=pa_number, client_id=receipt.client_id,
                                                  cancelled_at__isnull=True).first())
        if advice and advice.receipt_id and advice.receipt_id != receipt.id:
            advice = None  # that advice already paid another receipt: this one gets its own
    if advice is None:
        with transaction.atomic():
            advice = _create(dict(
                client_id=receipt.client_id, client_advice_number=pa_number, advice_date=receipt.received_date,
                currency=receipt.currency, amount=sum((_d(x[6]) for x in items), ZERO), receipt_id=receipt.id,
                source="RECEIPT", notes="Made from the knocked-off payment"), items, user)
    elif not advice.receipt_id:
        advice.receipt_id = receipt.id
        advice.updated_at = timezone.now()
        advice.save(update_fields=["receipt_id", "updated_at"])
        _stamp_documents(advice, items)
    return advice


def unlink_receipt(receipt):
    """The receipt's payments were undone: its own advice is cancelled, a logged one waits again."""
    now = timezone.now()
    for a in PaymentAdvice.objects.filter(receipt_id=receipt.id, cancelled_at__isnull=True):
        if a.source == "RECEIPT":
            _relabel_documents(a, a.client_advice_number or a.internal_id, None)
            a.cancelled_at = now
            a.notes = (a.notes + " · " if a.notes else "") + "Cancelled: the payment was undone"
        else:
            a.receipt_id = None
        a.updated_at = now
        a.save(update_fields=["cancelled_at", "receipt_id", "notes", "updated_at"])


def record_document_payment(doc_type, obj, payment, user=None) -> PaymentAdvice:
    """A payment recorded straight on a document gets its own advice (source DOCUMENT)."""
    from api.lib.receipts import _figures

    number, currency, *_ = _figures(doc_type, obj)
    ref = (payment.reference or "").strip()
    day = str(payment.payment_date or "")[:10]
    try:
        from datetime import date

        advice_date = date.fromisoformat(day)
    except ValueError:
        advice_date = timezone.localdate()
    with transaction.atomic():
        return _create(dict(
            client_id=obj.client_id, client_advice_number="", advice_date=advice_date, currency=currency,
            amount=_d(payment.net_amount_received), source="DOCUMENT", payment_type=doc_type, payment_line_id=payment.id,
            notes=f"Payment recorded on {number}" + (f" (reference {ref})" if ref else "")),
            [(doc_type, obj.id, payment.gross_amount, payment.vat_deducted, payment.wht_amount, payment.ncd_amount,
              payment.net_amount_received)],
            user)


SOURCE_LABELS = {"LOGGED": "Client advice", "RECEIPT": "Knocked off", "DOCUMENT": "Recorded on document"}


def _payment_id(receipt_id):
    if not receipt_id:
        return None
    from api.models import Receipt

    r = Receipt.objects.filter(id=receipt_id).only("id", "internal_id").first()
    return (r.internal_id or f"#{r.id}") if r else None


def advice_json(a: PaymentAdvice, with_items=True) -> dict:
    client = Client.objects.filter(id=a.client_id).first()
    out = {
        "id": a.id, "internalId": a.internal_id, "clientId": a.client_id,
        "clientCode": client.code if client else "", "clientName": client.name if client else "",
        "clientAdviceNumber": a.client_advice_number, "adviceDate": a.advice_date.isoformat() if a.advice_date else None,
        "currency": a.currency, "amount": float(a.amount), "receiptId": a.receipt_id, "notes": a.notes,
        "source": a.source or "LOGGED", "sourceLabel": SOURCE_LABELS.get(a.source or "LOGGED", a.source),
        "paymentId": _payment_id(a.receipt_id),
        "cancelledAt": a.cancelled_at.isoformat() if a.cancelled_at else None, "createdAt": a.created_at.isoformat(),
    }
    if with_items:
        items = []
        for it in PaymentAdviceItem.objects.filter(advice_id=a.id).order_by("id"):
            model = DOC_MODELS.get(it.document_type)  # an unknown type must not break the whole list
            obj = model.objects.filter(id=it.document_id).first() if model else None
            items.append({"documentType": it.document_type, "documentId": it.document_id,
                          "number": doc_number(it.document_type, obj) if obj else "", "gross": float(it.gross),
                          "vat": float(it.vat), "wht": float(it.wht), "ncd": float(it.ncd), "net": float(it.net)})
        out["items"] = items
    return out


def for_document(doc_type, doc_id) -> list:
    ids = PaymentAdviceItem.objects.filter(document_type=doc_type, document_id=doc_id).values_list("advice_id", flat=True)
    return list(PaymentAdvice.objects.filter(id__in=list(ids), cancelled_at__isnull=True).order_by("created_at"))
