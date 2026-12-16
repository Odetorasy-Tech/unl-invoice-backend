"""Shared bits for the scheduled jobs and reports."""
import logging

from django.utils import timezone

from api.lib import mailer
from api.lib.document_email import clean_emails, company_name
from api.models import ClientReportSettings, EmailLog, EmailSettings

log = logging.getLogger(__name__)


def money(v):
    return f"{v:,.2f}"


def per_currency(totals: dict) -> str:
    return "; ".join(f"{cur} {money(v)}" for cur, v in sorted(totals.items()) if v) or "0.00"


class Labeller:
    """
    Report name for a document's client. A client can have a label
    (SPDC -> "Renaissance") and split keywords (SNEPCO -> NATT / Q7000):
    when a keyword appears in the document's well/location/description/PO
    text the name becomes "<label> <keyword>".
    """

    def __init__(self):
        self.cfg = {c.client_id: c for c in ClientReportSettings.objects.all()}

    def __call__(self, client_id, client_code, *texts):
        c = self.cfg.get(client_id)
        base = (c.label if c and c.label else None) or client_code or "?"
        if c and c.split_keywords:
            hay = " ".join(t for t in texts if t).upper()
            for kw in c.split_keywords:
                if kw and kw.upper() in hay:
                    return f"{base} {kw}"
        return base


def send_email(*, document_type, to, cc=(), subject, body, attachments, client_id=None, document_ids=()):
    """Sends and logs. Returns (ok, error)."""
    to = clean_emails(list(to))
    cc = [e for e in clean_emails(list(cc)) if e.lower() not in {t.lower() for t in to}]
    if not to:
        return False, "No recipients"
    settings_row = EmailSettings.objects.filter(id=1).first()
    msg = mailer.build_message(
        to=to, cc=cc, subject=subject, body=body, attachments=attachments,
        reply_to=settings_row.reply_to if settings_row else None,
    )
    row = EmailLog(
        document_type=document_type,
        document_ids=list(document_ids),
        client_id=client_id,
        sent_by_user_id=None,
        to_emails=to,
        cc_emails=cc,
        subject=subject,
        body=body,
        attachments=[{"filename": a[0], "size": len(a[2])} for a in attachments],
        created_at=timezone.now(),
    )
    try:
        row.provider = mailer.send(msg, to + cc)
    except Exception as exc:  # noqa: BLE001
        log.exception("Scheduled email failed")
        row.status, row.error = "FAILED", str(exc)[:2000]
        row.save(force_insert=True)
        return False, str(exc)
    row.status = "SENT"
    row.save(force_insert=True)
    return True, None


def sender_values(user=None):
    return {
        "senderName": user.full_name if user else "",
        "senderPosition": (user.position or "") if user else "",
        "companyName": company_name(),
    }
