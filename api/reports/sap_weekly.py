"""
Weekly SAP batch: every invoice/location invoice still PENDING (not posted,
not in a batch) that has no problems goes into one upload zip, which is
emailed. Items with problems (missing account, product...) are listed in
the email so someone fixes the setup.
"""
from api.lib.tracking import pending_postings, today
from api.models import AutomationSettings
from api.sap.service import batch_zip_name, create_batch, plan

from .common import send_email


def run_weekly_sap(posting_date=None, recipients=None, user_id=None):
    run_date = today()  # posting dates are automatic per invoice unless posting_date is given
    pending = [
        {"documentType": r["documentType"], "id": r["id"]}
        for r in pending_postings(status="PENDING")
        if r["documentType"] in ("INVOICE", "LOCATION_INVOICE")
    ]
    planned = plan(pending, posting_date)
    good = [p for p in planned if not p.problems]
    skipped = [p for p in planned if p.problems]
    if recipients is None:
        a = AutomationSettings.objects.filter(id=1).first()
        recipients = list(a.sap_batch_recipients or []) if a else []
    if not good and not skipped:
        return {"status": "NOTHING", "files": 0, "skipped": []}

    attachments, batch_id = [], None
    lines = [f"Posting date: {posting_date:%d %b %Y}" if posting_date else
             "Posting dates: invoice date, or month-end if the invoice's month is over", ""]
    if good:
        batch, data = create_batch(good, posting_date, user_id)
        batch_id = batch.id
        attachments.append((batch_zip_name(batch), "application/zip", data))
        lines.append(f"{len(good)} sales order file(s) in batch #{batch.id}:")
        lines += [f"- {p.invoice_number} ({p.client_name})" for p in good]
        lines += ["", "Upload them with the SAP Excel add-in, save back, then import the files in "
                  "Postings & Payments -> SAP batches & results."]
    if skipped:
        lines += ["", f"{len(skipped)} item(s) left out, fix and include next time:"]
        lines += [f"- {p.invoice_number}: {'; '.join(p.problems)}" for p in skipped]
    ok, err = send_email(
        document_type="SAP_BATCH",
        to=recipients,
        subject=f"SAP upload batch {run_date:%d %b %Y}" + (f" (#{batch_id})" if batch_id else " - nothing ready"),
        body="\n".join(lines),
        attachments=attachments,
    )
    return {
        "status": "SENT" if ok else "FAILED",
        "error": err,
        "batchId": batch_id,
        "files": len(good),
        "skipped": [{"invoiceNumber": p.invoice_number, "problems": p.problems} for p in skipped],
    }
