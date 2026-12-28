import time
import random

from django.conf import settings
from django.http import HttpResponseRedirect, StreamingHttpResponse
from rest_framework import serializers
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import AllowAny
from rest_framework.response import Response

from api.lib import storage
from api.models import AppUser
from api.lib.errors import ApiError
from api.lib.pdf_optimize import NOT_ALLOWED, allowed


class UploadUrlBody(serializers.Serializer):
    name = serializers.CharField(min_length=1)
    size = serializers.FloatField(min_value=1)
    contentType = serializers.CharField(min_length=1)


@api_view(["POST"])
def request_upload_url(request):
    """Presigned S3 PUT. The browser uploads straight to S3, then saves objectPath."""
    s = UploadUrlBody(data=request.data)
    if not s.is_valid():
        raise ApiError("Missing or invalid required fields", 400)
    d = s.validated_data
    if not allowed(d["name"], d["contentType"]):
        raise ApiError(NOT_ALLOWED, 400)
    if d["size"] > settings.MAX_UPLOAD_MB * 1024 * 1024:
        raise ApiError(f"{d['name']} is {d['size'] / 1024 / 1024:.1f} MB. The limit is {settings.MAX_UPLOAD_MB} MB.", 400)
    object_path = f"{int(time.time() * 1000)}-{random.randint(0, 10**9)}-{d['name']}"
    try:
        url = storage.presigned_put(storage.private_key(object_path), d["contentType"])
    except Exception as exc:  # noqa: BLE001
        raise ApiError("Failed to generate upload URL", 500) from exc
    return Response(
        {
            "uploadURL": url,
            "objectPath": object_path,
            "metadata": {"name": d["name"], "size": d["size"], "contentType": d["contentType"]},
        }
    )


@api_view(["GET"])
@permission_classes([AllowAny])
def public_object(request, file_path):
    """
    Public assets (signatures, profile images). Kept public, as before, so
    <img src> works in printed invoices and emails. 302 (not 301): the
    target link expires, so browsers must not cache the redirect forever.
    """
    if not file_path:
        raise ApiError("File path is required", 400)
    # signatures are only for logged-in users (the app loads them through its own address);
    # profile pictures stay public so they show everywhere
    if file_path.lstrip("/").startswith("signatures/") and not isinstance(request.user, AppUser):
        raise ApiError("Log in to see signatures", 401)
    resp = HttpResponseRedirect(storage.presigned_get(storage.public_key(file_path)))
    resp["Cache-Control"] = "private, max-age=300"
    return resp


@api_view(["GET"])
def private_object(request, file_path):
    """Streams a private document through the API (login required)."""
    if not file_path:
        raise ApiError("File path is required", 400)
    try:
        body, content_type, length = storage.get_object(storage.private_key(file_path))
    except KeyError:
        raise ApiError("Object not found", 404)
    resp = StreamingHttpResponse(body.iter_chunks(chunk_size=64 * 1024), content_type=content_type)
    if length is not None:
        resp["Content-Length"] = str(length)
    return resp
