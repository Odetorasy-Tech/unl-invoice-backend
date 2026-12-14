"""NEW: email settings, per-client templates and sending documents by email."""
from django.db import IntegrityError
from django.db.models import Q
from django.utils import timezone
from rest_framework import serializers
from rest_framework.decorators import api_view
from rest_framework.response import Response

from api.lib import document_email as de
from api.lib.errors import ApiError
from api.lib.rows import row
from api.lib.templating import PLACEHOLDERS, unknown_placeholders
from api.lib.validate import int_param, parse
from api.models import DOCUMENT_TYPES, Client, ClientEmailSettings, EmailLog, EmailSettings, EmailTemplate


def _emails():
    return serializers.ListField(child=serializers.CharField(allow_blank=True), required=False)


# ---------------------------------------------------------------- settings


class GeneralSettingsBody(serializers.Serializer):
    generalCc = _emails()
    replyTo = serializers.CharField(required=False, allow_null=True, allow_blank=True)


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
        obj.updated_at = timezone.now()
        obj.save()
    return Response({"generalCc": obj.general_cc or [], "replyTo": obj.reply_to})


class ClientEmailBody(serializers.Serializer):
    toEmails = _emails()
    ccEmails = _emails()
    remindersEnabled = serializers.BooleanField(required=False)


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
        obj.updated_at = timezone.now()
        obj.save()
    return Response(
        {
            "clientId": client_id,
            "toEmails": obj.to_emails if obj else [],
            "ccEmails": obj.cc_emails if obj else [],
            "remindersEnabled": obj.reminders_enabled if obj else True,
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
    try:
        t = EmailTemplate.objects.create(
            client_id=body.get("clientId"),
            document_type=body["documentType"],
            subject=body["subject"],
            body=body["body"],
        )
    except IntegrityError:
        raise ApiError("A template for this client and document type already exists — edit that one instead.", 400)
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


class SendBody(PreviewBody):
    to = _emails()
    cc = _emails()
    userIds = serializers.ListField(child=serializers.CharField(), required=False)
    subject = serializers.CharField()
    body = serializers.CharField(allow_blank=True)
    markAsSent = serializers.BooleanField(required=False, default=True)


def _handle(request, make_bundle):
    if request.method == "GET":
        mode = request.query_params.get("mode", "client")
        if mode not in ("client", "internal"):
            raise ApiError("mode must be client or internal", 400)
        return Response(de.preview(make_bundle(False), mode))
    body = parse(SendBody, request.data)
    bundle = make_bundle(body.get("useEffectiveQuantityOnly", False))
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
