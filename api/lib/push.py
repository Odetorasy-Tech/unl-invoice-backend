"""Push notifications (Web Push) to phones and computers that turned them on.

Keys: VAPID_PUBLIC_KEY / VAPID_PRIVATE_KEY from the environment if set; otherwise a key pair is
made once and kept in push_keys with the private key encrypted. VAPID_SUBJECT (a mailto: or https:
address the push services can contact) defaults to the app's own address.

Sending runs in a small background pool so a slow push service never slows a request.
"""
import base64
import json
import logging
from concurrent.futures import ThreadPoolExecutor

from django.conf import settings
from django.db import close_old_connections
from django.utils import timezone

from api.lib import crypto

log = logging.getLogger(__name__)

# event name -> what the person sees in "My profile > Notifications"
EVENTS = {
    "approval_request": "Someone asks you to approve an email to a client",
    "approval_result": "Your email to a client was approved or not approved",
    "task_done": "A long task you started has finished (SAP sends, bulk emails, big downloads)",
    "daily_digest": "Daily summary (turned on under Daily digest below)",
}

# shown as checkboxes; the daily digest has its own switch (api/views/push.py digest)
CHOOSABLE = [k for k in EVENTS if k != "daily_digest"]

_pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="push")
_PURPOSE = "vapid"


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def _make_keys() -> tuple[str, str]:
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec

    key = ec.generate_private_key(ec.SECP256R1())
    private_raw = key.private_numbers().private_value.to_bytes(32, "big")
    public_raw = key.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    return _b64(public_raw), _b64(private_raw)


def keys() -> tuple[str, str]:
    """(public, private) VAPID keys, base64url."""
    pub = getattr(settings, "VAPID_PUBLIC_KEY", "") or ""
    priv = getattr(settings, "VAPID_PRIVATE_KEY", "") or ""
    if pub and priv:
        return pub, priv
    from api.models import PushKeys

    row = PushKeys.objects.order_by("id").first()
    if not row:
        pub, priv = _make_keys()
        row = PushKeys.objects.create(public_key=pub, private_key_encrypted=crypto.encrypt(priv, _PURPOSE))
        # two servers starting at once: keep the first row only
        first = PushKeys.objects.order_by("id").first()
        if first.id != row.id:
            row.delete()
            row = first
    return row.public_key, crypto.decrypt(row.private_key_encrypted, _PURPOSE)


def _subject() -> str:
    subject = getattr(settings, "VAPID_SUBJECT", "") or ""
    if subject:
        return subject
    origin = (getattr(settings, "CORS_ALLOWED_ORIGINS", None) or [""])[0].rstrip("/")
    return origin if origin.startswith("https://") else "mailto:notifications@invalid.example"


def notify(user_ids, event: str, title: str, body: str, url: str = "/", tag: str = "") -> None:
    """Send to every device of these users that has not muted this event. Never raises."""
    ids = sorted({u for u in (user_ids or []) if u})
    if not ids or event not in EVENTS:
        return
    payload = json.dumps({"title": title[:120], "body": body[:300], "url": url or "/", "tag": tag or event})
    try:
        _pool.submit(_send_all, ids, event, payload)
    except RuntimeError:  # pool shut down (server stopping)
        pass


def _send_all(user_ids, event, payload):
    close_old_connections()
    try:
        from api.models import PushSubscription

        subs = [s for s in PushSubscription.objects.filter(user_id__in=user_ids) if event not in (s.muted or [])]
        for s in subs:
            send_one(s, payload)
    except Exception:  # noqa: BLE001
        log.exception("Push notification not sent")
    finally:
        close_old_connections()


def send_one(sub, payload: str) -> bool:
    """True if the push service took it. Removes devices the push service says are gone."""
    from pywebpush import WebPushException, webpush

    _, private = keys()
    try:
        webpush(
            subscription_info={"endpoint": sub.endpoint, "keys": {"p256dh": sub.p256dh, "auth": sub.auth}},
            data=payload,
            vapid_private_key=private,
            vapid_claims={"sub": _subject()},
            ttl=24 * 3600,
            timeout=10,
        )
    except WebPushException as exc:
        status = getattr(exc.response, "status_code", None)
        if status in (404, 410):  # unsubscribed or expired
            sub.delete()
        else:
            log.warning("Push to %s failed: %s", sub.device or sub.id, exc)
        return False
    except Exception as exc:  # noqa: BLE001
        log.warning("Push to %s failed: %s", sub.device or sub.id, exc)
        return False
    type(sub).objects.filter(id=sub.id).update(last_sent_at=timezone.now())
    return True
