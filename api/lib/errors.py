"""Errors in the same JSON shape the Express API used: {"error": "..."}."""
import logging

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


def exception_handler(exc, context):
    if isinstance(exc, ApiError):
        return Response({"error": str(exc.detail), **exc.extra}, status=exc.status_code)
    if isinstance(exc, exceptions.NotAuthenticated):
        return Response({"error": "Authentication required"}, status=status.HTTP_401_UNAUTHORIZED)
    if isinstance(exc, exceptions.AuthenticationFailed):
        return Response({"error": str(exc.detail)}, status=status.HTTP_401_UNAUTHORIZED)
    if isinstance(exc, exceptions.ValidationError):
        return Response(
            {"error": first_error_message(exc.detail) or "Bad request"}, status=status.HTTP_400_BAD_REQUEST
        )
    if isinstance(exc, exceptions.ParseError):
        return Response({"error": "Bad request"}, status=status.HTTP_400_BAD_REQUEST)
    if isinstance(exc, exceptions.MethodNotAllowed):
        return Response({"error": "Method not allowed"}, status=405)
    if isinstance(exc, exceptions.NotFound):
        return Response({"error": "Not found"}, status=404)
    if isinstance(exc, exceptions.APIException):
        return Response({"error": str(exc.detail)}, status=exc.status_code)
    log.exception("Unhandled error in %s", context.get("view").__class__.__name__ if context else "?")
    return Response({"error": "Internal server error"}, status=500)
