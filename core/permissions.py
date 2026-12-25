from accounts.models import Department, User
from projects.models import ProjectMember


def is_admin(user):
    return bool(user and user.is_authenticated and (user.role == User.Role.ADMIN or user.is_superuser))


def is_project_manager_role(user):
    return bool(user and user.is_authenticated and user.role == User.Role.PROJECT_MANAGER)


def is_department_head(user):
    return bool(user and user.is_authenticated and user.department_id and user.department.manager_id == user.pk)


def can_view_own_department(user):
    return (
        is_project_manager_role(user)
        or is_department_head(user)
        or bool(
            user
            and user.is_authenticated
            and user.role == User.Role.MEMBER
            and user.department_id
        )
    )


def get_membership(user, project):
    if not user or not user.is_authenticated:
        return None
    return (
        ProjectMember.objects.select_related("user", "project")
        .filter(project=project, user=user)
        .first()
    )


def can_view_project(user, project):
    if project.is_deleted:
        return False
    if is_admin(user):
        return True
    return get_membership(user, project) is not None


def can_manage_project(user, project):
    if project.is_deleted or project.archived_at:
        return False
    if is_admin(user):
        return True
    membership = get_membership(user, project)
    if not membership:
        return False
    return membership.role in {ProjectMember.Role.OWNER, ProjectMember.Role.MANAGER}


def can_contribute_project(user, project):
    """Được đóng góp nội dung (tải tài liệu...): dự án còn hoạt động và không phải Người xem."""
    if project.is_deleted or project.archived_at:
        return False
    if is_admin(user):
        return True
    membership = get_membership(user, project)
    return bool(membership and membership.role != ProjectMember.Role.VIEWER)


def can_edit_project_settings(user, project):
    if project.is_deleted:
        return False
    if is_admin(user):
        return True
    membership = get_membership(user, project)
    return bool(membership and membership.role == ProjectMember.Role.OWNER)


def can_manage_deputies(user, project):
    """Chỉ Trưởng dự án (hoặc Admin) được thêm, xóa, đổi vai trò Phó dự án."""
    return can_manage_project(user, project) and can_edit_project_settings(user, project)


def can_create_project(user):
    if is_admin(user):
        return True
    if not user or not user.is_authenticated:
        return False
    if user.department_id:
        return Department.objects.filter(pk=user.department_id, manager=user, is_active=True).exists()
    return is_project_manager_role(user)


def can_manage_task(user, task):
    return can_manage_project(user, task.project)


CLOSED_TASK_MESSAGE = "Nhiệm vụ đã đóng (đã duyệt hoặc đã từ chối). Hãy chuyển sang Cần làm lại nếu muốn sửa."


def is_task_closed(task):
    """Nhiệm vụ đã duyệt hoặc đã từ chối: kết quả đã chốt, không sửa việc con / giờ thực tế nữa."""
    status = task.status
    return bool(status and status.is_closed)


def can_manage_subtask(user, task):
    return can_manage_task(user, task) and not is_task_closed(task)


def can_toggle_subtask(user, task):
    """Chỉ người được giao nhiệm vụ mới được tick hoàn thành việc con, và chỉ khi nhiệm vụ chưa đóng."""
    return is_task_assignee(user, task) and not is_task_closed(task)


def can_update_task(user, task):
    return can_manage_task(user, task) or is_task_assignee(user, task)


def can_log_hours(user, task):
    """Cập nhật giờ thực tế: quản lý hoặc người được giao, khi nhiệm vụ chưa đóng."""
    return can_update_task(user, task) and not is_task_closed(task)


def is_task_assignee(user, task):
    if task.is_deleted or task.project.is_deleted or task.project.archived_at:
        return False
    membership = get_membership(user, task.project)
    if not membership or membership.role == ProjectMember.Role.VIEWER:
        return False
    return task.assignments.filter(user=user).exists()


def can_comment_task(user, task):
    if task.is_deleted or task.project.is_deleted or task.project.archived_at:
        return False
    if is_admin(user):
        return True
    membership = get_membership(user, task.project)
    return bool(membership and membership.role != ProjectMember.Role.VIEWER)


def can_view_task(user, task):
    return can_view_project(user, task.project)


def can_assign_task(user, task):
    return can_manage_project(user, task.project)


def can_delete_task(user, task):
    return can_manage_project(user, task.project)


def can_manage_members(user, project):
    return can_manage_project(user, project)


def can_remove_member(user, project, target_member):
    if not can_manage_members(user, project):
        return False
    if target_member.role == ProjectMember.Role.OWNER:
        return False
    if target_member.role == ProjectMember.Role.MANAGER:
        return can_manage_deputies(user, project)
    return True
