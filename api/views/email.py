"""NEW: email settings, per-client templates and sending documents by email."""
from django.db import IntegrityError
from django.db.models import Q
from django.utils import timezone
from rest_framework import serializers
from django.conf import settings
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import AllowAny
from rest_framework.response import Response

from api.lib import document_email as de
from api.lib import mailer
from api.lib.errors import ApiError
from api.lib.rows import row
from api.lib.templating import PLACEHOLDERS, unknown_placeholders
from api.lib.validate import int_param, parse
from api.models import DOCUMENT_TYPES, Client, ClientEmailSettings, EmailLog, EmailSettings, EmailTemplate, Location


def _emails():
    return serializers.ListField(child=serializers.CharField(allow_blank=True), required=False)


# ---------------------------------------------------------------- settings


class GeneralSettingsBody(serializers.Serializer):
    generalCc = _emails()
    replyTo = serializers.CharField(required=False, allow_null=True, allow_blank=True)
    provider = serializers.ChoiceField(choices=[""] + list(mailer.PROVIDERS), required=False)
    approvalRequired = serializers.BooleanField(required=False)
    defaultApproverUserId = serializers.CharField(required=False, allow_null=True, allow_blank=True)
    defaultApproverEmail = serializers.CharField(required=False, allow_blank=True, max_length=320)
    fallbackProvider = serializers.ChoiceField(choices=[""] + list(mailer.PROVIDERS), required=False)


def _settings_json(obj):
    return {
        "generalCc": obj.general_cc or [],
        "replyTo": obj.reply_to,
        "approvalRequired": obj.approval_required,
        "defaultApproverUserId": obj.default_approver_user_id,
        "defaultApproverEmail": obj.default_approver_email or "",
        "provider": obj.provider or "",
        "fallbackProvider": obj.fallback_provider or "",
        "defaultProvider": mailer.default_provider(),
        "providers": [
            {"value": k, "label": v, "configured": mailer.configured(k)}
            for k, v in mailer.PROVIDERS.items()
            if k != "console" or mailer.default_provider() == "console"
        ],
    }


@api_view(["GET", "PUT"])
def email_settings(request):
    obj, _ = EmailSettings.objects.get_or_create(id=1, defaults={"general_cc": []})
    if request.method == "PUT":
        body = parse(GeneralSettingsBody, request.data)
        if "generalCc" in body:
            obj.general_cc = de.clean_emails(body["generalCc"])
        if "replyTo" in body:
            reply = (body["replyTo"] or "").strip()
            obj.reply_to = de.clean_emails([reply])[0] if reply else None
        if "approvalRequired" in body:
            obj.approval_required = body["approvalRequired"]
        if "defaultApproverUserId" in body:
            obj.default_approver_user_id = body["defaultApproverUserId"] or None
        if "defaultApproverEmail" in body:
            obj.default_approver_email = (de.clean_emails([body["defaultApproverEmail"]]) or [""])[0] if body["defaultApproverEmail"].strip() else ""
        for src, dst in (("provider", "provider"), ("fallbackProvider", "fallback_provider")):
            if src in body:
                if body[src] and not mailer.configured(body[src]):
                    raise ApiError(f"{mailer.PROVIDERS[body[src]]} is not set up on the server yet", 400)
                setattr(obj, dst, body[src])
        obj.updated_at = timezone.now()
        obj.save()
    return Response(_settings_json(obj))


class TestEmailBody(serializers.Serializer):
    to = serializers.EmailField()
    provider = serializers.ChoiceField(choices=list(mailer.PROVIDERS), required=False)


@api_view(["POST"])
def test_email(request):
    """Sends a short test email through one provider (or the normal main/fallback order)."""
    body = parse(TestEmailBody, request.data)
    msg = mailer.build_message(
        to=[body["to"]],
        cc=[],
        subject="Uniterm test email",
        body="This is a test email from the Uniterm invoicing app. If you can read this, sending works.",
        attachments=[],
    )
    try:
        used = mailer.send(msg, [body["to"]], provider=body.get("provider"))
    except Exception as exc:  # noqa: BLE001
        raise ApiError(f"Not sent: {exc}", 502)
    return Response({"status": "SENT", "provider": used, "providerLabel": mailer.PROVIDERS.get(used, used)})


class ClientEmailBody(serializers.Serializer):
    toEmails = _emails()
    ccEmails = _emails()
    remindersEnabled = serializers.BooleanField(required=False)
    # statements / ageing go to vendor services, which can differ from the invoice addresses
    statementToEmails = _emails()
    statementCcEmails = _emails()


@api_view(["GET", "PUT"])
def client_email_settings(request, client_id):
    if not Client.objects.filter(id=client_id).exists():
        raise ApiError("Client not found", 404)
    obj = ClientEmailSettings.objects.filter(client_id=client_id).first()
    if request.method == "PUT":
        body = parse(ClientEmailBody, request.data)
        if obj is None:
            obj = ClientEmailSettings(client_id=client_id, to_emails=[], cc_emails=[])
        if "toEmails" in body:
            obj.to_emails = de.clean_emails(body["toEmails"])
        if "ccEmails" in body:
            obj.cc_emails = de.clean_emails(body["ccEmails"])
        if "remindersEnabled" in body:
            obj.reminders_enabled = body["remindersEnabled"]
        if "statementToEmails" in body:
            obj.statement_to_emails = de.clean_emails(body["statementToEmails"])
        if "statementCcEmails" in body:
            obj.statement_cc_emails = de.clean_emails(body["statementCcEmails"])
        obj.updated_at = timezone.now()
        obj.save()
    return Response(
        {
            "clientId": client_id,
            "toEmails": obj.to_emails if obj else [],
            "ccEmails": obj.cc_emails if obj else [],
            "remindersEnabled": obj.reminders_enabled if obj else True,
            "statementToEmails": obj.statement_to_emails if obj else [],
            "statementCcEmails": obj.statement_cc_emails if obj else [],
        }
    )


@api_view(["GET"])
def placeholders(request):
    return Response(
        {t: [{"name": k, "description": v} for k, v in items.items()] for t, items in PLACEHOLDERS.items()}
    )


# ---------------------------------------------------------------- templates


class TemplateBody(serializers.Serializer):
    clientId = serializers.IntegerField(required=False, allow_null=True)
    locationId = serializers.IntegerField(required=False, allow_null=True)  # WCC / location invoice only
    documentType = serializers.ChoiceField(choices=DOCUMENT_TYPES)
    subject = serializers.CharField()
    body = serializers.CharField()


def _template_json(t):
    data = row(t)
    data["unknownPlaceholders"] = unknown_placeholders(t.subject + "\n" + t.body, t.document_type)
    return data


@api_view(["GET", "POST"])
def templates(request):
    if request.method == "GET":
        qs = EmailTemplate.objects.order_by("document_type", "client_id")
        client_id = int_param(request.query_params.get("clientId"))
        if client_id:
            qs = qs.filter(Q(client_id=client_id) | Q(client_id__isnull=True))
        return Response([_template_json(t) for t in qs])
    body = parse(TemplateBody, request.data)
    client_id, location_id = body.get("clientId"), body.get("locationId")
    if location_id:
        if body["documentType"] not in ("WCC", "LOCATION_INVOICE"):
            raise ApiError("Only WCC and location invoice templates can be set per location.", 400)
        location = Location.objects.filter(id=location_id).first()
        if not location:
            raise ApiError("That location no longer exists. Refresh the page.", 400)
        client_id = location.client_id
    try:
        t = EmailTemplate.objects.create(
            client_id=client_id,
            location_id=location_id or None,
            document_type=body["documentType"],
            subject=body["subject"],
            body=body["body"],
        )
    except IntegrityError:
        raise ApiError("A template for this client (or location) and document already exists — edit that one instead.", 400)
    return Response(_template_json(t), status=201)


@api_view(["PUT", "DELETE"])
def template_item(request, template_id):
    t = EmailTemplate.objects.filter(id=template_id).first()
    if not t:
        raise ApiError("Not found", 404)
    if request.method == "DELETE":
        if t.client_id is None:
            raise ApiError("The default template can be edited but not deleted.", 400)
        t.delete()
        return Response(status=204)
    body = parse(TemplateBody, request.data)
    t.subject, t.body = body["subject"], body["body"]
    t.updated_at = timezone.now()
    t.save()
    return Response(_template_json(t))


# ---------------------------------------------------------------- preview / send


class PreviewBody(serializers.Serializer):
    mode = serializers.ChoiceField(choices=["client", "internal"], default="client")
    useEffectiveQuantityOnly = serializers.BooleanField(required=False, default=False)


class AttachmentBody(serializers.Serializer):
    """One PDF package the browser made and uploaded (document + its supporting files)."""
    documentId = serializers.IntegerField()
    objectPath = serializers.CharField(max_length=500)


class SendBody(PreviewBody):
    to = _emails()
    cc = _emails()
    userIds = serializers.ListField(child=serializers.CharField(), required=False)
    subject = serializers.CharField()
    body = serializers.CharField(allow_blank=True)
    markAsSent = serializers.BooleanField(required=False, default=True)
    attachments = AttachmentBody(many=True, required=False, default=list)


def _handle(request, make_bundle):
    if request.method == "GET":
        mode = request.query_params.get("mode", "client")
        if mode not in ("client", "internal"):
            raise ApiError("mode must be client or internal", 400)
        return Response(de.preview(make_bundle(False), mode))
    body = parse(SendBody, request.data)
    if body["mode"] == "client":
        from api.lib.permissions import has_role
        from api.models import EmailSettings

        es = EmailSettings.objects.filter(id=1).first()
        if es and es.approval_required and not has_role(request.user, "APPROVER"):
            raise ApiError("Client emails need approval first: use \"Send for approval\"", 403)
    if not body.get("attachments") and settings.REQUIRE_BROWSER_PDF:
        # one renderer for everything clients receive: the app's own PDF (same as Download)
        raise ApiError("The app was updated. Refresh the page, then send the email again.", 409)
    bundle = de.use_prebuilt(make_bundle(body.get("useEffectiveQuantityOnly", False)), body.get("attachments"))
    return Response(
        de.send(
            bundle,
            request.user,
            mode=body["mode"],
            to=body.get("to"),
            cc=body.get("cc"),
            user_ids=body.get("userIds"),
            subject=body["subject"],
            body=body.get("body", ""),
            mark_as_sent=body.get("markAsSent", True),
        )
    )


@api_view(["GET", "POST"])
def invoice_email(request, invoice_id):
    """GET ?mode=client|internal -> pre-filled draft. POST -> send."""
    return _handle(request, lambda _eff: de.invoice_bundle(invoice_id, request.user))


@api_view(["GET", "POST"])
def location_batch_email(request, split_batch_id):
    """All invoices generated together (e.g. the NGN + USD pair) in one email."""
    return _handle(request, lambda _eff: de.location_batch_bundle(split_batch_id, request.user))


@api_view(["GET", "POST"])
def wcc_email(request, wcc_id):
    return _handle(request, lambda eff: de.wcc_bundle(wcc_id, request.user, eff))


@api_view(["GET"])
def logs(request):
    qs = EmailLog.objects.order_by("-created_at")
    p = request.query_params
    if p.get("documentType"):
        qs = qs.filter(document_type=p["documentType"])
    doc_id = int_param(p.get("documentId"))
    if doc_id:
        qs = qs.filter(document_ids__contains=[doc_id])
    return Response([de.serialize_log(l) for l in qs[:100]])


# ---------------------------------------------------------------- "Connect my Outlook"


def _ms_status():
    from api.lib import ms_oauth

    conn = ms_oauth.connection()
    return {
        "appConfigured": ms_oauth.app_configured(),
        "redirectUri": settings.MS_REDIRECT_URI,
        "connected": conn is not None,
        "email": conn.email if conn else None,
        "displayName": conn.display_name if conn else None,
        "connectedAt": conn.connected_at.isoformat() if conn else None,
        "lastUsedAt": conn.last_used_at.isoformat() if conn and conn.last_used_at else None,
        "lastError": conn.last_error if conn else None,
    }


@api_view(["GET", "DELETE"])
def microsoft(request):
    from api.lib import ms_oauth

    if request.method == "DELETE":
        ms_oauth.disconnect()
        row = EmailSettings.objects.filter(id=1).first()
        if row:  # don't leave a provider selected that can no longer send
            changed = False
            if row.provider == "microsoft_oauth":
                row.provider, changed = "", True
            if row.fallback_provider == "microsoft_oauth":
                row.fallback_provider, changed = "", True
            if changed:
                row.save()
    return Response(_ms_status())


@api_view(["POST"])
def microsoft_connect(request):
    """Returns the Microsoft sign-in link. The browser goes there, then comes back to the callback."""
    from api.lib import ms_oauth

    if not ms_oauth.app_configured():
        raise ApiError("Outlook connection is not set up on the server yet (MS_TENANT_ID / MS_CLIENT_ID / MS_CLIENT_SECRET)", 400)
    return Response({"url": ms_oauth.connect_url(request.user.id, request.user.email)})


def _back_to_app(result: str, message: str = ""):
    from urllib.parse import urlencode

    from django.http import HttpResponseRedirect

    base = (settings.CORS_ALLOWED_ORIGINS or [""])[0].rstrip("/")
    query = urlencode({"microsoft": result, **({"message": message[:300]} if message else {})})
    return HttpResponseRedirect(f"{base}/settings/email?{query}")


@api_view(["GET"])
@permission_classes([AllowAny])
def microsoft_callback(request):
    """Microsoft sends the browser here after sign-in. Protected by the signed state."""
    from api.lib import ms_oauth
    from api.models import AppUser

    p = request.query_params
    if p.get("error"):
        text = p.get("error_description") or p.get("error")
        if "AADSTS90094" in text or "AADSTS65001" in text or "admin" in text.lower():
            text = "Your company needs an admin to approve this app. " + text
        return _back_to_app("error", text)
    user_id = ms_oauth.read_state(p.get("state", ""))
    user = AppUser.objects.filter(id=user_id).first() if user_id else None
    if not user or user.role != "ADMIN":
        return _back_to_app("error", "Sign-in link expired or not allowed. Try Connect again.")
    try:
        conn = ms_oauth.exchange_code(p.get("code", ""), user.id)
    except Exception as exc:  # noqa: BLE001
        return _back_to_app("error", str(exc))
    return _back_to_app("connected", conn.email)
