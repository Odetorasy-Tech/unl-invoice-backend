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


def presigned_get(key: str, filename: str | None = None) -> str:
    params = {"Bucket": settings.S3_BUCKET, "Key": key}
    if filename:
        params["ResponseContentDisposition"] = f'inline; filename="{filename}"'
    return s3().generate_presigned_url("get_object", Params=params, ExpiresIn=DOWNLOAD_URL_TTL)


def get_object(key: str):
    """Returns (body_stream, content_type, content_length). Raises KeyError if missing."""
    try:
        obj = s3().get_object(Bucket=settings.S3_BUCKET, Key=key)
    except s3().exceptions.NoSuchKey as exc:
        raise KeyError(key) from exc
    return obj["Body"], obj.get("ContentType") or "application/octet-stream", obj.get("ContentLength")


def read_bytes(key: str) -> bytes:
    body, _, _ = get_object(key)
    try:
        return body.read()
    finally:
        body.close()
