"""
Sends one email with attachments.

EMAIL_BACKEND=smtp    (default) - e.g. Turbify: smtp.bizmail.yahoo.com:465 SSL,
                       user = full mailbox address, password = an app password.
EMAIL_BACKEND=ses     - Amazon SES API (needs a verified domain).
EMAIL_BACKEND=console - prints instead of sending (local testing).
"""
import logging
import smtplib
import ssl
from email.message import EmailMessage
from email.utils import formatdate, make_msgid
from html import escape

from django.conf import settings

log = logging.getLogger(__name__)


def build_message(*, to, cc, subject, body, attachments, reply_to=None):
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
    html = "<div style=\"font-family:Arial,sans-serif;font-size:14px\">" + escape(body).replace("\n", "<br>") + "</div>"
    msg.add_alternative(html, subtype="html")
    for filename, content_type, data in attachments:
        maintype, _, subtype = (content_type or "application/octet-stream").partition("/")
        msg.add_attachment(data, maintype=maintype, subtype=subtype or "octet-stream", filename=filename)
    return msg


def send(msg: EmailMessage, recipients):
    kind = settings.EMAIL_BACKEND_KIND
    if kind == "console":
        log.info("EMAIL (console backend) to=%s subject=%s\n%s", recipients, msg["Subject"], msg.get_body())
        return
    if kind == "ses":
        import boto3

        boto3.client("sesv2", region_name=settings.SES_REGION).send_email(
            FromEmailAddress=settings.EMAIL_FROM,
            Destination={"ToAddresses": list(recipients)},
            Content={"Raw": {"Data": msg.as_bytes()}},
        )
        return
    context = ssl.create_default_context()
    if settings.EMAIL_USE_SSL:
        server = smtplib.SMTP_SSL(settings.EMAIL_HOST, settings.EMAIL_PORT, timeout=settings.EMAIL_TIMEOUT, context=context)
    else:
        server = smtplib.SMTP(settings.EMAIL_HOST, settings.EMAIL_PORT, timeout=settings.EMAIL_TIMEOUT)
    try:
        if settings.EMAIL_USE_TLS and not settings.EMAIL_USE_SSL:
            server.starttls(context=context)
        if settings.EMAIL_HOST_USER:
            server.login(settings.EMAIL_HOST_USER, settings.EMAIL_HOST_PASSWORD)
        server.send_message(msg, to_addrs=list(recipients))
    finally:
        try:
            server.quit()
        except Exception:  # noqa: BLE001
            pass
