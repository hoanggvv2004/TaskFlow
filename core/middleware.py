import logging

from django.contrib.auth import logout
from django.shortcuts import redirect
from django.urls import reverse
from django.utils import timezone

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


class DueReminderMiddleware:
    """Lần đầu mỗi ngày người dùng mở trang thì tạo lời nhắc hạn cho riêng họ.

    Bảo đảm vẫn có nhắc hạn khi máy chủ chưa đặt lịch chạy lệnh send_due_reminders.
    """

    SESSION_KEY = "due_reminders_checked"

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        user = getattr(request, "user", None)
        if user and user.is_authenticated:
            today = timezone.localdate().isoformat()
            if request.session.get(self.SESSION_KEY) != today:
                request.session[self.SESSION_KEY] = today
                try:
                    from notifications.services import send_due_reminders

                    send_due_reminders(user)
                except Exception:
                    logger.exception("Could not create due reminders for user id=%s", user.pk)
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
