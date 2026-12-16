"""NEW (admin): user accounts and roles, and the audit log."""
import secrets
import string

from django.utils import timezone
from rest_framework import serializers
from rest_framework.decorators import api_view
from rest_framework.response import Response

from api.lib.errors import ApiError
from api.lib.passwords import hash_password
from api.lib.serial import iso
from api.lib.users import safe_user
from api.lib.validate import int_param, parse
from api.models import ROLES, AppUser, AuditLog, Session


def _temp_password():
    alphabet = string.ascii_letters + string.digits
    return "".join(secrets.choice(alphabet) for _ in range(14))


class CreateUserBody(serializers.Serializer):
    email = serializers.EmailField()
    firstName = serializers.CharField(max_length=100)
    lastName = serializers.CharField(max_length=100)
    position = serializers.CharField(max_length=100, required=False, allow_blank=True, allow_null=True)
    role = serializers.ChoiceField(choices=ROLES, default="PREPARER")


class UpdateUserBody(serializers.Serializer):
    role = serializers.ChoiceField(choices=ROLES, required=False)
    firstName = serializers.CharField(max_length=100, required=False)
    lastName = serializers.CharField(max_length=100, required=False)
    position = serializers.CharField(max_length=100, required=False, allow_blank=True, allow_null=True)


def _admins_left_without(user_id):
    return AppUser.objects.filter(role="ADMIN").exclude(id=user_id).count()


@api_view(["GET", "POST"])
def users(request):
    if request.method == "GET":
        return Response([safe_user(u) for u in AppUser.objects.order_by("first_name", "last_name", "email")])
    body = parse(CreateUserBody, request.data)
    email = body["email"].strip().lower()
    if AppUser.objects.filter(email=email).exists():
        raise ApiError("A user with that email already exists", 400)
    temp = _temp_password()
    now = timezone.now()
    user = AppUser.objects.create(
        email=email,
        first_name=body["firstName"].strip(),
        last_name=body["lastName"].strip(),
        position=(body.get("position") or "").strip() or None,
        role=body["role"],
        password_hash=hash_password(temp),
        created_at=now,
        updated_at=now,
    )
    # Shown once. The user signs in with it, sets up MFA, then changes it.
    return Response({"user": safe_user(user), "temporaryPassword": temp}, status=201)


@api_view(["PATCH"])
def user_item(request, user_id):
    user = AppUser.objects.filter(id=user_id).first()
    if not user:
        raise ApiError("User not found", 404)
    body = parse(UpdateUserBody, request.data)
    if "role" in body and body["role"] != "ADMIN" and user.role == "ADMIN" and _admins_left_without(user.id) == 0:
        raise ApiError("There must be at least one admin", 400)
    for src, dst in (("role", "role"), ("firstName", "first_name"), ("lastName", "last_name"), ("position", "position")):
        if src in body:
            setattr(user, dst, body[src])
    user.updated_at = timezone.now()
    user.save()
    return Response(safe_user(user))


class ResetBody(serializers.Serializer):
    resetMfa = serializers.BooleanField(default=False)


@api_view(["POST"])
def reset_user(request, user_id):
    """New temporary password (and optionally fresh MFA setup); signs the user out everywhere."""
    user = AppUser.objects.filter(id=user_id).first()
    if not user:
        raise ApiError("User not found", 404)
    body = parse(ResetBody, request.data)
    temp = _temp_password()
    user.password_hash = hash_password(temp)
    if body["resetMfa"]:
        user.mfa_enabled, user.mfa_secret, user.mfa_backup_codes = False, None, None
    user.updated_at = timezone.now()
    user.save()
    Session.objects.filter(user_id=user.id).delete()
    return Response({"temporaryPassword": temp, "mfaReset": body["resetMfa"]})


@api_view(["GET"])
def audit_logs(request):
    """?userId= &objectType= &objectId= &before=<id> (50 per page, newest first)"""
    p = request.query_params
    qs = AuditLog.objects.order_by("-id")
    if p.get("userId"):
        qs = qs.filter(user_id=p["userId"])
    if p.get("objectType"):
        qs = qs.filter(object_type=p["objectType"])
    if p.get("objectId"):
        qs = qs.filter(object_id=p["objectId"])
    before = int_param(p.get("before"))
    if before:
        qs = qs.filter(id__lt=before)
    rows = list(qs[:50])
    return Response(
        {
            "rows": [
                {
                    "id": r.id,
                    "userId": r.user_id,
                    "userEmail": r.user_email,
                    "method": r.method,
                    "path": r.path,
                    "statusCode": r.status_code,
                    "objectType": r.object_type,
                    "objectId": r.object_id,
                    "summary": r.summary,
                    "ipAddress": r.ip_address,
                    "createdAt": iso(r.created_at),
                }
                for r in rows
            ],
            "nextBefore": rows[-1].id if len(rows) == 50 else None,
        }
    )
