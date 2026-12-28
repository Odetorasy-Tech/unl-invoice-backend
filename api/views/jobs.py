from django.http import StreamingHttpResponse
from rest_framework.decorators import api_view
from rest_framework.response import Response

from api.lib import jobs, storage
from api.lib.errors import ApiError
from api.models import Job


def _mine(request, job_id) -> Job:
    job = Job.objects.filter(id=job_id, user_id=request.user.id).first()
    if not job:
        raise ApiError("Task not found", 404)
    return job


@api_view(["GET"])
def job_item(request, job_id):
    """Status of a background task; its answer once it is done."""
    return Response(jobs.as_json(_mine(request, job_id)))


@api_view(["GET"])
def job_download(request, job_id):
    """The file a background task made (e.g. a report)."""
    job = _mine(request, job_id)
    if not job.result_path:
        raise ApiError("This task made no file", 404)
    try:
        body, content_type, length = storage.get_object(storage.private_key(job.result_path))
    except KeyError:
        raise ApiError("The file is no longer available. Run the task again.", 404)
    resp = StreamingHttpResponse(body.iter_chunks(chunk_size=64 * 1024), content_type=content_type)
    resp["Content-Disposition"] = f'attachment; filename="{job.result_filename or "result"}"'
    if length is not None:
        resp["Content-Length"] = str(length)
    return resp
