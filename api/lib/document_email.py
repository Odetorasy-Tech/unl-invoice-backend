"""
Emailing invoices, location-invoice batches and WCCs.

Each document is attached as one "package" PDF: the server-rendered
document followed by its supporting documents (same as the browser's
package download).

Recipients
- "client":   To = the client's saved To list; CC = general CC + client CC.
- "internal": nothing pre-filled; the sender picks app users and/or types
              addresses. The general CC is offered but can be removed.
The UI shows these suggestions (preview) and sends back the final lists.
"""
import logging
from dataclasses import dataclass, field
from datetime import datetime
from typing import Callable
from zoneinfo import ZoneInfo

from django.core.exceptions import ValidationError as DjangoValidationError
from django.core.validators import validate_email
from django.utils import timezone

from api.models import (
    AppUser,
    Client,
    ClientEmailSettings,
    CompanySettings,
    EmailLog,
    EmailSettings,
    EmailTemplate,
    Invoice,
    InvoiceDocument,
    Location,
    LocationInvoice,
    LocationInvoiceDocument,
    Wcc,
    WccDocument,
)
from api.pdf.invoices import (
    fmt,
    invoice_file_name,
    invoice_pdf,
    location_invoice_file_name,
    location_invoice_pdf,
    ordinal_date,
)
from api.pdf.letterhead import COMPANY_NAME
from api.pdf.wcc import wcc_file_name, wcc_pdf

from . import mailer, package, storage, templating
from .errors import ApiError
from .rows import row

log = logging.getLogger(__name__)
MAX_TOTAL_BYTES = 24 * 1024 * 1024  # most mailboxes (Turbify included) cap at ~25 MB
LAGOS = ZoneInfo("Africa/Lagos")


# ---------------------------------------------------------------- small helpers


def clean_emails(values):
    out, seen = [], set()
    for v in values or []:
        e = str(v or "").strip()
        if not e or e.lower() in seen:
            continue
        try:
            validate_email(e)
        except DjangoValidationError:
            raise ApiError(f"Not a valid email address: {e}", 400)
        seen.add(e.lower())
        out.append(e)
    return out


def signature_bytes(url):
    """Signature images live in S3 under public-assets/. Never fetch arbitrary URLs."""
    if not url:
        return None
    for marker in ("/api/storage/public-objects/", "/storage/v1/object/public/public-assets/"):
        if marker in url:
            try:
                return storage.read_bytes(storage.public_key(url.split(marker, 1)[1].split("?")[0]))
            except Exception:  # noqa: BLE001
                log.warning("Signature not found in storage: %s", url)
                return None
    return None


def user_dicts():
    return [
        {"firstName": u.first_name, "lastName": u.last_name, "email": u.email, "position": u.position}
        for u in AppUser.objects.only("first_name", "last_name", "email", "position")
    ]


def company_name():
    c = CompanySettings.objects.filter(id=1).first()
    return (c.name or "").strip() if c and (c.name or "").strip() else COMPANY_NAME


def client_dict(client: Client):
    return row(client)


def supporting(model, **filters):
    from api.lib.doc_processing import ensure_small

    docs = ensure_small(model, list(model.objects.filter(**filters).order_by("sort_order")))
    return [(d.filename, d.content_type, d.object_path) for d in docs]


TEMPLATE_LABELS = {
    "INVOICE": "Invoice", "PROFORMA": "Pro forma invoice", "LOCATION_INVOICE": "Location invoice",
    "WCC": "WCC", "REMINDER": "Overdue reminder", "STATEMENT": "Statement of account",
    "PAYMENT_ADVICE": "Request for payment advice",
}


def get_template(document_type, client_id, location_id=None):
    """
    The template saved for this location or client. Never the default: the
    default is only a starting point in Settings, so a client must have its
    own saved template before anything is emailed to it.
    """
    t = None
    if location_id:
        t = EmailTemplate.objects.filter(document_type=document_type, location_id=location_id).first()
    t = t or EmailTemplate.objects.filter(
        document_type=document_type, client_id=client_id, location_id__isnull=True
    ).first()
    if t is None and document_type == "PROFORMA":  # no pro forma template: the client's own invoice one
        return get_template("INVOICE", client_id, location_id)
    return t


def missing_template_message(document_type, client) -> str:
    label = TEMPLATE_LABELS.get(document_type, document_type.title())
    name = getattr(client, "code", None) or getattr(client, "name", "this client")
    return (f"{name} has no saved {label} email template, so nothing was sent. Go to Settings > Email > "
            f"Templates, pick \"{label}\" and {name}, check the wording and save it. Then send again.")


def require_template(document_type, client, location_id=None):
    t = get_template(document_type, client.id, location_id)
    if t is None:
        raise ApiError(missing_template_message(document_type, client), 409)
    return t


def wcc_location(w):
    """The location a WCC was made for: saved on the WCC, else the client's only location with that WCC well name."""
    if w.location_id:
        return Location.objects.filter(id=w.location_id).first()
    name = (w.well_name or "").strip()
    if not name:
        return None
    hits = list(Location.objects.filter(client_id=w.client_id, wcc_well_name__iexact=name)[:2])
    return hits[0] if len(hits) == 1 else None


def suggested_recipients(client_id, mode):
    settings_row = EmailSettings.objects.filter(id=1).first()
    general_cc = list(settings_row.general_cc or []) if settings_row else []
    if mode != "client":
        return [], general_cc
    ces = ClientEmailSettings.objects.filter(client_id=client_id).first()
    to = list(ces.to_emails or []) if ces else []
    cc = general_cc + (list(ces.cc_emails or []) if ces else [])
    return to, cc


# ---------------------------------------------------------------- documents


@dataclass
class Item:
    """One attachment: the rendered document plus its supporting files."""

    filename: str
    render: Callable[[], bytes]
    supporting: list = field(default_factory=list)  # (filename, content_type, object_path)
    # the finished package made in the browser (document + supporting files), if one was sent;
    # then the server does not draw the PDF itself
    prebuilt: bytes | None = None


@dataclass
class Bundle:
    document_type: str
    client: Client
    ids: list
    values: dict
    items: list
    on_sent_to_client: Callable[[], None] | None = None
    template_type: str | None = None  # email template to use, if not document_type (PROFORMA)
    location: object | None = None  # WCC for a location with its own recipients


def _sender_values(user):
    return {
        "senderName": user.full_name if user else "",
        "senderPosition": (user.position or "") if user else "",
        "companyName": company_name(),
    }


def _mark_sent(model, ids, client):
    """Sending to the client counts as submission: fill an empty sent date (due date follows)."""
    from api.views.invoices import apply_tracking

    today = datetime.now(LAGOS).date().isoformat()
    for obj in model.objects.filter(id__in=ids):
        if not obj.sent_date:
            apply_tracking(obj, {"sentDate": today}, client)


def _amounts(pairs):
    """[(currency, amount)] -> ('USD90,318.80, NGN31,311,622.10', 'USD 90,318.80, NGN 31,311,622.10')"""
    return ", ".join(f"{c}{fmt(a)}" for c, a in pairs), ", ".join(f"{c} {fmt(a)}" for c, a in pairs)


def invoice_bundle(invoice_id, user) -> Bundle:
    """
    One invoice, or the whole split pair (same split_batch_id, e.g. the USD
    and NGN parts) as one email with one PDF per invoice.
    """
    from api.views.invoices import serialize_invoice

    inv = Invoice.all_objects.filter(id=invoice_id).first()  # pro formas are emailed the same way
    if not inv:
        raise ApiError("Invoice not found", 404)
    group = [inv]
    if inv.is_split and inv.split_batch_id:
        group = list(Invoice.all_objects.filter(split_batch_id=inv.split_batch_id).order_by("invoice_number")) or [inv]
    client = Client.objects.get(id=inv.client_id)
    cdict = client_dict(client)

    def due(i):
        return (i.split_amount or 0) + i.vat if i.is_split else i.total

    def cur(i):
        return i.split_currency if i.is_split and i.split_currency else i.currency

    amounts, amounts_spaced = _amounts([(cur(i), due(i)) for i in group])
    values = {
        "invoiceNumber": inv.invoice_number,
        "invoiceNumbers": ", ".join(i.invoice_number for i in group),
        "amounts": amounts,
        "amountsSpaced": amounts_spaced,
        "invoiceList": "\n".join(f"- {i.invoice_number}: {cur(i)} {fmt(due(i))}" for i in group),
        "invoiceDate": ordinal_date(inv.invoice_date),
        "dueDate": ordinal_date(inv.due_date) if inv.due_date else "",
        "clientName": client.name,
        "clientCode": client.code,
        "period": inv.period,
        "description": inv.description or ((inv.line_items or [{}])[0] or {}).get("description", ""),
        "currency": cur(inv),
        "amountDue": fmt(due(inv)),
        "total": fmt(inv.total),
        "poNumber": inv.po_number or "",
        "nonPoRefNo": inv.non_po_ref_no or "",
        "rigWellName": inv.rig_well_name or "",
        **_sender_values(user),
    }
    items = []
    for i in group:
        data = serialize_invoice(i)
        items.append(
            Item(
                filename=invoice_file_name(data),
                render=lambda data=data, i=i: invoice_pdf(data, cdict, user_dicts(), signature_bytes(i.prepared_by_signature)),
                supporting=supporting(InvoiceDocument, invoice_id=i.id),
            )
        )
    ids = [i.id for i in group]
    if inv.is_proforma:  # own email template; sending does not start the payment clock
        return Bundle("INVOICE", client, ids, values, items, template_type="PROFORMA")
    return Bundle(
        "INVOICE",
        client,
        ids,
        values,
        items,
        on_sent_to_client=lambda: _mark_sent(Invoice, ids, client),
    )


def location_batch_bundle(split_batch_id, user) -> Bundle:
    from api.views.location_invoices import detail

    invoices = list(LocationInvoice.objects.filter(split_batch_id=split_batch_id).order_by("id"))
    if not invoices:
        raise ApiError("No invoices found for this batch", 404)
    client = Client.objects.get(id=invoices[0].client_id)
    cdict = client_dict(client)
    users = None
    items = []
    for inv in invoices:
        data = detail(inv)

        def render(data=data, inv=inv):
            nonlocal users
            users = users if users is not None else user_dicts()
            return location_invoice_pdf(data, cdict, users, signature_bytes(inv.prepared_by_signature))

        items.append(
            Item(
                filename=location_invoice_file_name(data),
                render=render,
                supporting=supporting(LocationInvoiceDocument, location_invoice_id=inv.id),
            )
        )
    first = invoices[0]
    values = {
        "invoiceNumbers": ", ".join(i.invoice_number for i in invoices),
        "invoiceList": "\n".join(f"- {i.invoice_number}: {i.currency} {fmt(i.total)}" for i in invoices),
        "amounts": _amounts([(i.currency, i.total) for i in invoices])[0],
        "amountsSpaced": _amounts([(i.currency, i.total) for i in invoices])[1],
        "invoiceDate": ordinal_date(first.invoice_date),
        "clientName": client.name,
        "clientCode": client.code,
        "locationName": first.location_name,
        "kind": "Rig Rate" if first.kind == "RIG_RATE" else "Catering",
        "period": first.period,
        "poNumber": first.po_number or "",
        "seNumber": first.se_number or "",
        **_sender_values(user),
    }
    ids = [i.id for i in invoices]
    return Bundle(
        "LOCATION_INVOICE",
        client,
        ids,
        values,
        items,
        on_sent_to_client=lambda: _mark_sent(LocationInvoice, ids, client),
        location=Location.objects.filter(id=first.location_id).first(),
    )


def wcc_bundle(wcc_id, user, use_effective_quantity_only=False) -> Bundle:
    from api.views.wcc import wcc_detail

    w = Wcc.objects.filter(id=wcc_id).first()
    if not w:
        raise ApiError("WCC not found", 404)
    client = Client.objects.get(id=w.client_id)
    data = wcc_detail(w)
    cdict = client_dict(client)
    sig_url = user.signature if user else None  # the WCC is signed by whoever sends it, as in the browser
    item = Item(
        filename=wcc_file_name(data),
        render=lambda: wcc_pdf(data, cdict, signature_bytes(sig_url), use_effective_quantity_only),
        supporting=supporting(WccDocument, wcc_id=w.id),
    )
    type_label = {"RIG_RATE": "Rig Rate", "CATERING": "Catering"}.get(w.wcc_type, "Normal")
    values = {
        "wccNumber": w.wcc_number,
        "jobDescription": w.job_description or "",
        "wellName": w.well_name or "",
        "wccType": type_label,
        "poNumber": w.po_number or "",
        "serviceEntryNumber": w.service_entry_number or "",
        "clientName": client.name,
        "clientCode": client.code,
        "amounts": _amounts([(c, a) for c, a in (("USD", w.total_usd), ("NGN", w.total_ngn)) if a])[0],
        "amountsSpaced": _amounts([(c, a) for c, a in (("USD", w.total_usd), ("NGN", w.total_ngn)) if a])[1],
        "totalUsd": fmt(w.total_usd) if w.total_usd else "",
        "totalNgn": fmt(w.total_ngn) if w.total_ngn else "",
        **_sender_values(user),
    }
    return Bundle("WCC", client, [w.id], values, [item], location=wcc_location(w))


# ---------------------------------------------------------------- preview / send


def preview(bundle: Bundle, mode: str) -> dict:
    tpl = require_template(
        bundle.template_type or bundle.document_type, bundle.client,
        bundle.location.id if bundle.location is not None else None,
    )
    subject_t, body_t = tpl.subject, tpl.body
    to, cc = suggested_recipients(bundle.client.id, mode)
    loc = bundle.location
    if mode == "client" and loc is not None and (loc.wcc_to_emails or loc.wcc_cc_emails):
        # this location has its own WCC recipients: they replace the client's To, and add to CC
        to = list(loc.wcc_to_emails or []) or to
        cc = cc + [e for e in (loc.wcc_cc_emails or []) if e not in cc]
    return {
        "documentType": bundle.document_type,
        "documentIds": bundle.ids,
        "clientId": bundle.client.id,
        "clientName": bundle.client.name,
        "mode": mode,
        "to": to,
        "cc": cc,
        "subject": templating.render(subject_t, bundle.values),
        "body": templating.render(body_t, bundle.values),
        "templateId": tpl.id if tpl else None,
        "unknownPlaceholders": templating.unknown_placeholders(
            subject_t + "\n" + body_t, bundle.template_type or bundle.document_type
        ),
        "attachments": [
            {"documentId": bundle.ids[n] if n < len(bundle.ids) else None, "filename": i.filename,
             "supportingDocuments": [s[0] for s in i.supporting]}
            for n, i in enumerate(bundle.items)
        ],
    }


def use_prebuilt(bundle: Bundle, attachments) -> Bundle:
    """
    Puts the packages the browser made (and uploaded to private storage) on the bundle's items.
    attachments: [{"documentId", "objectPath"}], one per document of the bundle. Empty: the server
    draws the PDFs itself (automatic reminders, older screens).
    """
    if not attachments:
        return bundle
    by_id = {int(a["documentId"]): a["objectPath"] for a in attachments if a.get("objectPath")}
    for n, item in enumerate(bundle.items):
        doc_id = bundle.ids[n] if n < len(bundle.ids) else None
        path = by_id.get(int(doc_id)) if doc_id is not None else None
        if not path:
            raise ApiError(f"The PDF of {item.filename} was not made. Close the window and try again.", 400)
        item.prebuilt = read_prebuilt(path, item.filename)
    return bundle


def read_prebuilt(object_path: str, filename: str) -> bytes:
    """Reads back a package the browser uploaded (private storage, top-level upload name only)."""
    path = str(object_path).lstrip("/")
    if not path or ".." in path or "/" in path or "\\" in path:
        raise ApiError("Invalid attachment.", 400)
    try:
        data = storage.read_bytes(storage.private_key(path))
    except Exception as exc:  # noqa: BLE001
        raise ApiError(f"The PDF of {filename} could not be read back. Try again.", 400) from exc
    if not data or not data[:5].startswith(b"%PDF"):
        raise ApiError(f"{filename} is not a PDF. Try again.", 400)
    return data


def build_item_package(item: Item):
    """The document PDF with its supporting files appended. Returns (pdf_bytes, warnings)."""
    if item.prebuilt is not None:
        from .pdf_optimize import optimize_pdf  # lossless; keeps emails small

        return optimize_pdf(package.unlock(item.prebuilt)), []
    files = []
    for filename, content_type, object_path in item.supporting:
        try:
            files.append((filename, content_type, storage.read_bytes(storage.private_key(object_path))))
        except Exception:  # noqa: BLE001
            files.append((filename, content_type, None))
    return package.build_package(item.render(), files)


def package_for(document_type: str, document_id: int, user=None, object_path=None):
    """(filename, pdf_bytes) of one invoice's package, the same file the client gets by email.
    object_path: the package made in the browser (used instead of drawing it here)."""
    if document_type == "INVOICE":
        bundle = invoice_bundle(int(document_id), user)
    else:
        inv = LocationInvoice.objects.filter(id=document_id).only("split_batch_id").first()
        if not inv:
            raise ApiError("Location invoice not found", 404)
        bundle = location_batch_bundle(inv.split_batch_id, user)
    item = bundle.items[bundle.ids.index(int(document_id))]
    if object_path:
        item.prebuilt = read_prebuilt(object_path, item.filename)
    pdf, _ = build_item_package(item)
    return item.filename, pdf


def send(bundle: Bundle, user, *, mode, to, cc, user_ids, subject, body, mark_as_sent, reply_to=None, html=None):
    extra = [u.email for u in AppUser.objects.filter(id__in=user_ids or [])]
    to = clean_emails(list(to or []) + extra)
    cc = [e for e in clean_emails(cc) if e.lower() not in {t.lower() for t in to}]
    if not to:
        raise ApiError("Add at least one recipient", 400)
    if not (subject or "").strip():
        raise ApiError("Subject is required", 400)
    require_template(bundle.template_type or bundle.document_type, bundle.client,
                     bundle.location.id if bundle.location is not None else None)

    attachments, warnings = [], []
    for item in bundle.items:
        pdf, w = build_item_package(item)
        warnings += w
        attachments.append((item.filename, "application/pdf", pdf))

    size = sum(len(a[2]) for a in attachments)
    if size > MAX_TOTAL_BYTES:
        raise ApiError(
            f"Attachments are {size / 1024 / 1024:.1f} MB, over the ~24 MB email limit. "
            "Remove or compress some supporting documents.",
            400,
        )

    settings_row = EmailSettings.objects.filter(id=1).first()
    msg = mailer.build_message(
        to=to,
        cc=cc,
        subject=subject.strip(),
        body=body or "",
        attachments=attachments,
        reply_to=reply_to or (settings_row.reply_to if settings_row else None),
        html=html,
    )
    log_row = EmailLog(
        document_type=bundle.document_type,
        document_ids=bundle.ids,
        client_id=bundle.client.id,
        sent_by_user_id=user.id if user else None,
        to_emails=to,
        cc_emails=cc,
        subject=subject.strip(),
        body=body or "",
        attachments=[{"filename": a[0], "size": len(a[2])} for a in attachments],
        created_at=timezone.now(),
    )
    try:
        log_row.provider = mailer.send(msg, to + cc)
    except Exception as exc:  # noqa: BLE001
        log.exception("Email send failed")
        log_row.status, log_row.error = "FAILED", str(exc)[:2000]
        log_row.save(force_insert=True)
        raise ApiError(f"Email could not be sent: {exc}", 502)

    log_row.status = "SENT"
    log_row.save(force_insert=True)
    if mode == "client" and mark_as_sent and bundle.on_sent_to_client:
        bundle.on_sent_to_client()
    return {"status": "SENT", "logId": log_row.id, "to": to, "cc": cc, "warnings": warnings}


def serialize_log(l: EmailLog) -> dict:
    return row(l)
