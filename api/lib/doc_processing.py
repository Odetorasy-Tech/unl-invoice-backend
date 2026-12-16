"""
After a supporting document is saved: shrink it (PDF) or turn it into a PDF
and shrink it (images, Office files). Runs in a background thread so the
upload returns at once; `python manage.py compress_documents` does the same
for older uploads.

PDFs are replaced in place. Converted files get a new .pdf object next to
the original; the original upload is kept in S3 untouched.
"""
import logging
import os
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone as dt_timezone

from django.db import close_old_connections, transaction
from django.utils import timezone

from . import storage
from .pdf_optimize import pdf_filename, to_small_pdf

log = logging.getLogger(__name__)
_pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="docopt")
MAX_INPUT = 60 * 1024 * 1024  # leave anything bigger alone
# Documents shrunk before this time used the old lossless-only level (pictures untouched).
# They are shrunk again the next time they are emailed or downloaded, or by compress_documents.
LEVEL_SINCE = datetime(2026, 12, 16, 13, 0, tzinfo=dt_timezone.utc)


def needs_work(doc) -> bool:
    return not doc.optimized_at or doc.optimized_at < LEVEL_SINCE


def ensure_small(model, docs):
    """Shrinks (now, in this request) any of these documents still at the old level. Returns fresh rows."""
    stale = [d.id for d in docs if needs_work(d)]
    for doc_id in stale:
        try:
            process(model, doc_id)
        except Exception:  # noqa: BLE001 - the file still goes out as it is
            log.exception("Document %s %s could not be shrunk before sending", model.__name__, doc_id)
    if not stale:
        return list(docs)
    fresh = {d.id: d for d in model.objects.filter(id__in=[d.id for d in docs])}
    return [fresh.get(d.id, d) for d in docs]


def process(model, doc_id) -> dict:
    """Returns a short result dict. Safe to call twice."""
    doc = model.objects.filter(id=doc_id).first()
    if not doc:
        return {"id": doc_id, "status": "missing"}
    if not needs_work(doc):
        return {"id": doc_id, "status": "done-before"}
    key = storage.private_key(doc.object_path)
    try:
        data = storage.read_bytes(key)
    except KeyError:
        return {"id": doc_id, "status": "file-missing"}
    if len(data) > MAX_INPUT:
        return {"id": doc_id, "status": "too-big"}

    result = to_small_pdf(data, doc.filename, doc.content_type)
    if result is None:  # zip, email files, ...: left as uploaded
        model.objects.filter(id=doc_id).update(
            optimized_at=timezone.now(), original_size=len(data), final_size=len(data)
        )
        return {"id": doc_id, "status": "left-as-is"}

    pdf, converted = result
    if converted:
        stem, _ = os.path.splitext(doc.object_path)
        new_path = f"{stem}.pdf"
        if new_path == doc.object_path:
            new_path = f"{doc.object_path}.pdf"
        storage.s3().put_object(
            Bucket=storage.settings.S3_BUCKET, Key=storage.private_key(new_path), Body=pdf, ContentType="application/pdf"
        )
        model.objects.filter(id=doc_id).update(
            object_path=new_path,
            filename=pdf_filename(doc.filename),
            content_type="application/pdf",
            optimized_at=timezone.now(),
            original_size=len(data),
            final_size=len(pdf),
        )
        return {"id": doc_id, "status": "converted", "before": len(data), "after": len(pdf)}

    if len(pdf) < len(data):
        storage.s3().put_object(Bucket=storage.settings.S3_BUCKET, Key=key, Body=pdf, ContentType="application/pdf")
    model.objects.filter(id=doc_id).update(
        optimized_at=timezone.now(),
        original_size=doc.original_size or len(data),  # keep the size of the very first upload
        final_size=min(len(pdf), len(data)),
    )
    return {"id": doc_id, "status": "shrunk", "before": len(data), "after": min(len(pdf), len(data))}


def _run(model, doc_id):
    close_old_connections()
    try:
        r = process(model, doc_id)
        log.info("Document %s %s: %s", model.__name__, doc_id, r)
    except Exception:  # noqa: BLE001 - the original upload stays usable
        log.exception("Document %s %s could not be processed", model.__name__, doc_id)
    finally:
        close_old_connections()


def schedule(model, doc_id):
    """Call right after creating a document row."""
    transaction.on_commit(lambda: _pool.submit(_run, model, doc_id))
