"""
Payment advices logged in the app.

Each advice gets our own ID (PA-2026-0001) when it is logged, so it can be recorded before the
client's own advice number is known; that number is added later. Items list the documents it
pays (gross, WHT, NCD, net). Logging an advice does not move money: payments are made from the
bank receipt (Receive Payment). When a receipt is knocked off with an advice number, the advice
is linked to that receipt (and created if it was not logged yet).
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
            gross, wht, ncd = _d(it.get("gross")), _d(it.get("wht")), _d(it.get("ncd"))
            net = _d(it["net"]) if it.get("net") not in (None, "") else gross - wht - ncd
            rows.append((it["documentType"], obj.id, gross, wht, ncd, net))
        if advice is None:
            advice = PaymentAdvice(internal_id=next_internal_id(), created_by_user_id=str(getattr(user, "id", "") or ""))
        advice.client_id = client_id
        advice.client_advice_number = number
        advice.advice_date = body.get("adviceDate")
        advice.currency = body["currency"]
        advice.amount = sum((r[5] for r in rows), ZERO)
        advice.notes = body.get("notes") or ""
        advice.updated_at = timezone.now()
        advice.save()
        PaymentAdviceItem.objects.filter(advice_id=advice.id).delete()
        PaymentAdviceItem.objects.bulk_create([
            PaymentAdviceItem(advice_id=advice.id, document_type=t, document_id=i, gross=g, wht=w, ncd=n, net=net)
            for t, i, g, w, n, net in rows
        ])
        _stamp_documents(advice, rows)
    return advice


def _stamp_documents(advice, rows):
    """Documents without an advice number get this advice's number (the client's, else ours)."""
    label = advice.client_advice_number or advice.internal_id
    for t, i, *_ in rows:
        model = DOC_MODELS[t]
        if hasattr(model, "payment_advice_number"):
            model.objects.filter(id=i).filter(payment_advice_number__isnull=True).update(payment_advice_number=label)
            model.objects.filter(id=i, payment_advice_number="").update(payment_advice_number=label)


def link_receipt(receipt, pa_number, items, user=None):
    """Called when a receipt is knocked off: links (or logs) the advice. items = [(type, obj, net)]."""
    pa_number = (pa_number or "").strip()
    if not pa_number:
        return None
    advice = (PaymentAdvice.objects.filter(client_id=receipt.client_id, cancelled_at__isnull=True)
              .filter(client_advice_number__iexact=pa_number).first()
              or PaymentAdvice.objects.filter(internal_id__iexact=pa_number).first())
    if advice is None:
        with transaction.atomic():
            advice = PaymentAdvice.objects.create(
                internal_id=next_internal_id(), client_id=receipt.client_id, client_advice_number=pa_number,
                advice_date=receipt.received_date, currency=receipt.currency,
                amount=sum((_d(n) for _, _, n in items), ZERO), receipt_id=receipt.id,
                notes="Logged from Receive Payment", created_by_user_id=str(getattr(user, "id", "") or ""))
            PaymentAdviceItem.objects.bulk_create([
                PaymentAdviceItem(advice_id=advice.id, document_type=t, document_id=o.id, gross=_d(n), net=_d(n))
                for t, o, n in items])
    elif not advice.receipt_id:
        advice.receipt_id = receipt.id
        advice.updated_at = timezone.now()
        advice.save(update_fields=["receipt_id", "updated_at"])
    return advice


def advice_json(a: PaymentAdvice, with_items=True) -> dict:
    client = Client.objects.filter(id=a.client_id).first()
    out = {
        "id": a.id, "internalId": a.internal_id, "clientId": a.client_id,
        "clientCode": client.code if client else "", "clientName": client.name if client else "",
        "clientAdviceNumber": a.client_advice_number, "adviceDate": a.advice_date.isoformat() if a.advice_date else None,
        "currency": a.currency, "amount": float(a.amount), "receiptId": a.receipt_id, "notes": a.notes,
        "cancelledAt": a.cancelled_at.isoformat() if a.cancelled_at else None, "createdAt": a.created_at.isoformat(),
    }
    if with_items:
        items = []
        for it in PaymentAdviceItem.objects.filter(advice_id=a.id).order_by("id"):
            model = DOC_MODELS.get(it.document_type)  # an unknown type must not break the whole list
            obj = model.objects.filter(id=it.document_id).first() if model else None
            items.append({"documentType": it.document_type, "documentId": it.document_id,
                          "number": doc_number(it.document_type, obj) if obj else "", "gross": float(it.gross),
                          "wht": float(it.wht), "ncd": float(it.ncd), "net": float(it.net)})
        out["items"] = items
    return out


def for_document(doc_type, doc_id) -> list:
    ids = PaymentAdviceItem.objects.filter(document_type=doc_type, document_id=doc_id).values_list("advice_id", flat=True)
    return list(PaymentAdvice.objects.filter(id__in=list(ids), cancelled_at__isnull=True).order_by("created_at"))
