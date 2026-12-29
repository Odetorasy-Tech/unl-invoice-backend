"""Errors in the same JSON shape the Express API used: {"error": "..."}."""
import logging
import uuid

from rest_framework import exceptions, status
from rest_framework.response import Response

log = logging.getLogger(__name__)


class ApiError(exceptions.APIException):
    """Raise anywhere in a view to return {"error": message} with a status."""

    def __init__(self, message, status_code=400, extra=None):
        self.status_code = status_code
        self.extra = extra or {}
        super().__init__(detail=message)


def first_error_message(detail):
    """Pull the first human message out of a DRF ValidationError detail."""
    if isinstance(detail, dict):
        for key, value in detail.items():
            msg = first_error_message(value)
            if msg:
                return msg if key == "non_field_errors" else f"{key}: {msg}"
    if isinstance(detail, list):
        for item in detail:
            msg = first_error_message(item)
            if msg:
                return msg
    if detail:
        return str(detail)
    return None


SERVER_ERROR = (
    "Something went wrong on our side and nothing was changed. Please try again. "
    "If it keeps happening, send this code to support: {ref}"
)


def server_error_body(where="?"):
    ref = uuid.uuid4().hex[:8].upper()
    log.exception("Unhandled error %s in %s", ref, where)
    return {"error": SERVER_ERROR.format(ref=ref), "reference": ref}


def exception_handler(exc, context):
    from django.db import DataError, IntegrityError
    from django.http import Http404

    if isinstance(exc, IntegrityError):
        text = str(exc)
        if "invoice_number" in text:
            return Response({"error": "That invoice number is already used. Pick the next free number and save again."},
                            status=409)
        if "se_number" in text:
            return Response({"error": "That SE number already exists."}, status=409)
        return Response({"error": "This clashes with something already saved (it may already exist). "
                                  "Refresh the page and check before trying again."}, status=409)
    from api.lib.storage import StorageUnavailable

    if isinstance(exc, StorageUnavailable):
        ref = uuid.uuid4().hex[:8].upper()
        log.error("File storage unavailable %s: %s", ref, str(exc)[:300])
        return Response({"error": "The file store could not be reached just now. Try again in a minute.", "reference": ref},
                        status=503)
    if isinstance(exc, DataError):
        # the database refused a value (a date like 2026-99-99, an unknown currency, a number too big):
        # that is bad input, not a server fault. Logged with a code so it can still be looked into.
        ref = uuid.uuid4().hex[:8].upper()
        log.warning("Rejected value %s: %s", ref, str(exc).split("\n")[0][:300])
        return Response({"error": "One of the values sent is not valid (for example a date, an amount or a currency). "
                                  "Check the form and try again.", "reference": ref}, status=400)
    if isinstance(exc, ApiError):
        return Response({"error": str(exc.detail), **exc.extra}, status=exc.status_code)
    if isinstance(exc, exceptions.NotAuthenticated):
        return Response({"error": "You are signed out. Please sign in again."}, status=status.HTTP_401_UNAUTHORIZED)
    if isinstance(exc, exceptions.PermissionDenied):
        return Response({"error": str(exc.detail)}, status=403)
    if isinstance(exc, exceptions.Throttled):
        wait = f" Wait {int(exc.wait)} seconds, then try again." if exc.wait else " Wait a little, then try again."
        return Response({"error": "Too many tries." + wait}, status=429)
    if isinstance(exc, exceptions.AuthenticationFailed):
        return Response({"error": str(exc.detail)}, status=status.HTTP_401_UNAUTHORIZED)
    if isinstance(exc, exceptions.ValidationError):
        return Response(
            {"error": first_error_message(exc.detail) or "Bad request"}, status=status.HTTP_400_BAD_REQUEST
        )
    if isinstance(exc, exceptions.ParseError):
        return Response({"error": "The app sent something the server could not read. Refresh the page and try again."},
                        status=status.HTTP_400_BAD_REQUEST)
    if isinstance(exc, exceptions.MethodNotAllowed):
        return Response({"error": "This action is not available here. Refresh the page and try again."}, status=405)
    if isinstance(exc, (exceptions.NotFound, Http404)):
        return Response({"error": "We could not find that. It may have been deleted."}, status=404)
    if isinstance(exc, exceptions.APIException):
        return Response({"error": str(exc.detail)}, status=exc.status_code)
    where = context.get("view").__class__.__name__ if context else "?"
    return Response(server_error_body(where), status=500)


# Errors raised outside DRF views (middleware, unknown URLs) also answer in JSON.
def handler404(request, exception=None):
    from django.http import JsonResponse

    return JsonResponse({"error": "We could not find that page or item."}, status=404)


def handler500(request):
    from django.http import JsonResponse

    return JsonResponse(server_error_body(request.path), status=500)
