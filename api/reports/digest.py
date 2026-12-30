"""
Daily digest: one short morning summary per person who turned it on (My profile > App and notifications),
by push notification, email, or both. Covers what became overdue since yesterday, approvals waiting for
them, SAP sends to check, and the Needs attention counts.
"""
from datetime import timedelta

from django.conf import settings
from django.utils import timezone

from api.lib import push
from api.lib.stuck import build as stuck_build
from api.lib.tracking import pending_payments, today
from api.models import AppUser, EmailApproval, Invoice, Job, LocationInvoice, UserDigest

from .common import send_email


def _app_url() -> str:
    origins = getattr(settings, "CORS_ALLOWED_ORIGINS", None) or [""]
    return (origins[0] or "").rstrip("/")


def _money(totals: dict) -> str:
    return ", ".join(f"{cur} {amt:,.2f}" for cur, amt in sorted(totals.items()) if amt) or "nothing"


def shared_facts() -> dict:
    """The parts that are the same for everyone."""
    t = today()
    unpaid = pending_payments(None, None, "sent")
    new_overdue = [r for r in unpaid if r["dueDate"] and r["outstanding"] > 0.005 and str(r["dueDate"])[:10] == (t - timedelta(days=1)).isoformat()]
    overdue = [r for r in unpaid if (r["daysOverdue"] or 0) > 0 and r["outstanding"] > 0.005]
    tot_new, tot_all = {}, {}
    for rows, tot in ((new_overdue, tot_new), (overdue, tot_all)):
        for r in rows:
            tot[r["currency"]] = tot.get(r["currency"], 0.0) + r["outstanding"]
    uncertain = (Invoice.objects.filter(sap_send_state="UNCERTAIN").count()
                 + LocationInvoice.objects.filter(sap_send_state="UNCERTAIN").count())
    failed_sap = Job.objects.filter(path__startswith="/api/sap/direct", status="FAILED",
                                    updated_at__gte=timezone.now() - timedelta(days=1)).count()
    stuck = stuck_build()
    return {
        "date": t, "newOverdue": new_overdue, "newOverdueTotal": tot_new, "overdueCount": len(overdue),
        "overdueTotal": tot_all, "sapUncertain": uncertain, "sapFailed": failed_sap,
        "stuck": [(s["label"], s["count"]) for s in stuck["steps"] if s["count"]],
    }


def for_user(user, facts) -> tuple[str, str, str]:
    """(push body, email subject, email body) for one person."""
    waiting = EmailApproval.objects.filter(status="PENDING", approver_user_id=user.id).count()
    lines, short = [], []
    if facts["newOverdue"]:
        lines.append(f"Became overdue yesterday: {len(facts['newOverdue'])} document(s), {_money(facts['newOverdueTotal'])}.")
        lines += [f"  - {r['number']} ({r['clientCode'] or r['clientName']}): {r['currency']} {r['outstanding']:,.2f}"
                  for r in facts["newOverdue"][:15]]
        short.append(f"{len(facts['newOverdue'])} newly overdue")
    lines.append(f"Overdue in total: {facts['overdueCount']} document(s), {_money(facts['overdueTotal'])}.")
    if waiting:
        lines.append(f"Waiting for your approval: {waiting} email(s) to clients.")
        short.append(f"{waiting} approval{'s' if waiting != 1 else ''} waiting")
    if facts["sapUncertain"] or facts["sapFailed"]:
        lines.append(f"SAP: {facts['sapFailed']} send(s) failed in the last day, {facts['sapUncertain']} to check in SAP.")
        short.append("SAP sends to check")
    if facts["stuck"]:
        lines.append("Needs attention:")
        lines += [f"  - {label}: {n}" for label, n in facts["stuck"]]
        short.append(f"{sum(n for _, n in facts['stuck'])} stuck")
    url = _app_url()
    if url:
        lines += ["", f"Open Needs attention: {url}/stuck"]
    name = user.first_name or "there"
    date_text = facts["date"].strftime("%A %d %B %Y")
    body = f"Good morning {name},\n\nHere is the day's summary for {date_text}.\n\n" + "\n".join(lines) + \
        "\n\nYou get this because the daily digest is on in My profile. Turn it off there at any time."
    push_body = ", ".join(short) or "Nothing new. Overdue: " + _money(facts["overdueTotal"])
    return push_body, f"Daily summary for {facts['date']:%d %b %Y}", body


def send_digest() -> dict:
    subs = list(UserDigest.objects.filter(by_push=True) | UserDigest.objects.filter(by_email=True))
    if not subs:
        return {"sent": 0, "note": "Nobody has the daily digest on."}
    facts = shared_facts()
    users = {u.id: u for u in AppUser.objects.filter(id__in=[s.user_id for s in subs])}
    pushed = emailed = 0
    for s in subs:
        u = users.get(s.user_id)
        if not u:
            continue
        push_body, subject, body = for_user(u, facts)
        if s.by_push:
            push.notify([u.id], "daily_digest", "Your daily summary", push_body, url="/stuck", tag="daily-digest")
            pushed += 1
        if s.by_email and u.email:
            ok, _ = send_email(document_type="DIGEST", to=[u.email], subject=subject, body=body, attachments=[])
            emailed += 1 if ok else 0
    return {"pushed": pushed, "emailed": emailed}
