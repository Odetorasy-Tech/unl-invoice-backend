"""
NEW: supervisor approval for client emails (works offline).

1. Preparer clicks "Send for approval": the supervisor (any email address,
   app user or not) gets the PDF package plus the client email that will go
   out. Replies go back to the preparer.
2. The supervisor approves offline (reply, call, in person).
3. The preparer clicks "Approved - send to client" on one or many waiting
   items (Approvals page): each prepared email goes to its client. Or
   "Rejected" with the reason.
A supervisor who is an app user can also do step 3 themselves.
"""
from html import escape

from django.conf import settings
from django.db.models import Q
from django.utils import timezone
from rest_framework import serializers
from rest_framework.decorators import api_view
from rest_framework.response import Response

from api.lib import push
from api.lib import document_email as de
from api.lib.errors import ApiError
from api.lib.permissions import has_role
from api.lib.validate import parse
from api.views.email import AttachmentBody
from api.models import AppUser, Client, EmailApproval
from api.reports.common import send_email


def _app_link(path: str) -> str:
    base = (getattr(settings, "CORS_ALLOWED_ORIGINS", None) or [""])[0].rstrip("/")
    return f"{base}{path}"


def _bundle(document_type, key, user, eff=False):
    if document_type == "INVOICE":
        return de.invoice_bundle(int(key), user)
    if document_type == "LOCATION_INVOICE":
        return de.location_batch_bundle(key, user)
    if document_type == "WCC":
        return de.wcc_bundle(int(key), user, eff)
    raise ApiError("Unknown document type", 400)


def _name(user):
    return user.full_name if user else "Someone"


def _json(a: EmailApproval, users=None):
    users = users or {}
    client = Client.objects.filter(id=a.client_id).only("name", "code").first()
    return {
        "id": a.id,
        "documentType": a.document_type,
        "bundleKey": a.bundle_key,
        "documentIds": a.document_ids,
        "clientId": a.client_id,
        "clientName": client.name if client else None,
        "clientCode": client.code if client else None,
        "summary": a.summary,
        "requestedBy": users.get(a.requested_by_user_id),
        "approver": users.get(a.approver_user_id)
        or ({"id": None, "name": a.approver_name or a.approver_email, "email": a.approver_email} if a.approver_email else None),
        "to": a.to_emails,
        "cc": a.cc_emails,
        "subject": a.subject,
        "body": a.body,
        "markAsSent": a.mark_as_sent,
        "requestNote": a.request_note,
        "status": a.status,
        "decisionNote": a.decision_note,
        "decidedBy": users.get(a.decided_by_user_id),
        "decidedAt": a.decided_at.isoformat() if a.decided_at else None,
        "error": a.error,
        "createdAt": a.created_at.isoformat(),
    }


def _users(*ids):
    return {
        u.id: {"id": u.id, "name": u.full_name, "email": u.email}
        for u in AppUser.objects.filter(id__in=[i for i in ids if i])
    }



def _approval_email(a: EmailApproval, client_name: str, summary: str, sender: str, link: str):
    """The supervisor's email: our note on top, the client email shown in its own box below."""
    greeting = f"Dear {a.approver_name}," if a.approver_name else "Hello,"
    intro = (
        f"Please review the attached invoice package for {client_name} ({summary}) "
        "and reply to approve it before it is sent to the client."
    )

    # plain text (for mail apps that do not show HTML)
    text = (
        f"{greeting}\n\n{intro}\n\n"
        + (f"Note: {a.request_note}\n\n" if a.request_note else "")
        + (f"You can also approve it in the app: {link}\n\n" if link else "")
        + f"Kind regards,\n{sender}\n\n"
        + "=" * 60 + "\n"
        + "EMAIL THAT WILL GO TO THE CLIENT (not sent yet)\n"
        + "=" * 60 + "\n"
        + f"To: {', '.join(a.to_emails)}\n"
        + (f"CC: {', '.join(a.cc_emails)}\n" if a.cc_emails else "")
        + f"Subject: {a.subject}\n"
        + "-" * 60 + "\n"
        + f"{a.body}\n"
        + "=" * 60 + "\n"
        + "END OF CLIENT EMAIL\n"
    )

    # HTML: light styling, inline so Outlook and Gmail keep it
    def e(v):
        return escape(v or "")

    def lines(v):
        return e(v).replace("\n", "<br>")

    font = "font-family:Arial,Helvetica,sans-serif;font-size:14px;color:#111827;"
    head = f"To: {e(', '.join(a.to_emails))}<br>"
    if a.cc_emails:
        head += f"CC: {e(', '.join(a.cc_emails))}<br>"
    head += f"Subject: <b>{e(a.subject)}</b>"
    html = (
        f'<div style="{font}line-height:1.5;max-width:640px;">'
        f"<p>{e(greeting)}</p><p>{e(intro)}</p>"
        + (f"<p><b>Note:</b> {lines(a.request_note)}</p>" if a.request_note else "")
        + (f'<p>You can also approve it in the app: <a href="{e(link)}">{e(link)}</a></p>' if link else "")
        + f"<p>Kind regards,<br>{e(sender)}</p>"
        + '<div style="border:1px solid #d1d5db;border-radius:6px;margin-top:20px;">'
        + '<div style="background:#f3f4f6;padding:8px 12px;font-size:12px;font-weight:bold;color:#374151;">'
        + "EMAIL THAT WILL GO TO THE CLIENT (not sent yet)</div>"
        + f'<div style="padding:8px 12px;font-size:13px;color:#4b5563;border-bottom:1px solid #e5e7eb;">{head}</div>'
        + f'<div style="padding:12px;">{lines(a.body)}</div>'
        + "</div></div>"
    )
    return text, html


class RequestBody(serializers.Serializer):
    approverEmail = serializers.CharField(required=False, allow_blank=True, default="")
    approverName = serializers.CharField(required=False, allow_blank=True, default="")
    approverUserId = serializers.CharField(required=False, allow_blank=True, default="")
    to = serializers.ListField(child=serializers.CharField(), required=False, default=list)
    cc = serializers.ListField(child=serializers.CharField(), required=False, default=list)
    subject = serializers.CharField()
    body = serializers.CharField(allow_blank=True)
    markAsSent = serializers.BooleanField(required=False, default=True)
    useEffectiveQuantityOnly = serializers.BooleanField(required=False, default=False)
    note = serializers.CharField(required=False, allow_blank=True, default="")
    attachments = AttachmentBody(many=True, required=False, default=list)


def request_approval(request, document_type, key):
    b = parse(RequestBody, request.data)
    approver = AppUser.objects.filter(id=b["approverUserId"]).first() if b["approverUserId"] else None
    approver_email = approver.email if approver else (de.clean_emails([b["approverEmail"]]) or [""])[0]
    if not approver_email:
        raise ApiError("Type your supervisor's email address", 400)
    if not approver:  # the supervisor may also be an app user under that email
        approver = AppUser.objects.filter(email__iexact=approver_email).first()
    to = de.clean_emails(b["to"])
    if not to:
        raise ApiError("Add the client's To address first", 400)
    attachments = [dict(a) for a in b["attachments"]]
    if not attachments and settings.REQUIRE_BROWSER_PDF:
        raise ApiError("The app was updated. Refresh the page, then send for approval again.", 409)
    bundle = de.use_prebuilt(_bundle(document_type, key, request.user, b["useEffectiveQuantityOnly"]), attachments)
    summary = bundle.values.get("invoiceNumbers") or bundle.values.get("invoiceNumber") or bundle.values.get("wccNumber") or ""
    approval = EmailApproval.objects.create(
        document_type=document_type,
        bundle_key=str(key),
        document_ids=bundle.ids,
        client_id=bundle.client.id,
        summary=summary,
        requested_by_user_id=request.user.id,
        approver_user_id=approver.id if approver else "",
        approver_email=approver_email,
        approver_name=(approver.full_name if approver else b["approverName"].strip()),
        to_emails=to,
        cc_emails=de.clean_emails(b["cc"]),
        subject=b["subject"].strip(),
        body=b["body"],
        mark_as_sent=b["markAsSent"],
        use_effective_quantity_only=b["useEffectiveQuantityOnly"],
        request_note=b["note"].strip(),
        attachments=attachments,
    )
    link = _app_link(f"/approvals/{approval.id}") if approver else ""
    internal_body, internal_html = _approval_email(approval, bundle.client.name, summary, _name(request.user), link)
    try:
        de.send(
            bundle, request.user, mode="internal", to=[approver_email], cc=[], user_ids=[],
            subject=f"For approval: {approval.subject}", body=internal_body, html=internal_html, mark_as_sent=False,
            reply_to=request.user.email,  # the supervisor's "approved" reply comes back to the preparer
        )
    except ApiError:
        approval.delete()  # the old request (if any) stays valid
        raise
    _replace_older(approval, request.user)
    if approver and approver.id != request.user.id:
        push.notify([approver.id], "approval_request", f"Approval needed: {summary or approval.subject}",
                    f"{_name(request.user)} asks you to approve an email to {bundle.client.name}.",
                    url=f"/approvals/{approval.id}", tag=f"approval-{approval.id}")
    return Response(_json(approval, _users(request.user.id, approval.approver_user_id)), status=201)


def _replace_older(new: EmailApproval, user):
    """Resent for approval: any older waiting request for the same invoice(s) can no longer be sent."""
    ids = set(map(str, new.document_ids or []))
    old = [
        a for a in EmailApproval.objects.filter(document_type=new.document_type, status="PENDING").exclude(id=new.id)
        if a.bundle_key == new.bundle_key or ids & set(map(str, a.document_ids or []))
    ]
    for a in old:
        a.status = "REPLACED"
        a.decided_by_user_id, a.decided_at = user.id, timezone.now()
        a.decision_note = f"Resent for approval as #{new.id}"
        a.save(update_fields=["status", "decided_by_user_id", "decided_at", "decision_note"])


@api_view(["GET"])
def approvals(request):
    """?status=PENDING|SENT|REJECTED|FAILED|REPLACED|all &mine=1 (sent by me or waiting for me)"""
    qs = EmailApproval.objects.order_by("-id")
    status = request.query_params.get("status", "PENDING")
    if status != "all":
        qs = qs.filter(status=status)
    if request.query_params.get("mine") == "1":
        qs = qs.filter(Q(approver_user_id=request.user.id) | Q(requested_by_user_id=request.user.id))
    elif not has_role(request.user, "APPROVER"):
        qs = qs.filter(requested_by_user_id=request.user.id)
    rows = list(qs[:200])
    users = _users(*{x for a in rows for x in (a.requested_by_user_id, a.approver_user_id, a.decided_by_user_id)})
    return Response([_json(a, users) for a in rows])


@api_view(["GET"])
def approval_item(request, approval_id):
    a = EmailApproval.objects.filter(id=approval_id).first()
    if not a:
        raise ApiError("Approval request not found", 404)
    data = _json(a, _users(a.requested_by_user_id, a.approver_user_id, a.decided_by_user_id))
    try:
        bundle = _bundle(a.document_type, a.bundle_key, None, a.use_effective_quantity_only)
        data["attachments"] = [
            {"filename": i.filename, "supportingDocuments": [s[0] for s in i.supporting]} for i in bundle.items
        ]
    except ApiError:
        data["attachments"] = []
    data["canDecide"] = a.status == "PENDING" and _may_decide(request.user, a)
    return Response(data)


def _may_decide(user, a: EmailApproval) -> bool:
    return user.id in (a.requested_by_user_id, a.approver_user_id) or has_role(user, "APPROVER")


def _decidable(request, approval_id) -> EmailApproval:
    a = EmailApproval.objects.filter(id=approval_id).first()
    if not a:
        raise ApiError("Approval request not found", 404)
    if a.status == "REPLACED":
        raise ApiError(f"Out of date: {a.decision_note}. Use the newer request.", 400)
    if a.status != "PENDING":
        raise ApiError(f"Already {a.status.lower()}", 400)
    if not _may_decide(request.user, a):
        raise ApiError("Only the person who sent it for approval, the approver or an approver/admin can do this", 403)
    return a


def _tell_requester(a: EmailApproval, subject, body):
    requester = AppUser.objects.filter(id=a.requested_by_user_id).first()
    if requester:
        send_email(document_type="APPROVAL", to=[requester.email], subject=subject, body=body, attachments=[],
                   client_id=a.client_id)


class ApproveBody(serializers.Serializer):
    to = serializers.ListField(child=serializers.CharField(), required=False)
    cc = serializers.ListField(child=serializers.CharField(), required=False)
    subject = serializers.CharField(required=False)
    body = serializers.CharField(required=False, allow_blank=True)
    note = serializers.CharField(required=False, allow_blank=True, default="")


def _send_approved(request, a: EmailApproval, b: dict) -> EmailApproval:
    for src, dst in (("to", "to_emails"), ("cc", "cc_emails")):
        if src in b:
            setattr(a, dst, de.clean_emails(b[src]))
    if "subject" in b:
        a.subject = b["subject"].strip()
    if "body" in b:
        a.body = b["body"]
    requester = AppUser.objects.filter(id=a.requested_by_user_id).first()
    bundle = _bundle(a.document_type, a.bundle_key, requester, a.use_effective_quantity_only)
    # the same PDFs the supervisor got with the request
    de.use_prebuilt(bundle, a.attachments or [])
    a.decided_by_user_id, a.decided_at, a.decision_note = request.user.id, timezone.now(), b["note"].strip()
    try:
        result = de.send(
            bundle, requester or request.user, mode="client", to=a.to_emails, cc=a.cc_emails, user_ids=[],
            subject=a.subject, body=a.body, mark_as_sent=a.mark_as_sent,
        )
    except ApiError as exc:
        a.status, a.error = "FAILED", str(exc.detail)[:2000]
        a.save()
        raise
    a.status, a.sent_log_id, a.error = "SENT", result.get("logId"), ""
    a.save()
    if request.user.id != a.requested_by_user_id:
        push.notify([a.requested_by_user_id], "approval_result", f"Approved and sent: {a.summary or a.subject}",
                    f"{_name(request.user)} approved your email and it went to the client.",
                    url=f"/approvals/{a.id}", tag=f"approval-{a.id}")
        _tell_requester(
            a,
            f"Approved and sent: {a.subject}",
            f"{_name(request.user)} approved your email to the client and it has been sent.\n\n"
            + (f"Note: {a.decision_note}\n\n" if a.decision_note else "")
            + f"To: {', '.join(a.to_emails)}\nSubject: {a.subject}",
        )
    return a


@api_view(["POST"])
def approve(request, approval_id):
    """Approved (offline or in the app): send to the client now."""
    a = _decidable(request, approval_id)
    a = _send_approved(request, a, parse(ApproveBody, request.data))
    return Response(_json(a, _users(a.requested_by_user_id, a.approver_user_id, a.decided_by_user_id)))


class BulkBody(serializers.Serializer):
    ids = serializers.ListField(child=serializers.IntegerField(), allow_empty=False, max_length=4)


@api_view(["POST"])
def approve_many(request):
    """Several approved items at once (max 4 per call; the app sends in groups)."""
    ids = parse(BulkBody, request.data)["ids"]
    results = []
    for approval_id in ids:
        try:
            a = _decidable(request, approval_id)
            a = _send_approved(request, a, {"note": ""})
            results.append({"id": approval_id, "status": "SENT", "summary": a.summary})
        except ApiError as exc:
            results.append({"id": approval_id, "status": "FAILED", "error": str(exc.detail)})
    return Response({"results": results})


class RejectBody(serializers.Serializer):
    note = serializers.CharField(min_length=1)


@api_view(["POST"])
def reject(request, approval_id):
    a = _decidable(request, approval_id)
    b = parse(RejectBody, request.data)
    a.status, a.decision_note = "REJECTED", b["note"].strip()
    a.decided_by_user_id, a.decided_at = request.user.id, timezone.now()
    a.save()
    if request.user.id != a.requested_by_user_id:
        push.notify([a.requested_by_user_id], "approval_result", f"Not approved: {a.summary or a.subject}",
                    f"{_name(request.user)}: {a.decision_note}", url=f"/approvals/{a.id}", tag=f"approval-{a.id}")
        _tell_requester(
            a,
            f"Not approved: {a.subject}",
            f"{_name(request.user)} did not approve your email to the client.\n\nReason: {a.decision_note}\n\n"
            f"Open it: {_app_link(f'/approvals/{a.id}')}",
        )
    return Response(_json(a, _users(a.requested_by_user_id, a.approver_user_id, a.decided_by_user_id)))


# URL entry points per document type (same keys as the email routes)
@api_view(["POST"])
def invoice_request(request, invoice_id):
    return request_approval(request, "INVOICE", invoice_id)


@api_view(["POST"])
def location_batch_request(request, split_batch_id):
    return request_approval(request, "LOCATION_INVOICE", split_batch_id)


@api_view(["POST"])
def wcc_request(request, wcc_id):
    return request_approval(request, "WCC", wcc_id)
