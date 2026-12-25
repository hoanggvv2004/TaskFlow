import logging
import os
from decimal import Decimal, InvalidOperation

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction

from activity.services import log_activity
from core.models import Status
from core.permissions import can_contribute_project, can_manage_project, is_task_assignee
from core.validators import validate_upload_file
from notifications.models import Notification
from notifications.services import notify, notify_users
from projects.models import ProjectMember
from projects.services import eligible_project_users, lock_managed_project, lock_project
from tasks.models import Document, Task, TaskAssignment
from tasks.workflow import allowed_targets, initial_status, workflow_actor, workflow_configuration

logger = logging.getLogger("taskflow")
HOURS_PER_DAY_LIMIT = 24
MAX_TASK_HOURS = Decimal("99999.9")
HOURS_PRECISION_ERROR = "Số giờ không được vượt quá 99.999,9 và chỉ được có tối đa một chữ số thập phân."


def validate_task_schedule(
    project,
    start_date,
    due_date,
    estimated_hours,
    actual_hours,
    assignee_count,
    confirm_outside_deadline=False,
):
    errors = {}
    project_start = project.start_date
    project_end = project.end_date
    date_format = "%d/%m/%Y"

    if not start_date:
        errors["start_date"] = "Vui lòng nhập ngày bắt đầu."
    elif project_start and start_date < project_start:
        errors["start_date"] = (
            f"Ngày bắt đầu không được trước ngày bắt đầu dự án ({project_start.strftime(date_format)})."
        )
    elif project_end and start_date > project_end and not confirm_outside_deadline:
        errors["start_date"] = (
            f"Ngày bắt đầu không được sau ngày kết thúc dự án ({project_end.strftime(date_format)})."
        )

    if not due_date:
        errors["due_date"] = "Vui lòng nhập hạn hoàn thành."
    elif project_start and due_date < project_start:
        errors["due_date"] = (
            f"Hạn hoàn thành không được trước ngày bắt đầu dự án ({project_start.strftime(date_format)})."
        )
    elif project_end and due_date > project_end and not confirm_outside_deadline:
        errors["due_date"] = (
            "Hạn task vượt quá deadline dự án. Đánh dấu xác nhận nếu Manager vẫn muốn tiếp tục."
        )

    if start_date and due_date and start_date > due_date:
        errors["due_date"] = "Hạn hoàn thành phải từ ngày bắt đầu trở đi."

    valid_schedule = bool(start_date and due_date and start_date <= due_date)
    if valid_schedule and project_start:
        valid_schedule = start_date >= project_start and due_date >= project_start
    if valid_schedule and project_end and not confirm_outside_deadline:
        valid_schedule = start_date <= project_end and due_date <= project_end

    for field, value in (("estimated_hours", estimated_hours), ("actual_hours", actual_hours)):
        if value in (None, ""):
            continue
        try:
            hours = Decimal(str(value))
        except (InvalidOperation, TypeError, ValueError):
            errors[field] = "Số giờ không hợp lệ."
            continue
        if not hours.is_finite():
            errors[field] = HOURS_PRECISION_ERROR
        elif hours < 0:
            errors[field] = "Số giờ không được âm."
        elif hours > MAX_TASK_HOURS or hours.as_tuple().exponent < -1:
            errors[field] = HOURS_PRECISION_ERROR

    estimated = None
    if estimated_hours not in (None, ""):
        try:
            estimated = Decimal(str(estimated_hours))
        except (InvalidOperation, TypeError, ValueError):
            pass
    if valid_schedule and estimated is not None and estimated >= 0:
        available_hours = (
            (due_date - start_date).days + 1
        ) * HOURS_PER_DAY_LIMIT * max(1, assignee_count or 0)
        if estimated <= MAX_TASK_HOURS and estimated.as_tuple().exponent >= -1 and estimated > available_hours:
            errors["estimated_hours"] = (
                f"Số giờ ước tính không được vượt quá {available_hours} giờ "
                f"({HOURS_PER_DAY_LIMIT} giờ/ngày × số ngày × số người được giao)."
            )

    return errors


def _assignee_users(task):
    return list(task.assignees.all())


def assignable_members(project):
    return ProjectMember.objects.filter(
        project=project, user__in=eligible_project_users(project),
    ).exclude(role=ProjectMember.Role.VIEWER)


def locked_task(task):
    project = lock_project(task.project_id)
    current = Task.all_objects.select_for_update().filter(pk=task.pk, project=project, is_deleted=False).first()
    if not current:
        raise PermissionDenied("Công việc không còn khả dụng.")
    current.project = project
    return current


def _validate_task_details(task):
    if (
        task.task_type_id
        and not task.project.task_types.filter(pk=task.task_type_id, is_active=True).exists()
    ):
        raise ValidationError("Hãy chọn một loại công việc đang dùng trong dự án.")


def _validate_deadline(task, confirmed):
    if task.due_date and task.due_date > task.project.end_date and not confirmed:
        raise ValidationError("Hạn task vượt quá deadline dự án. Hãy xác nhận nếu vẫn muốn tiếp tục.")


@transaction.atomic
def create_task(actor, project, cleaned, assignee_ids=None, warn_deadline=False):
    project = lock_managed_project(project.pk, actor)
    status = initial_status(project)
    if cleaned.get("status") not in (None, status):
        raise ValidationError("Công việc mới phải dùng trạng thái khởi đầu của dự án.")
    task = Task(project=project, created_by=actor, **{**cleaned, "status": status})
    # Chưa nhập giờ ước tính thì lấy giờ mặc định của loại công việc (nếu có).
    if not task.estimated_hours and task.task_type_id and task.task_type.default_hours:
        task.estimated_hours = task.task_type.default_hours
    _validate_deadline(task, warn_deadline)
    _validate_task_details(task)
    task.full_clean(exclude={"legacy_status", "legacy_priority"})
    task.save()
    log_activity(
        actor,
        "task_created",
        f"{actor.get_display_name()} tạo {task.code}.",
        project=project,
        task=task,
    )
    if assignee_ids:
        assign_users(task, assignee_ids, actor)
    return task


@transaction.atomic
def assign_users(task, user_ids, actor):
    task = locked_task(task)
    if not can_manage_project(actor, task.project):
        raise PermissionDenied("Chỉ quản lý mới được giao việc.")
    user_ids = set(user_ids)
    current_ids = set(task.assignments.values_list("user_id", flat=True))
    new_ids = user_ids - current_ids
    eligible_ids = assignable_members(task.project).filter(user_id__in=new_ids).values("user_id")
    users = list(eligible_project_users(task.project).select_for_update().filter(pk__in=eligible_ids).order_by("pk"))
    if new_ids != {user.pk for user in users}:
        raise ValidationError("Chỉ giao việc cho thành viên đang hoạt động của dự án.")
    for user in users:
        TaskAssignment.objects.create(task=task, user=user, assigned_by=actor)
        log_activity(
            actor,
            "task_assigned",
            f"{actor.get_display_name()} giao {task.code} cho {user.get_display_name()}.",
            project=task.project,
            task=task,
        )
        notify(
            user,
            Notification.Type.TASK_ASSIGNED,
            "Bạn được giao nhiệm vụ",
            f"{actor.get_display_name()} đã giao {task.code} cho bạn.",
            task.get_absolute_url(),
        )
    stale = task.assignments.exclude(user_id__in=user_ids)
    removed_users = [a.user for a in stale.select_related("user")]
    stale.delete()
    for user in removed_users:
        log_activity(
            actor,
            "task_unassigned",
            f"{actor.get_display_name()} gỡ {user.get_display_name()} khỏi {task.code}.",
            project=task.project,
            task=task,
        )
        notify(
            user,
            Notification.Type.TASK_UNASSIGNED,
            "Bạn không còn được giao nhiệm vụ",
            f"{actor.get_display_name()} đã gỡ bạn khỏi {task.code}.",
            task.get_absolute_url(),
        )


TASK_FIELD_LABELS = {
    "title": "tiêu đề",
    "description": "mô tả",
    "priority": "mức ưu tiên",
    "task_type": "loại công việc",
    "start_date": "ngày bắt đầu",
    "due_date": "hạn hoàn thành",
    "estimated_hours": "số giờ ước tính",
    "progress": "tiến độ",
}


def _format_date(value):
    return value.strftime("%d/%m/%Y") if value else "—"


def _snapshot(task, fields):
    return {field: task.task_type_id if field == "task_type" else getattr(task, field) for field in fields}


def _announce_task_changes(task, actor, changed, old_due, recipients):
    """Ghi nhật ký và báo cho người đang được giao khi quản lý sửa thông tin nhiệm vụ."""
    if not changed:
        return
    labels = ", ".join(TASK_FIELD_LABELS[field] for field in changed)
    deadline_moved = "due_date" in changed
    deadline_text = f" Hạn mới: {_format_date(task.due_date)} (trước đó {_format_date(old_due)})." if deadline_moved else ""
    log_activity(
        actor,
        "deadline_changed" if deadline_moved else "task_updated",
        f"{actor.get_display_name()} cập nhật {task.code}: {labels}.{deadline_text}",
        project=task.project,
        task=task,
        old_value=old_due.isoformat() if deadline_moved and old_due else "",
        new_value=task.due_date.isoformat() if deadline_moved and task.due_date else "",
    )
    notify_users(
        recipients,
        Notification.Type.DEADLINE_CHANGED if deadline_moved else Notification.Type.TASK_UPDATED,
        "Hạn chót đã thay đổi" if deadline_moved else "Nhiệm vụ được cập nhật",
        f"{actor.get_display_name()} đã cập nhật {labels} của {task.code}.{deadline_text}",
        task.get_absolute_url(),
        exclude_user=actor,
    )


@transaction.atomic
def edit_task(task, actor, cleaned, assignee_ids, confirm_outside=False):
    task = locked_task(task)
    if not can_manage_project(actor, task.project):
        raise PermissionDenied("Chỉ quản lý mới được sửa công việc.")
    editable = ("title", "description", "task_type", "start_date", "due_date",
                "estimated_hours", "progress")
    before = _snapshot(task, editable)
    old_priority_id = task.priority_id
    previous_assignees = set(task.assignments.values_list("user_id", flat=True))
    if "priority" in cleaned:
        task.set_priority(cleaned["priority"], actor)
    for field in editable:
        setattr(task, field, cleaned[field])
    if task.task_type_id != before["task_type"]:
        _validate_task_details(task)
    _validate_deadline(task, confirm_outside)
    task.full_clean(exclude={"legacy_status", "legacy_priority"})
    task.save(update_fields=[*editable, "updated_at"])
    after = _snapshot(task, editable)
    changed = {field for field in editable if after[field] != before[field]}
    if task.priority_id != old_priority_id:
        changed.add("priority")
    changed = [field for field in TASK_FIELD_LABELS if field in changed]
    assign_users(task, assignee_ids, actor)
    # Chỉ báo người vẫn còn được giao; người mới nhận việc đã có thông báo "được giao nhiệm vụ".
    recipients = [
        assignment.user for assignment in task.assignments.select_related("user")
        if assignment.user_id in previous_assignees
    ]
    _announce_task_changes(task, actor, changed, before["due_date"], recipients)
    return task


@transaction.atomic
def delete_task(task, actor):
    task = locked_task(task)
    if not can_manage_project(actor, task.project):
        raise PermissionDenied("Chỉ quản lý mới được xóa nhiệm vụ.")
    project, code, title = task.project, task.code, task.title
    file_names = [d.file.name for d in task.documents.all() if d.file]
    storage = Document._meta.get_field("file").storage
    # Xóa vĩnh viễn nhiệm vụ cùng việc con, bình luận, tệp, lịch sử liên quan (xóa theo cascade).
    task.hard_delete()
    log_activity(actor, "task_deleted", f"{actor.get_display_name()} đã xóa nhiệm vụ {code} · {title}.", project=project)

    def _remove_files():
        for name in file_names:
            try:
                storage.delete(name)
            except Exception:
                logger.warning("Không xóa được tệp %s", name)

    transaction.on_commit(_remove_files)


@transaction.atomic
def update_task_status(task, new_status, actor, note="", expected_status_id=None):
    task = locked_task(task)
    task = Task.objects.with_current().select_for_update().filter(pk=task.pk).first()
    actor_permissions = workflow_actor(actor, task.project)
    if not actor_permissions[0] and not is_task_assignee(actor, task):
        raise PermissionDenied("Chỉ quản lý hoặc người được giao mới được đổi trạng thái.")
    old_status = task.status
    if old_status == new_status:
        return task
    if expected_status_id is not None and expected_status_id != old_status.pk:
        raise ValidationError("Trạng thái vừa thay đổi. Hãy tải lại trang rồi thử lại.")
    _, statuses, rules = workflow_configuration(task.project)
    if new_status not in allowed_targets(task, actor, statuses, rules, actor_permissions):
        raise ValidationError("Vai trò của bạn không được thực hiện bước chuyển này trong dự án.")
    if len(note) > 255:
        raise ValidationError("Ghi chú tối đa 255 ký tự.")
    task.set_status(new_status, actor)
    task.save(update_fields=["progress", "updated_at"])
    description = f"{actor.get_display_name()} thay đổi {task.code} từ {old_status.display_name} sang {new_status.display_name}."
    if note:
        description += f" Ghi chú: {note}"
    log_activity(
        actor,
        "task_status_changed",
        description,
        project=task.project,
        task=task,
        old_value=old_status.display_name if old_status else "",
        new_value=new_status.display_name,
    )
    if new_status.is_completed:
        notify_users(
            _assignee_users(task) + [task.created_by, task.project.owner],
            Notification.Type.TASK_COMPLETED,
            "Nhiệm vụ hoàn thành",
            f"{actor.get_display_name()} đã hoàn thành {task.code}.",
            task.get_absolute_url(),
            exclude_user=actor,
        )
    else:
        recipients = _assignee_users(task)
        if new_status.stage == Status.Stage.REVIEW:
            recipients.append(task.project.owner)
            recipients.extend(
                member.user for member in task.project.members.filter(role=ProjectMember.Role.MANAGER).select_related("user")
            )
        notify_users(
            recipients,
            Notification.Type.TASK_UPDATED,
            "Cập nhật trạng thái nhiệm vụ",
            f"{task.code} chuyển sang {new_status.display_name}.",
            task.get_absolute_url(),
            exclude_user=actor,
        )
    return task


@transaction.atomic
def auto_start_task(task, actor):
    """Tick việc con đầu tiên nghĩa là đã bắt đầu làm: chuyển nhiệm vụ từ "Mới" sang "Đang làm".

    Trả về trạng thái mới nếu có chuyển, ngược lại trả về None (đã qua giai đoạn Mới, hoặc dự án
    không bật trạng thái "Đang làm" trong luồng công việc).
    """
    task = Task.objects.with_current().select_for_update().filter(pk=task.pk).first()
    old_status = task.status
    if old_status is None or old_status.stage != Status.Stage.TODO:
        return None
    _, statuses, _ = workflow_configuration(task.project)
    target = next((s for s in statuses if s.stage == Status.Stage.ACTIVE), None)
    if target is None:
        return None
    task.set_status(target, actor)
    task.save(update_fields=["progress", "updated_at"])
    log_activity(
        actor,
        "task_status_changed",
        f"{actor.get_display_name()} hoàn thành việc con nên {task.code} tự chuyển từ "
        f"{old_status.display_name} sang {target.display_name}.",
        project=task.project,
        task=task,
        old_value=old_status.display_name,
        new_value=target.display_name,
    )
    return target


def add_comment(task, user, content):
    from tasks.models import TaskComment

    comment = TaskComment.objects.create(task=task, user=user, content=content.strip())
    log_activity(
        user,
        "task_commented",
        f"{user.get_display_name()} vừa bình luận trong {task.code}.",
        project=task.project,
        task=task,
    )
    notify_users(
        _assignee_users(task) + [task.created_by],
        Notification.Type.TASK_COMMENT,
        "Bình luận mới",
        f"{user.get_display_name()} vừa bình luận trong {task.code}.",
        task.get_absolute_url(),
        exclude_user=user,
    )
    return comment


@transaction.atomic
def save_document(uploaded_file, uploaded_by, project=None, task=None):
    if task:
        task = locked_task(task)
        if project and project.pk != task.project_id:
            raise ValidationError("Tài liệu và công việc phải thuộc cùng dự án.")
        project = task.project
    elif project:
        project = lock_project(project.pk)
    if project:
        if project.archived_at:
            raise PermissionDenied("Dự án đang ở chế độ chỉ xem.")
        if not can_contribute_project(uploaded_by, project):
            raise PermissionDenied("Người xem không được tải tài liệu lên dự án.")
    try:
        validate_upload_file(uploaded_file)
    except ValidationError:
        logger.warning("Rejected upload by user=%s name=%s", uploaded_by, uploaded_file.name)
        raise
    name, ext = os.path.splitext(uploaded_file.name)
    document = Document(
        name=name[:255],
        file=uploaded_file,
        original_name=uploaded_file.name[:255],
        file_type=ext.lower().lstrip("."),
        file_size=uploaded_file.size,
        project=project or (task.project if task else None),
        task=task,
        uploaded_by=uploaded_by,
    )
    document.save()
    log_activity(
        uploaded_by,
        "document_uploaded",
        f"{uploaded_by.get_display_name()} upload {document.original_name}.",
        project=document.project,
        task=task,
    )
    return document


def get_status_by_slug(slug):
    return Status.objects.get(scope="TASK", slug=slug)
