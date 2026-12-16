"""
Sends one email with attachments, through one of several providers.

Providers (pick the main one and an optional fallback in Settings -> Email;
the EMAIL_BACKEND env var is the default when none is picked):
  turbify          - SMTP with EMAIL_HOST / EMAIL_HOST_USER / EMAIL_HOST_PASSWORD
                     (Turbify: smtp.bizmail.yahoo.com:465 SSL, app password)
  microsoft_smtp   - Microsoft 365 SMTP, smtp.office365.com:587 STARTTLS,
                     MS_SMTP_USER / MS_SMTP_PASSWORD
  microsoft_graph  - Microsoft Graph API with an app registration
                     (MS_TENANT_ID / MS_CLIENT_ID / MS_CLIENT_SECRET / MS_SENDER)
  microsoft_oauth  - "Connect my Outlook": one person's mailbox, signed in once
                     (delegated Mail.Send; see api/lib/ms_oauth.py)
  ses              - Amazon SES API
  console          - prints instead of sending (local testing)
If the main provider fails and a fallback is set, the fallback is tried once.
"""
import base64
import json
import logging
import smtplib
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request
from email.message import EmailMessage
from email.utils import formatdate, getaddresses, make_msgid
from html import escape

from django.conf import settings

log = logging.getLogger(__name__)

PROVIDERS = {
    "turbify": "Turbify (SMTP)",
    "microsoft_smtp": "Microsoft 365 (SMTP password)",
    "microsoft_oauth": "My Outlook (connected account)",
    "microsoft_graph": "Microsoft 365 (company app, admin)",
    "ses": "Amazon SES",
    "console": "Console (testing only)",
}
LEGACY = {"smtp": "turbify", "graph": "microsoft_graph"}


def build_message(*, to, cc, subject, body, attachments, reply_to=None, html=None):
    msg = EmailMessage()
    msg["From"] = settings.EMAIL_FROM
    msg["To"] = ", ".join(to)
    if cc:
        msg["Cc"] = ", ".join(cc)
    if reply_to:
        msg["Reply-To"] = reply_to
    msg["Subject"] = subject
    msg["Date"] = formatdate(localtime=True)
    msg["Message-ID"] = make_msgid(domain=(settings.EMAIL_FROM.split("@")[-1].strip("> ") or None))
    msg.set_content(body)
    if html is None:  # plain text body shown as simple HTML
        html = "<div style=\"font-family:Arial,sans-serif;font-size:14px\">" + escape(body).replace("\n", "<br>") + "</div>"
    msg.add_alternative(html, subtype="html")
    for filename, content_type, data in attachments:
        maintype, _, subtype = (content_type or "application/octet-stream").partition("/")
        msg.add_attachment(data, maintype=maintype, subtype=subtype or "octet-stream", filename=filename)
    return msg


# ---------------------------------------------------------------- which provider


def configured(provider: str) -> bool:
    s = settings
    if provider == "turbify":
        return bool(s.EMAIL_HOST and s.EMAIL_HOST_USER and s.EMAIL_HOST_PASSWORD)
    if provider == "microsoft_smtp":
        return bool(s.MS_SMTP_USER and s.MS_SMTP_PASSWORD)
    if provider == "microsoft_graph":
        return bool(s.MS_TENANT_ID and s.MS_CLIENT_ID and s.MS_CLIENT_SECRET and s.MS_SENDER)
    if provider == "microsoft_oauth":
        from . import ms_oauth

        return ms_oauth.app_configured() and ms_oauth.connection() is not None
    return provider in ("ses", "console")


def default_provider() -> str:
    kind = settings.EMAIL_BACKEND_KIND
    return LEGACY.get(kind, kind)


def chosen():
    """(main, fallback) from Settings -> Email, else the env default."""
    from api.models import EmailSettings

    row = EmailSettings.objects.filter(id=1).first()
    main = (row.provider if row and row.provider else "") or default_provider()
    fallback = (row.fallback_provider if row and row.fallback_provider else "") or None
    if fallback == main:
        fallback = None
    return main, fallback


def _from_for(provider):
    if provider == "microsoft_oauth":
        from email.utils import formataddr

        from . import ms_oauth

        conn = ms_oauth.connection()
        return formataddr((conn.display_name, conn.email)) if conn and conn.display_name else (conn.email if conn else "")
    if provider in ("microsoft_smtp", "microsoft_graph"):
        return settings.MS_FROM or settings.MS_SENDER or settings.MS_SMTP_USER
    return settings.EMAIL_FROM


# ---------------------------------------------------------------- send


def send(msg: EmailMessage, recipients, provider=None) -> str:
    """Sends; returns the provider that delivered it. Raises if all tried providers fail."""
    if provider:
        _send_with(provider, msg, recipients)
        return provider
    main, fallback = chosen()
    try:
        _send_with(main, msg, recipients)
        return main
    except Exception as first:  # noqa: BLE001
        if not fallback:
            raise
        log.warning("Email via %s failed (%s); trying %s", main, first, fallback)
        try:
            _send_with(fallback, msg, recipients)
            return fallback
        except Exception as second:  # noqa: BLE001
            raise RuntimeError(f"{PROVIDERS.get(main, main)}: {first} | {PROVIDERS.get(fallback, fallback)}: {second}")


def _send_with(provider, msg, recipients):
    if provider not in PROVIDERS:
        raise RuntimeError(f"Unknown email provider '{provider}'")
    if not configured(provider):
        raise RuntimeError(f"{PROVIDERS[provider]} is not set up on the server")
    del msg["From"]
    msg["From"] = _from_for(provider)
    if provider == "console":
        log.info("EMAIL (console) to=%s subject=%s\n%s", recipients, msg["Subject"], msg.get_body())
    elif provider == "ses":
        import boto3

        boto3.client("sesv2", region_name=settings.SES_REGION).send_email(
            FromEmailAddress=msg["From"],
            Destination={"ToAddresses": list(recipients)},
            Content={"Raw": {"Data": msg.as_bytes()}},
        )
    elif provider == "turbify":
        _smtp(msg, recipients, settings.EMAIL_HOST, settings.EMAIL_PORT, settings.EMAIL_USE_SSL,
              settings.EMAIL_USE_TLS, settings.EMAIL_HOST_USER, settings.EMAIL_HOST_PASSWORD)
    elif provider == "microsoft_smtp":
        _smtp(msg, recipients, settings.MS_SMTP_HOST, settings.MS_SMTP_PORT, settings.MS_SMTP_PORT == 465,
              settings.MS_SMTP_PORT != 465, settings.MS_SMTP_USER, settings.MS_SMTP_PASSWORD)
    elif provider == "microsoft_graph":
        _graph(msg, _graph_token(), f"{GRAPH}/users/{urllib.parse.quote(settings.MS_SENDER)}")
    elif provider == "microsoft_oauth":
        from . import ms_oauth

        _graph(msg, ms_oauth.access_token(), f"{GRAPH}/me")


def _smtp(msg, recipients, host, port, use_ssl, use_tls, user, password):
    context = ssl.create_default_context()
    if use_ssl:
        server = smtplib.SMTP_SSL(host, port, timeout=settings.EMAIL_TIMEOUT, context=context)
    else:
        server = smtplib.SMTP(host, port, timeout=settings.EMAIL_TIMEOUT)
    try:
        if use_tls and not use_ssl:
            server.starttls(context=context)
        if user:
            server.login(user, password)
        server.send_message(msg, to_addrs=list(recipients))
    finally:
        try:
            server.quit()
        except Exception:  # noqa: BLE001
            pass


# ---------------------------------------------------------------- Microsoft Graph

GRAPH = "https://graph.microsoft.com/v1.0"
SMALL = 3 * 1024 * 1024  # attachments above this go through an upload session
CHUNK = 3 * 1024 * 1024
_token = {"value": None, "expires": 0.0}


def _http(method, url, data=None, headers=None, timeout=60):
    req = urllib.request.Request(url, data=data, method=method, headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
            return resp.status, (json.loads(raw) if raw and raw[:1] in (b"{", b"[") else None)
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")
        try:
            detail = json.loads(detail).get("error", {}).get("message") or detail
        except Exception:  # noqa: BLE001
            pass
        raise RuntimeError(f"Microsoft Graph {exc.code}: {detail[:300]}")


def _graph_token():
    if _token["value"] and _token["expires"] - 120 > time.time():
        return _token["value"]
    body = urllib.parse.urlencode(
        {
            "client_id": settings.MS_CLIENT_ID,
            "client_secret": settings.MS_CLIENT_SECRET,
            "scope": "https://graph.microsoft.com/.default",
            "grant_type": "client_credentials",
        }
    ).encode()
    _, data = _http(
        "POST",
        f"https://login.microsoftonline.com/{settings.MS_TENANT_ID}/oauth2/v2.0/token",
        body,
        {"Content-Type": "application/x-www-form-urlencoded"},
    )
    _token["value"], _token["expires"] = data["access_token"], time.time() + int(data.get("expires_in", 3600))
    return _token["value"]


def _recipients(header_value):
    return [{"emailAddress": {"address": a}} for _, a in getaddresses([header_value or ""]) if a]


SENDMAIL_LIMIT = 3_900_000  # Graph rejects request bodies over 4 MB


def _graph(msg: EmailMessage, token: str, mailbox_url: str):
    """
    Normal case: one sendMail call (needs only Mail.Send), attachments inline.
    That works while the whole request stays under 4 MB (about 2.8 MB of files).
    Bigger emails need a draft + upload sessions, which Microsoft only allows
    with Mail.ReadWrite (MS_GRAPH_LARGE_FILES=true, after admin approval and a
    Reconnect). Otherwise a big email raises, and the fallback provider is tried.
    """
    auth = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    html = msg.get_body(preferencelist=("html", "plain"))
    message = {
        "subject": str(msg["Subject"] or ""),
        "body": {
            "contentType": "HTML" if html.get_content_subtype() == "html" else "Text",
            "content": html.get_content(),
        },
        "toRecipients": _recipients(msg["To"]),
        "ccRecipients": _recipients(msg["Cc"]),
    }
    if msg["Reply-To"]:
        message["replyTo"] = _recipients(msg["Reply-To"])
    files = [
        (part.get_filename() or "attachment", part.get_content_type(), part.get_payload(decode=True) or b"")
        for part in msg.iter_attachments()
    ]

    inline = dict(message, attachments=[
        {
            "@odata.type": "#microsoft.graph.fileAttachment",
            "name": name,
            "contentType": ctype,
            "contentBytes": base64.b64encode(data).decode(),
        }
        for name, ctype, data in files
    ])
    payload = json.dumps({"message": inline, "saveToSentItems": True}).encode()
    if len(payload) <= SENDMAIL_LIMIT:
        _http("POST", f"{mailbox_url}/sendMail", payload, auth)
        return

    mb = sum(len(d) for _, _, d in files) / 1024 / 1024
    if not settings.MS_GRAPH_LARGE_FILES:
        raise RuntimeError(
            f"Attachments ({mb:.1f} MB) are too big for Outlook (about 2.8 MB max). Shrink the files, "
            "or set a fallback provider (e.g. Turbify) in Settings -> Email."
        )

    # Large: draft -> attachments (big ones in chunks) -> send. Needs Mail.ReadWrite.
    try:
        _, created = _http("POST", f"{mailbox_url}/messages", json.dumps(message).encode(), auth)
    except RuntimeError as exc:
        if "Graph 403" in str(exc) or "Graph 401" in str(exc) or "denied" in str(exc).lower():
            raise RuntimeError(
                f"Attachments ({mb:.1f} MB) need the Mail.ReadWrite permission. It is added in Azure, but this "
                "Outlook connection was made before it. Go to Settings -> Email, click Reconnect, and accept the "
                "new permission."
            ) from exc
        raise
    base = f"{mailbox_url}/messages/{urllib.parse.quote(created['id'], safe='')}"
    for name, ctype, data in files:
        if len(data) <= SMALL:
            _http("POST", f"{base}/attachments", json.dumps({
                "@odata.type": "#microsoft.graph.fileAttachment",
                "name": name,
                "contentType": ctype,
                "contentBytes": base64.b64encode(data).decode(),
            }).encode(), auth)
            continue
        _, session = _http("POST", f"{base}/attachments/createUploadSession", json.dumps({
            "AttachmentItem": {"attachmentType": "file", "name": name, "size": len(data), "contentType": ctype}
        }).encode(), auth)
        upload_url = session["uploadUrl"]  # pre-signed: no Authorization header
        for start in range(0, len(data), CHUNK):
            chunk = data[start:start + CHUNK]
            _http("PUT", upload_url, chunk, {
                "Content-Type": "application/octet-stream",
                "Content-Length": str(len(chunk)),
                "Content-Range": f"bytes {start}-{start + len(chunk) - 1}/{len(data)}",
            }, timeout=120)
    _http("POST", f"{base}/send", b"", {"Authorization": f"Bearer {token}", "Content-Length": "0"})
