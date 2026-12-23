"""Nghiệp vụ nhân sự phòng ban: bổ nhiệm, kế nhiệm khi trưởng phòng rời đi, lịch sử.

Quy tắc (tham khảo cách Trello/Jira/Asana xử lý "người quản trị cuối cùng"):
- Phòng có trưởng phòng thì phải có phó phòng; cả hai phải là Quản lý dự án đang hoạt động.
- Khi trưởng phòng nghỉ việc / bị khóa / chuyển phòng / mất vai trò, phó phòng tự động lên thay
  (kế nhiệm), hệ thống ghi lịch sử và báo Admin cần bổ nhiệm phó phòng mới.
- Không bao giờ để phòng trỏ tới người đã khóa hoặc đã rời phòng.
"""
from django.db import transaction
from django.db.models import Q

from accounts.models import Department, DepartmentLog, User
from notifications.models import Notification
from notifications.services import notify, notify_users

Action = DepartmentLog.Action


def can_lead(user):
    """Người đủ điều kiện làm trưởng/phó phòng."""
    return bool(
        user and user.is_active and not user.is_deleted and user.role == User.Role.PROJECT_MANAGER
    )


def log(department, action, user=None, actor=None, detail=""):
    return DepartmentLog.objects.create(
        department=department, action=action, user=user, actor=actor, detail=detail[:255],
    )


def _admins():
    return User.objects.filter(is_active=True).filter(Q(role=User.Role.ADMIN) | Q(is_superuser=True))


def _alert_admins(department, message, exclude=None):
    from django.urls import reverse

    notify_users(
        _admins(), Notification.Type.DEPARTMENT_ROLE, f"Phòng {department.name} cần bổ sung nhân sự",
        message, reverse("accounts:department_detail", args=[department.pk]), exclude_user=exclude,
    )


def open_task_blocker(user, department_id):
    """Thông báo lỗi nếu user còn việc mở ở phòng khác phòng đích (phải bàn giao trước khi chuyển)."""
    from tasks.models import Task

    if department_id and user.department_id == department_id:
        return None
    if Task.objects.open_tasks().filter(
        assignments__user=user, project__department__isnull=False,
    ).exclude(project__department_id=department_id).exists():
        return "Hãy bàn giao các công việc còn mở ở phòng cũ trước khi chuyển phòng."
    return None


@transaction.atomic
def release_leadership(user, actor=None, reason=""):
    """Gỡ user khỏi chức trưởng/phó phòng (nếu có). Phó phòng tự lên thay khi trưởng phòng rời đi.

    Gọi khi user bị khóa, xóa, chuyển phòng, mất vai trò Quản lý dự án. An toàn khi gọi nhiều lần.
    """
    department = Department.objects.select_for_update().filter(Q(manager=user) | Q(deputy=user)).first()
    if department is None:
        return None
    suffix = f" ({reason})" if reason else ""
    if department.manager_id == user.pk:
        successor = department.deputy
        if successor and can_lead(successor) and successor.department_id == department.pk:
            department.manager, department.deputy = successor, None
            department.save(update_fields=["manager", "deputy"])
            log(department, Action.SUCCESSION, successor, actor,
                f"{successor.get_display_name()} lên thay {user.get_display_name()}{suffix}")
            notify(successor, Notification.Type.DEPARTMENT_ROLE, "Bạn là trưởng phòng mới",
                   f"Bạn được chuyển lên làm trưởng phòng {department.name}{suffix}.",
                   department_url(department))
            _alert_admins(department, f"{user.get_display_name()} rời vị trí trưởng phòng{suffix}. "
                          f"{successor.get_display_name()} đã lên thay, hãy bổ nhiệm phó phòng mới.", actor)
        else:
            department.manager = department.deputy = None
            department.save(update_fields=["manager", "deputy"])
            log(department, Action.HEAD_VACATED, user, actor, f"Phòng chưa có người thay{suffix}")
            _alert_admins(department, f"{user.get_display_name()} rời vị trí trưởng phòng{suffix} "
                          "và chưa có phó phòng thay thế. Hãy bổ nhiệm trưởng phòng mới.", actor)
        return department
    department.deputy = None
    department.save(update_fields=["deputy"])
    log(department, Action.DEPUTY_VACATED, user, actor, f"Phó phòng thôi giữ chức{suffix}")
    if department.manager_id:
        notify(department.manager, Notification.Type.DEPARTMENT_ROLE, "Phòng thiếu phó phòng",
               f"{user.get_display_name()} không còn là phó phòng{suffix}. Hãy đề nghị Admin bổ nhiệm người mới.",
               department_url(department))
    _alert_admins(department, f"Phòng thiếu phó phòng sau khi {user.get_display_name()} thôi giữ chức{suffix}.", actor)
    return department


def department_url(department):
    from django.urls import reverse

    return reverse("accounts:own_department")


@transaction.atomic
def apply_leadership(department, manager, deputy, actor=None):
    """Đặt trưởng phòng và phó phòng cùng lúc (đã được form kiểm tra). Tự đưa người mới vào phòng."""
    old_manager, old_deputy = department.manager, department.deputy
    for person in (manager, deputy):
        if person and person.department_id != department.pk:
            old_department = person.department_id
            person.department = department
            person.save(update_fields=["department"])
            log(department, Action.JOINED, person, actor,
                "Chuyển từ phòng khác" if old_department else "Vào phòng")
    department.manager, department.deputy = manager, deputy
    department.save(update_fields=["manager", "deputy"])
    for old, new, action, label in (
        (old_manager, manager, Action.HEAD_APPOINTED, "trưởng phòng"),
        (old_deputy, deputy, Action.DEPUTY_APPOINTED, "phó phòng"),
    ):
        if new and (not old or old.pk != new.pk):
            log(department, action, new, actor)
            notify(new, Notification.Type.DEPARTMENT_ROLE, f"Bạn được bổ nhiệm làm {label}",
                   f"Bạn là {label} phòng {department.name}.", department_url(department))
        elif old and not new:
            log(department, Action.HEAD_VACATED if action == Action.HEAD_APPOINTED else Action.DEPUTY_VACATED,
                old, actor)
    return department


def add_to_department(user, department, actor=None):
    user.department = department
    user.save(update_fields=["department"])
    log(department, Action.JOINED, user, actor)


def remove_from_department(user, department, actor=None, reason=""):
    release_leadership(user, actor, reason or "rời phòng")
    user.department = None
    user.save(update_fields=["department"])
    log(department, Action.LEFT, user, actor, reason)


def sync_user_change(user, old_department_id, actor=None):
    """Đồng bộ sau khi Admin sửa hồ sơ: ghi lịch sử chuyển phòng và gỡ chức nếu không còn đủ điều kiện."""
    moved = old_department_id != user.department_id
    if moved or not can_lead(user):
        release_leadership(user, actor, "chuyển phòng" if moved else "không còn đủ điều kiện")
    if moved:
        if old_department_id:
            log(Department.objects.get(pk=old_department_id), Action.LEFT, user, actor,
                f"Chuyển sang {user.department.name}" if user.department_id else "Rời phòng")
        if user.department_id:
            log(user.department, Action.JOINED, user, actor,
                "Chuyển từ phòng khác" if old_department_id else "Vào phòng")


@transaction.atomic
def change_role(department, user, role, actor=None):
    """Đổi vai trò nhanh trong phòng. role: "head", "deputy". Trả về thông báo lỗi hoặc None."""
    department = Department.objects.select_for_update().get(pk=department.pk)
    if user.department_id != department.pk or not can_lead(user):
        return "Chỉ Quản lý dự án đang hoạt động trong phòng mới được bổ nhiệm."
    if role == "head":
        if department.manager_id == user.pk:
            return None
        new_deputy = department.deputy
        if new_deputy and new_deputy.pk == user.pk:
            new_deputy = department.manager  # hoán đổi: trưởng cũ xuống làm phó
        if not new_deputy:
            return "Phòng phải có phó phòng. Hãy bổ nhiệm phó phòng trước hoặc dùng nút Chỉnh sửa."
        apply_leadership(department, user, new_deputy, actor)
        return None
    if role == "deputy":
        if not department.manager_id:
            return "Hãy bổ nhiệm trưởng phòng trước khi bổ nhiệm phó phòng."
        if department.manager_id == user.pk:
            return "Trưởng phòng không thể đồng thời là phó phòng."
        apply_leadership(department, department.manager, user, actor)
        return None
    return "Vai trò không hợp lệ."
