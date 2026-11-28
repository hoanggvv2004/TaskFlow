import logging

from django.contrib.auth import logout
from django.shortcuts import redirect
from django.urls import reverse

logger = logging.getLogger("taskflow")


class SoftDeleteUserMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        user = getattr(request, "user", None)
        if user and user.is_authenticated and (getattr(user, "is_deleted", False) or not user.is_active):
            logger.warning("Blocked inactive/deleted user id=%s", user.pk)
            logout(request)
            return redirect(reverse("accounts:login"))
        return self.get_response(request)


class RequestLoggingMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        if response.status_code >= 500:
            logger.error("System exception path=%s status=%s", request.path, response.status_code)
        elif response.status_code == 403:
            logger.warning(
                "Permission error path=%s user=%s",
                request.path,
                getattr(request.user, "username", "anonymous"),
            )
        return response
