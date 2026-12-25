from datetime import timedelta

from django.db.models import Q
from django.utils import timezone

from notifications.models import Notification


def notify(user, ntype, title, message, url=""):
    if not user:
        return None
    if hasattr(user, "email_notification") and not user.email_notification and not user.browser_notification:
        return None
    return Notification.objects.create(
        user=user,
        type=ntype,
        title=title,
        message=message,
        url=url or "",
    )


def notify_users(users, ntype, title, message, url="", exclude_user=None):
    created = []
    seen = set()
    for user in users:
        if not user or user.pk in seen:
            continue
        if exclude_user and user.pk == exclude_user.pk:
            continue
        seen.add(user.pk)
        item = notify(user, ntype, title, message, url)
        if item:
            created.append(item)
    return created


DUE_SOON_DAYS = 3  # trùng ngưỡng "Sắp đến hạn" hiển thị trên giao diện (core.utils.is_due_soon)


def _already_reminded(user, ntype, url, day_start):
    """Mỗi nhiệm vụ nhắc tối đa 1 lần/ngày, và không chồng thêm khi lời nhắc trước chưa đọc."""
    return Notification.objects.filter(user=user, type=ntype, url=url).filter(
        Q(is_read=False) | Q(created_at__gte=day_start)
    ).exists()


def _due_message(task, today):
    days = (task.due_date - today).days
    due = task.due_date.strftime("%d/%m/%Y")
    if days < 0:
        return (Notification.Type.TASK_OVERDUE, "Nhiệm vụ quá hạn",
                f"{task.code} · {task.title} đã quá hạn {-days} ngày (hạn {due}).")
    when = "hôm nay" if days == 0 else f"sau {days} ngày"
    return (Notification.Type.TASK_DUE_SOON, "Nhiệm vụ sắp đến hạn",
            f"{task.code} · {task.title} đến hạn {when} ({due}).")


def send_due_reminders(user=None):
    """Tạo thông báo nhắc hạn cho người được giao: việc chưa đóng sắp đến hạn hoặc đã quá hạn.

    user=None: quét toàn hệ thống (lệnh send_due_reminders). Có user: chỉ nhắc riêng người đó
    (middleware gọi lần đầu mỗi ngày khi người dùng mở trang). Trả về số thông báo đã tạo.
    """
    from tasks.models import Task

    today = timezone.localdate()
    day_start = timezone.localtime().replace(hour=0, minute=0, second=0, microsecond=0)
    tasks = Task.objects.open_tasks().filter(
        project__archived_at__isnull=True,
        due_date__isnull=False,
        due_date__lte=today + timedelta(days=DUE_SOON_DAYS),
    )
    if user is not None:
        tasks = tasks.filter(assignments__user=user)
    tasks = tasks.select_related("project").prefetch_related("assignees").distinct()
    created = 0
    for task in tasks:
        ntype, title, message = _due_message(task, today)
        url = task.get_absolute_url()
        for assignee in task.assignees.all():
            if user is not None and assignee.pk != user.pk:
                continue
            if not assignee.is_active or _already_reminded(assignee, ntype, url, day_start):
                continue
            if notify(assignee, ntype, title, message, url):
                created += 1
    return created
