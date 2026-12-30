"""
Long tasks run in the background instead of inside the browser's request.

Netlify cuts a request off after 26 s, while the API keeps working: the user saw "failed" for
work that succeeded, and repeated it (duplicate emails, imports). Now the app sends such a
request with the header `X-Run-As-Job: 1`. The API answers at once with a job id (202), runs the
very same request in a background thread (same login, same checks, same audit log), and stores
its answer. The app asks GET /api/jobs/<id> until the job is done.

`Idempotency-Key` (one per click): sending the same key again returns the same job instead of
doing the work twice. A job that has not finished after STALE is reported as failed with a note
to check before retrying.
"""
import io
import json
import logging
import re
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

from django.db import close_old_connections
from django.utils import timezone

log = logging.getLogger(__name__)

HEADER = "HTTP_X_RUN_AS_JOB"
STALE = timedelta(minutes=30)
MAX_INLINE_RESULT = 2 * 1024 * 1024  # bigger answers (files) are kept in private storage

# Only these requests may run as jobs (POST/PUT). Everything else runs normally.
ALLOWED = [re.compile(p) for p in (
    r"^/api/invoices/\d+/email(/request-approval)?$",
    r"^/api/wccs/\d+/email(/request-approval)?$",
    r"^/api/location-invoices/batches/[^/]+/email(/request-approval)?$",
    r"^/api/approvals/send$",
    r"^/api/approvals/\d+/approve$",
    r"^/api/tracker/import$",
    r"^/api/invoices/bulk$",
    r"^/api/reminders/send$",
    r"^/api/sap/direct$",
    r"^/api/sap/check$",
    r"^/api/automation/run/[^/]+$",
)]

_pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix="job")


def wants_job(request) -> bool:
    return (
        request.method in ("POST", "PUT")
        and request.META.get(HEADER) == "1"
        and any(p.match(request.path) for p in ALLOWED)
    )


def _user_for(request):
    from api.lib import sessions

    raw = sessions.raw_token_from(request)
    session = sessions.lookup(raw) if raw else None
    return session.user if session else None


def start(request, get_response):
    """Returns the 202 answer with the job id, or None to run the request normally."""
    from django.http import JsonResponse

    from api.models import Job

    user = _user_for(request)
    if user is None:
        return None  # not logged in: the normal path answers 401
    key = (request.META.get("HTTP_IDEMPOTENCY_KEY") or "")[:100] or None
    if key:
        existing = Job.objects.filter(user_id=user.id, idempotency_key=key).first()
        if existing:
            return JsonResponse(as_json(existing), status=202)
    body = request.body  # read now: the request is gone once we answer
    job = Job.objects.create(
        id=uuid.uuid4(), user_id=user.id, method=request.method, path=request.path,
        status="RUNNING", idempotency_key=key, created_at=timezone.now(), updated_at=timezone.now(),
    )
    environ = {k: v for k, v in request.environ.items() if not k.startswith("wsgi.") or k in ("wsgi.url_scheme",)}
    environ.pop(HEADER, None)
    environ["CONTENT_LENGTH"] = str(len(body))
    _pool.submit(_run, job.id, environ, body, get_response)
    return JsonResponse(as_json(job), status=202)


def _run(job_id, environ, body, get_response):
    from django.core.handlers.wsgi import WSGIRequest

    from api.lib import storage
    from api.models import Job

    close_old_connections()
    try:
        env = dict(environ)
        env["wsgi.input"] = io.BytesIO(body)
        env["wsgi.errors"] = io.StringIO()
        env["wsgi.url_scheme"] = environ.get("wsgi.url_scheme", "https")
        env["wsgi.version"], env["wsgi.multithread"], env["wsgi.multiprocess"], env["wsgi.run_once"] = (1, 0), True, True, False
        response = get_response(WSGIRequest(env))
        if hasattr(response, "render") and callable(response.render) and not getattr(response, "is_rendered", True):
            response.render()
        content = b"".join(response.streaming_content) if getattr(response, "streaming", False) else response.content
        result, result_path, filename = None, None, None
        disposition = response.get("Content-Disposition", "")
        ctype = response.get("Content-Type", "")
        if "attachment" in disposition or len(content) > MAX_INLINE_RESULT or "json" not in ctype:
            m = re.search(r'filename="?([^";]+)"?', disposition)
            filename = (m.group(1) if m else "result").strip()
            result_path = f"job-results/{job_id}/{re.sub(r'[^A-Za-z0-9._ -]+', '-', filename)}"
            storage.s3().put_object(Bucket=storage.settings.S3_BUCKET, Key=storage.private_key(result_path),
                                    Body=content, ContentType=ctype or "application/octet-stream")
        elif content:
            result = json.loads(content)
        ok = 200 <= response.status_code < 300
        error = None
        if not ok:
            error = (result or {}).get("error") or (result or {}).get("detail") or f"HTTP {response.status_code}"
        Job.objects.filter(id=job_id).update(
            status="DONE" if ok else "FAILED", http_status=response.status_code, result=result,
            result_path=result_path, result_filename=filename, error=error, updated_at=timezone.now(),
        )
        _tell_owner(job_id, ok, error)
    except Exception as exc:  # noqa: BLE001
        log.exception("Job %s crashed", job_id)
        Job.objects.filter(id=job_id).update(
            status="FAILED", http_status=500, error=f"The task stopped unexpectedly: {exc}"[:2000], updated_at=timezone.now()
        )
        _tell_owner(job_id, False, "The task stopped unexpectedly")
    finally:
        close_old_connections()


# what a background task is called in its push notification, by the start of its path
TASK_NAMES = [
    ("/api/sap/direct", "Sending to SAP", "/postings"),
    ("/api/sap/check", "Checking SAP", "/postings"),
    ("/api/approvals/send", "Sending approved emails", "/approvals"),
    ("/api/approvals/", "Sending the approved email", "/approvals"),
    ("/api/reminders/send", "Sending overdue reminders", "/reports"),
    ("/api/invoices/bulk", "Creating invoices in bulk", "/invoices"),
    ("/api/tracker/import", "Reading the tracker", "/tracker"),
    ("/api/automation/run/", "Running the automatic task", "/settings"),
]
NOTIFY_AFTER = timedelta(seconds=20)  # quicker tasks: the person is still watching the screen


def _tell_owner(job_id, ok: bool, error) -> None:
    from api.lib import push
    from api.models import Job

    try:
        job = Job.objects.filter(id=job_id).first()
        if not job or timezone.now() - job.created_at < NOTIFY_AFTER:
            return
        name, url = "Your task", "/"
        for prefix, label, link in TASK_NAMES:
            if job.path.startswith(prefix):
                name, url = label, link
                break
        if "/request-approval" in job.path:
            name, url = "Sending for approval", "/approvals"
        elif "/email" in job.path and name == "Your task":
            name, url = "Sending the email", "/"
        title = f"{name}: done" if ok else f"{name}: did not finish"
        body = "Open the app to see the results." if ok else (str(error or "Something went wrong.")[:200])
        push.notify([job.user_id], "task_done", title, body, url=url, tag=f"job-{job.id}")
    except Exception:  # noqa: BLE001
        log.exception("Job %s: notification not sent", job_id)


def as_json(job) -> dict:
    status = job.status
    error = job.error
    if status == "RUNNING" and job.created_at and timezone.now() - job.created_at > STALE:
        status = "FAILED"
        error = ("This task did not finish (the server may have restarted). "
                 "Check whether it was done before trying again.")
    return {
        "id": str(job.id),
        "status": status,
        "httpStatus": job.http_status,
        "result": job.result,
        "error": error,
        "download": f"/api/jobs/{job.id}/download" if job.result_path else None,
        "filename": job.result_filename,
    }
