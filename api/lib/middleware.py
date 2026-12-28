from . import sessions


class ClearStaleSessionCookieMiddleware:
    """Clears the `sid` cookie when the request carried an invalid/expired token."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        if getattr(request, "clear_sid_cookie", False) and "sid" not in response.cookies:
            sessions.clear_cookie(response)
        return response


class BackgroundJobMiddleware:
    """Runs allowed long requests in the background when the app asks for it (api/lib/jobs.py)."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        from . import jobs

        if jobs.wants_job(request):
            answer = jobs.start(request, self.get_response)
            if answer is not None:
                return answer
        return self.get_response(request)
