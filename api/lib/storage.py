"""
S3 storage. One bucket, two prefixes (the same layout rclone copied over
from Supabase):
  private-documents/<objectPath>  - invoice/debit note/WCC attachments
  public-assets/<objectPath>      - signatures, profile images

The bucket stays private. Public assets are served through
/api/storage/public-objects/<path>, which redirects to a short-lived link.
"""
from functools import lru_cache

import boto3
from botocore.config import Config
from django.conf import settings

UPLOAD_URL_TTL = 15 * 60  # seconds
DOWNLOAD_URL_TTL = 60 * 60


@lru_cache(maxsize=1)
def s3():
    return boto3.client(
        "s3",
        region_name=settings.AWS_REGION,
        config=Config(signature_version="s3v4", s3={"addressing_style": "virtual"}),
    )


def private_key(object_path: str) -> str:
    return settings.S3_PRIVATE_PREFIX + object_path.lstrip("/")


def public_key(object_path: str) -> str:
    return settings.S3_PUBLIC_PREFIX + object_path.lstrip("/")


def public_url(object_path: str) -> str:
    return f"{settings.PUBLIC_API_BASE_URL}/api/storage/public-objects/{object_path.lstrip('/')}"


def presigned_put(key: str, content_type: str | None = None) -> str:
    # Content-Type is deliberately not signed, so the browser may send any.
    return s3().generate_presigned_url(
        "put_object",
        Params={"Bucket": settings.S3_BUCKET, "Key": key},
        ExpiresIn=UPLOAD_URL_TTL,
    )


def object_size(key: str) -> int | None:
    """Size in bytes of a stored object, or None if it is missing."""
    try:
        return int(s3().head_object(Bucket=settings.S3_BUCKET, Key=key).get("ContentLength") or 0)
    except Exception:  # noqa: BLE001 - missing or not readable
        return None


def check_upload(object_path: str):
    """Refuses a missing upload, or one over MAX_UPLOAD_MB (the file is deleted)."""
    from .errors import ApiError

    path = str(object_path or "")
    for prefix in ("/api/storage/objects/", "api/storage/objects/"):
        if path.startswith(prefix):
            path = path[len(prefix):]
    key = private_key(path)
    size = object_size(key)
    if size is None:
        raise ApiError("The file did not finish uploading. Please add it again.", 400)
    if size > settings.MAX_UPLOAD_MB * 1024 * 1024:
        try:
            s3().delete_object(Bucket=settings.S3_BUCKET, Key=key)
        except Exception:  # noqa: BLE001
            pass
        raise ApiError(f"The file is {size / 1024 / 1024:.1f} MB. The limit is {settings.MAX_UPLOAD_MB} MB.", 400)


def presigned_get(key: str, filename: str | None = None) -> str:
    params = {"Bucket": settings.S3_BUCKET, "Key": key}
    if filename:
        params["ResponseContentDisposition"] = f'inline; filename="{filename}"'
    return s3().generate_presigned_url("get_object", Params=params, ExpiresIn=DOWNLOAD_URL_TTL)


class StorageUnavailable(Exception):
    """File storage (S3) could not be reached or refused the request."""


def get_object(key: str):
    """Returns (body_stream, content_type, content_length). Raises KeyError if missing."""
    from botocore.exceptions import BotoCoreError, ClientError

    try:
        obj = s3().get_object(Bucket=settings.S3_BUCKET, Key=key)
    except s3().exceptions.NoSuchKey as exc:
        raise KeyError(key) from exc
    except ClientError as exc:
        # without s3:ListBucket, S3 answers a missing key with 403 AccessDenied, not NoSuchKey
        if exc.response.get("Error", {}).get("Code") in ("NoSuchKey", "404", "NotFound", "AccessDenied", "403"):
            raise KeyError(key) from exc
        raise StorageUnavailable(str(exc)) from exc
    except BotoCoreError as exc:  # no connection, timeout, bad credentials
        raise StorageUnavailable(str(exc)) from exc
    return obj["Body"], obj.get("ContentType") or "application/octet-stream", obj.get("ContentLength")


def read_bytes(key: str) -> bytes:
    body, _, _ = get_object(key)
    try:
        return body.read()
    finally:
        body.close()
