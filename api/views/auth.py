"""Auth endpoints - same paths, bodies and responses as the Express app."""
from django.utils import timezone
from rest_framework import serializers
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import AllowAny
from rest_framework.response import Response

from api.lib import challenge, sessions, storage, throttle, totp
from api.lib.errors import ApiError
from api.lib.passwords import hash_password, needs_rehash, verify_password
from api.lib.serial import iso
from api.lib.users import safe_user
from api.models import AppUser, Session


# a real Argon2 hash of a random value: lets unknown emails take as long as real ones (no hint)
DUMMY_HASH = hash_password("unused-" + __name__)


def _user_or_none(**filters):
    return AppUser.objects.filter(**filters).first()


def _save(user, **fields):
    for k, v in fields.items():
        setattr(user, k, v)
    user.updated_at = timezone.now()
    user.save(update_fields=[*fields.keys(), "updated_at"])


def _check_mfa_code(user, code):
    """TOTP first, then a one-time backup code (removed once used)."""
    if user.mfa_secret and totp.verify_code(user.mfa_secret, code):
        return True
    codes = user.mfa_backup_codes if isinstance(user.mfa_backup_codes, list) else []
    if codes:
        ok, remaining = totp.redeem_backup_code(code, codes)
        if ok:
            _save(user, mfa_backup_codes=remaining)
            return True
    return False


def _login_response(request, user, extra=None):
    raw, expires_at = sessions.create_session(user, request)
    # the token goes only in the HttpOnly cookie: page scripts can never read it
    resp = Response({"status": "ok", "user": safe_user(user), **(extra or {})})
    sessions.set_cookie(resp, raw, expires_at)
    return resp


# ---------------------------------------------------------------- login


class LoginBody(serializers.Serializer):
    email = serializers.EmailField()
    password = serializers.CharField(min_length=1, trim_whitespace=False)


@api_view(["POST"])
@permission_classes([AllowAny])
def login(request):
    s = LoginBody(data=request.data)
    if not s.is_valid():
        raise ApiError("Email and password are required", 400)
    email, password = s.validated_data["email"], s.validated_data["password"]

    ip = sessions.client_ip(request)
    throttle.check("login-email", email)
    throttle.check("login-ip", ip)
    user = _user_or_none(email=email.lower())
    # unknown email: still run a hash check, so the answer takes as long as for a real account
    ok = verify_password(password, user.password_hash if user else DUMMY_HASH)
    if not user or not ok:
        throttle.fail("login-email", email)
        throttle.fail("login-ip", ip)
        raise ApiError("Invalid email or password", 401)
    throttle.clear("login-email", email)

    # Upgrade old Node scrypt hashes to Argon2 now that we know the password.
    if needs_rehash(user.password_hash):
        _save(user, password_hash=hash_password(password))

    sessions.prune_expired()
    token = challenge.create_challenge(user.id)
    if not user.mfa_enabled or not user.mfa_secret:
        return Response({"status": "mfa_setup_required", "challengeToken": token})
    return Response({"status": "mfa_required", "challengeToken": token})


class ChallengeCodeBody(serializers.Serializer):
    challengeToken = serializers.CharField(min_length=1)
    code = serializers.CharField(min_length=1)


@api_view(["POST"])
@permission_classes([AllowAny])
def login_mfa(request):
    s = ChallengeCodeBody(data=request.data)
    if not s.is_valid():
        raise ApiError("challengeToken and code are required", 400)
    user_id = challenge.verify_challenge(s.validated_data["challengeToken"])
    if not user_id:
        raise ApiError("This login attempt has expired — please log in again", 401)
    user = _user_or_none(id=user_id)
    if not user or not user.mfa_enabled or not user.mfa_secret:
        raise ApiError("Invalid login attempt", 401)
    throttle.check("mfa-user", user.id)
    if not _check_mfa_code(user, s.validated_data["code"]):
        throttle.fail("mfa-user", user.id)
        raise ApiError("Invalid code", 401)
    throttle.clear("mfa-user", user.id)
    return _login_response(request, user)


class ChallengeBody(serializers.Serializer):
    challengeToken = serializers.CharField(min_length=1)


@api_view(["POST"])
@permission_classes([AllowAny])
def mfa_setup(request):
    s = ChallengeBody(data=request.data)
    if not s.is_valid():
        raise ApiError("challengeToken is required", 400)
    user_id = challenge.verify_challenge(s.validated_data["challengeToken"])
    if not user_id:
        raise ApiError("Session expired — please log in again", 401)
    user = _user_or_none(id=user_id)
    if not user:
        raise ApiError("User not found", 404)
    if user.mfa_enabled and user.mfa_secret:
        raise ApiError("MFA is already enabled. Please enter your MFA code.", 400)

    secret = totp.generate_secret()
    _save(user, mfa_secret=secret)
    uri = totp.otpauth_uri(user.email, secret)
    return Response({"secret": secret, "otpauthUri": uri, "qrCodeDataUrl": totp.qr_data_url(uri)})


@api_view(["POST"])
@permission_classes([AllowAny])
def mfa_enable(request):
    s = ChallengeCodeBody(data=request.data)
    if not s.is_valid():
        raise ApiError("challengeToken and code are required", 400)
    user_id = challenge.verify_challenge(s.validated_data["challengeToken"])
    if not user_id:
        raise ApiError("Session expired — please log in again", 401)
    user = _user_or_none(id=user_id)
    if not user:
        raise ApiError("User not found", 404)
    if user.mfa_enabled:
        raise ApiError("MFA is already enabled. Please log in using your MFA code.", 400)
    if not user.mfa_secret:
        raise ApiError("Call /auth/mfa/setup first", 400)
    throttle.check("mfa-user", user.id)
    if not totp.verify_code(user.mfa_secret, s.validated_data["code"]):
        throttle.fail("mfa-user", user.id)
        raise ApiError("Invalid code", 401)
    throttle.clear("mfa-user", user.id)

    plain, hashed = totp.generate_backup_codes()
    _save(user, mfa_enabled=True, mfa_backup_codes=hashed)
    return _login_response(request, user, {"backupCodes": plain})


# ---------------------------------------------------------------- session info


@api_view(["GET"])
@permission_classes([AllowAny])
def me(request):
    user = request.user if isinstance(request.user, AppUser) else None
    return Response({"user": safe_user(user) if user else None})


@api_view(["POST"])
def logout(request):
    raw = sessions.raw_token_from(request)
    if raw:
        Session.objects.filter(token=sessions.hash_token(raw)).delete()
    resp = Response({"success": True})
    sessions.clear_cookie(resp)
    return resp


@api_view(["GET"])
def list_users(request):
    rows = [
        {"id": u.id, "email": u.email, "firstName": u.first_name, "lastName": u.last_name, "position": u.position,
         "role": u.role}
        for u in AppUser.objects.only("id", "email", "first_name", "last_name", "position", "role")
    ]
    rows.sort(key=lambda r: f"{r['firstName'] or ''} {r['lastName'] or ''}".strip().lower())
    return Response(rows)


@api_view(["GET"])
def list_sessions(request):
    current = request.auth.id if request.auth else None
    return Response(
        [
            {
                "id": s.id,
                "userAgent": s.user_agent,
                "ipAddress": s.ip_address,
                "expiresAt": iso(s.expires_at),
                "isCurrent": s.id == current,
            }
            for s in Session.objects.filter(user_id=request.user.id)
        ]
    )


@api_view(["DELETE"])
def delete_session(request, session_id):
    deleted, _ = Session.objects.filter(id=session_id, user_id=request.user.id).delete()
    if not deleted:
        raise ApiError("Session not found", 404)
    return Response({"success": True})


# ---------------------------------------------------------------- passwords


class ChangePasswordBody(serializers.Serializer):
    currentPassword = serializers.CharField(min_length=1, trim_whitespace=False)
    newPassword = serializers.CharField(
        min_length=8,
        trim_whitespace=False,
        error_messages={"min_length": "New password must be at least 8 characters"},
    )


def _first_error(s, fallback):
    for errs in s.errors.values():
        if errs:
            return str(errs[0])
    return fallback


@api_view(["POST"])
def change_password(request):
    s = ChangePasswordBody(data=request.data)
    if not s.is_valid():
        raise ApiError(_first_error(s, "Invalid request"), 400)
    user = _user_or_none(id=request.user.id)
    if not user or not verify_password(s.validated_data["currentPassword"], user.password_hash):
        raise ApiError("Current password is incorrect", 401)
    _save(user, password_hash=hash_password(s.validated_data["newPassword"]))
    return Response({"success": True})


def _invalidate_other_sessions(user_id, current_session):
    if current_session is None:
        return
    Session.objects.filter(user_id=user_id).exclude(id=current_session.id).delete()


@api_view(["POST"])
def settings_change_password(request):
    s = ChangePasswordBody(data=request.data)
    if not s.is_valid():
        raise ApiError(_first_error(s, "Invalid password"), 400)
    user = _user_or_none(id=request.user.id)
    if not user or not user.password_hash:
        raise ApiError("User not found", 404)
    if not verify_password(s.validated_data["currentPassword"], user.password_hash):
        raise ApiError("Current password is incorrect", 401)
    if s.validated_data["currentPassword"] == s.validated_data["newPassword"]:
        raise ApiError("New password must be different from your current password", 400)
    _save(user, password_hash=hash_password(s.validated_data["newPassword"]))
    _invalidate_other_sessions(user.id, request.auth)
    return Response({"success": True})


class ResetPasswordBody(serializers.Serializer):
    newPassword = serializers.CharField(
        min_length=8,
        trim_whitespace=False,
        error_messages={"min_length": "New password must be at least 8 characters"},
    )
    mfaCode = serializers.CharField(min_length=1, error_messages={"blank": "MFA code is required"})


@api_view(["POST"])
def settings_reset_password(request):
    s = ResetPasswordBody(data=request.data)
    if not s.is_valid():
        raise ApiError(_first_error(s, "Invalid reset request"), 400)
    user = _user_or_none(id=request.user.id)
    if not user:
        raise ApiError("User not found", 404)
    if not user.mfa_enabled or not user.mfa_secret:
        raise ApiError("MFA must be enabled before you can use password reset", 400)
    throttle.check("mfa-user", user.id)
    if not _check_mfa_code(user, s.validated_data["mfaCode"]):
        throttle.fail("mfa-user", user.id)
        raise ApiError("Invalid MFA code", 401)
    _save(user, password_hash=hash_password(s.validated_data["newPassword"]))
    _invalidate_other_sessions(user.id, request.auth)
    return Response({"success": True})


# ---------------------------------------------------------------- profile


class ProfileBody(serializers.Serializer):
    firstName = serializers.CharField(max_length=100, error_messages={"blank": "First name is required"})
    lastName = serializers.CharField(max_length=100, error_messages={"blank": "Last name is required"})
    profileImageUrl = serializers.CharField(max_length=2000, required=False, allow_null=True, allow_blank=True)
    signature = serializers.CharField(max_length=2000, required=False, allow_null=True, allow_blank=True)
    position = serializers.CharField(max_length=100, required=False, allow_null=True, allow_blank=True)


@api_view(["PATCH"])
def update_profile(request):
    s = ProfileBody(data=request.data)
    if not s.is_valid():
        raise ApiError(_first_error(s, "Invalid profile data"), 400)
    d = s.validated_data
    user = _user_or_none(id=request.user.id)
    if not user:
        raise ApiError("User not found", 404)
    fields = {"first_name": d["firstName"], "last_name": d["lastName"]}
    for src, dst in [("profileImageUrl", "profile_image_url"), ("signature", "signature"), ("position", "position")]:
        if src in d:
            fields[dst] = d[src]
    _save(user, **fields)
    return Response({"success": True, "user": safe_user(user)})


class ImageUploadBody(serializers.Serializer):
    name = serializers.CharField(min_length=1, max_length=255)
    size = serializers.IntegerField(min_value=1, max_value=5 * 1024 * 1024)
    contentType = serializers.ChoiceField(choices=["image/jpeg", "image/png", "image/webp"])


def _image_upload(request, folder, label):
    s = ImageUploadBody(data=request.data)
    if not s.is_valid():
        raise ApiError(f"Invalid {label}. Use JPG, PNG or WebP up to 5 MB.", 400)
    ct = s.validated_data["contentType"]
    ext = "png" if ct == "image/png" else "webp" if ct == "image/webp" else "jpg"
    object_path = f"{folder}/{request.user.id}/{int(timezone.now().timestamp() * 1000)}.{ext}"
    return Response(
        {
            "uploadURL": storage.presigned_put(storage.public_key(object_path), ct),
            "objectPath": object_path,
            "publicUrl": storage.public_url(object_path),
        }
    )


@api_view(["POST"])
def profile_image_request_url(request):
    return _image_upload(request, "profile-images", "profile image")


@api_view(["POST"])
def signature_request_url(request):
    return _image_upload(request, "signatures", "signature")
