"""
"Connect my Outlook": delegated Microsoft sign-in for ONE mailbox.

The person signs in once and approves "send mail as you". The app keeps an
encrypted refresh token and can only send as that person (delegated
Mail.Send), never as anyone else in the company.

Flow: connect_url() -> Microsoft sign-in -> /api/email/microsoft/callback
-> exchange_code() saves the connection -> access_token() when sending.
"""
import base64
import hashlib
import hmac
import secrets
import time
import urllib.parse

from cryptography.fernet import Fernet, InvalidToken
from django.conf import settings
from django.utils import timezone

SCOPES = "offline_access openid email profile https://graph.microsoft.com/User.Read https://graph.microsoft.com/Mail.Send"
# Mail.ReadWrite lets big emails go as draft + chunked upload (over ~2.8 MB of files).
# Only asked for when MS_GRAPH_LARGE_FILES=true: in many companies it needs admin approval.
if settings.MS_GRAPH_LARGE_FILES:
    SCOPES += " https://graph.microsoft.com/Mail.ReadWrite"
# Refreshing with .default returns whatever the user actually consented to, so an
# older connection (Mail.Send only) keeps working until it is reconnected.
REFRESH_SCOPES = "offline_access https://graph.microsoft.com/.default"
STATE_TTL = 15 * 60
_cache = {"token": None, "expires": 0.0}


def app_configured() -> bool:
    return bool(settings.MS_TENANT_ID and settings.MS_CLIENT_ID and settings.MS_CLIENT_SECRET and settings.MS_REDIRECT_URI)


def _authority():
    return f"https://login.microsoftonline.com/{settings.MS_TENANT_ID}/oauth2/v2.0"


def _fernet():
    key = hashlib.sha256(b"uniterm-ms-oauth:" + settings.AUTH_SECRET.encode()).digest()
    return Fernet(base64.urlsafe_b64encode(key))


def encrypt(value: str) -> str:
    return _fernet().encrypt(value.encode()).decode()


def decrypt(value: str) -> str:
    try:
        return _fernet().decrypt(value.encode()).decode()
    except InvalidToken:
        raise RuntimeError("Saved Microsoft sign-in can't be read (AUTH_SECRET changed?). Connect Outlook again.")


# ---------------------------------------------------------------- state (anti-forgery)
# Own prefix so it can never be confused with the MFA challenge token.


def _sign(payload: str) -> str:
    return hmac.new(settings.AUTH_SECRET.encode(), f"ms-oauth-state:{payload}".encode(), hashlib.sha256).hexdigest()


def make_state(user_id: str) -> str:
    payload = f"{user_id}.{int(time.time()) + STATE_TTL}.{secrets.token_hex(8)}"
    return base64.urlsafe_b64encode(f"{payload}.{_sign(payload)}".encode()).decode().rstrip("=")


def read_state(state: str):
    try:
        raw = base64.urlsafe_b64decode((state + "=" * (-len(state) % 4)).encode()).decode()
        user_id, expires, nonce, sig = raw.split(".")
        payload = f"{user_id}.{expires}.{nonce}"
        if not hmac.compare_digest(sig, _sign(payload)) or time.time() > int(expires):
            return None
        return user_id
    except Exception:  # noqa: BLE001
        return None


# ---------------------------------------------------------------- tokens


def connect_url(user_id: str, login_hint: str | None = None) -> str:
    params = {
        "client_id": settings.MS_CLIENT_ID,
        "response_type": "code",
        "redirect_uri": settings.MS_REDIRECT_URI,
        "response_mode": "query",
        "scope": SCOPES,
        "state": make_state(user_id),
        "prompt": "select_account",
    }
    if login_hint:
        params["login_hint"] = login_hint
    return f"{_authority()}/authorize?{urllib.parse.urlencode(params)}"


def _token_request(fields: dict) -> dict:
    from .mailer import _http

    body = urllib.parse.urlencode(
        {
            "client_id": settings.MS_CLIENT_ID,
            "client_secret": settings.MS_CLIENT_SECRET,
            "scope": REFRESH_SCOPES if fields.get("grant_type") == "refresh_token" else SCOPES,
            **fields,
        }
    ).encode()
    _, data = _http("POST", f"{_authority()}/token", body, {"Content-Type": "application/x-www-form-urlencoded"})
    return data


def exchange_code(code: str, user_id: str):
    """Called by the callback. Saves the connection and returns it."""
    from api.models import MicrosoftConnection

    from .mailer import GRAPH, _http

    data = _token_request(
        {"grant_type": "authorization_code", "code": code, "redirect_uri": settings.MS_REDIRECT_URI}
    )
    if not data.get("refresh_token"):
        raise RuntimeError("Microsoft did not return a refresh token (offline_access missing?)")
    _, me = _http("GET", f"{GRAPH}/me?$select=mail,userPrincipalName,displayName", None,
                  {"Authorization": f"Bearer {data['access_token']}"})
    email = (me or {}).get("mail") or (me or {}).get("userPrincipalName") or ""
    conn, _ = MicrosoftConnection.objects.update_or_create(
        id=1,
        defaults={
            "email": email,
            "display_name": (me or {}).get("displayName") or "",
            "refresh_token_enc": encrypt(data["refresh_token"]),
            "connected_by_user_id": user_id,
            "connected_at": timezone.now(),
            "last_error": None,
        },
    )
    _cache["token"], _cache["expires"] = data["access_token"], time.time() + int(data.get("expires_in", 3600))
    return conn


def connection():
    from api.models import MicrosoftConnection

    return MicrosoftConnection.objects.filter(id=1).first()


def access_token() -> str:
    """A fresh access token for the connected mailbox (refreshes and rotates the saved token)."""
    if _cache["token"] and _cache["expires"] - 120 > time.time():
        return _cache["token"]
    conn = connection()
    if not conn:
        raise RuntimeError("No Outlook account connected. Settings -> Email -> Connect my Outlook.")
    try:
        data = _token_request({"grant_type": "refresh_token", "refresh_token": decrypt(conn.refresh_token_enc)})
    except Exception as exc:  # noqa: BLE001
        conn.last_error = f"{exc}"[:1000]
        conn.save(update_fields=["last_error"])
        raise RuntimeError(f"Outlook sign-in expired or was removed. Connect Outlook again. ({exc})")
    if data.get("refresh_token"):
        conn.refresh_token_enc = encrypt(data["refresh_token"])
    conn.last_used_at = timezone.now()
    conn.last_error = None
    conn.save(update_fields=["refresh_token_enc", "last_used_at", "last_error"])
    _cache["token"], _cache["expires"] = data["access_token"], time.time() + int(data.get("expires_in", 3600))
    return _cache["token"]


def disconnect():
    from api.models import MicrosoftConnection

    MicrosoftConnection.objects.filter(id=1).delete()
    _cache["token"], _cache["expires"] = None, 0.0
