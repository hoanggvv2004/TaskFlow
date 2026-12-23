from datetime import date, datetime
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from xml.etree.ElementTree import ParseError
from zipfile import BadZipFile, ZipFile

from django import forms
from django.core.exceptions import ValidationError
from django.db import transaction
from openpyxl import Workbook, load_workbook
from openpyxl.styles import Font, PatternFill
from openpyxl.utils import get_column_letter
from openpyxl.utils.exceptions import InvalidFileException

from activity.services import log_activity
from core.models import Priority
from projects.services import lock_managed_project
from tasks.models import TaskImport
from tasks.services import assignable_members, create_task, validate_task_schedule

HEADERS = ("title", "description", "type", "priority", "start_date", "due_date", "estimated_hours", "assignees")
MAX_ROWS = 500
MAX_FILE_SIZE = 5 * 1024 * 1024
MAX_UNPACKED_SIZE = 25 * 1024 * 1024
HOURS_FIELD = forms.DecimalField(
    required=False,
    max_digits=6,
    decimal_places=1,
    min_value=0,
    error_messages={
        "min_value": "Số giờ không được âm.",
        "max_digits": "Số giờ không được vượt quá 99.999,9 và chỉ được có tối đa một chữ số thập phân.",
        "max_decimal_places": "Số giờ không được vượt quá 99.999,9 và chỉ được có tối đa một chữ số thập phân.",
        "max_whole_digits": "Số giờ không được vượt quá 99.999,9 và chỉ được có tối đa một chữ số thập phân.",
    },
)
DATE_FIELD = forms.DateField(required=False, input_formats=["%Y-%m-%d", "%d/%m/%Y"])


def read_uploaded_rows(upload):
    if Path(upload.name).suffix.lower() != ".xlsx" or upload.size > MAX_FILE_SIZE:
        raise ValidationError("Chọn tệp .xlsx tối đa 5 MB.")
    content = upload.read(MAX_FILE_SIZE + 1)
    if len(content) > MAX_FILE_SIZE:
        raise ValidationError("Tệp vượt quá 5 MB.")
    try:
        with ZipFile(BytesIO(content)) as archive:
            files = archive.infolist()
            if len(files) > 250 or sum(item.file_size for item in files) > MAX_UNPACKED_SIZE:
                raise ValidationError("Tệp Excel quá lớn sau khi giải nén.")
        workbook = load_workbook(BytesIO(content), read_only=True, data_only=False, keep_links=False)
        try:
            if "Tasks" not in workbook.sheetnames:
                raise ValidationError("Thiếu trang tính Tasks. Hãy dùng mẫu của dự án.")
            sheet = workbook["Tasks"]
            if (sheet.max_row or 0) > MAX_ROWS + 1 or (sheet.max_column or 0) > 32:
                raise ValidationError("Trang tính Tasks phải nằm trong giới hạn 500 dòng dữ liệu.")
            rows = sheet.iter_rows(max_row=MAX_ROWS + 2)
            cells = next(rows, ())
            if tuple(cell.value for cell in cells[:len(HEADERS)]) != HEADERS or any(
                cell.value is not None for cell in cells[len(HEADERS):]
            ):
                raise ValidationError("Tiêu đề cột không khớp mẫu. Hãy giữ nguyên hàng đầu tiên.")
            result = []
            errors = []
            for line, cells in enumerate(rows, 2):
                if not any(cell.value is not None for cell in cells):
                    continue
                if line > MAX_ROWS + 1:
                    raise ValidationError("Mỗi tệp chỉ được có tối đa 500 dòng dữ liệu.")
                if any(cell.data_type in {"f", "e"} for cell in cells):
                    errors.append(f"Dòng {line} — Hãy thay công thức hoặc ô lỗi bằng giá trị.")
                elif any(cell.value is not None for cell in cells[len(HEADERS):]):
                    errors.append(f"Dòng {line} — Có dữ liệu ngoài các cột trong mẫu.")
                else:
                    values = [cell.value for cell in cells[:len(HEADERS)]]
                    values.extend([None] * (len(HEADERS) - len(values)))
                    result.append((line, dict(zip(HEADERS, values))))
        finally:
            workbook.close()
    except (BadZipFile, InvalidFileException, ParseError, OSError, ValueError, TypeError, KeyError, RuntimeError) as exc:
        raise ValidationError("Không đọc được tệp Excel. Hãy lưu lại dưới định dạng .xlsx và thử lại.") from exc
    if errors:
        raise ValidationError(errors)
    if not result:
        raise ValidationError("Trang tính Tasks chưa có công việc.")
    return sha256(content).hexdigest(), result


def _text(value):
    return str(value).strip() if value is not None else ""


def _date(value):
    if isinstance(value, datetime):
        return value.date()
    return value if isinstance(value, date) else DATE_FIELD.clean(value)


def parse_rows(project, rows, confirm_outside):
    priorities = {priority.slug.casefold(): priority for priority in Priority.objects.filter(scope="TASK")}
    task_types = {item.name.casefold(): item for item in project.task_types.filter(is_active=True)}
    members = {
        member.user.username.casefold(): member.user_id
        for member in assignable_members(project).select_related("user")
    }
    errors = []
    parsed = []
    for line, row in rows:
        try:
            title = _text(row["title"])
            if not title or len(title) > 255:
                raise ValidationError("title phải có từ 1 đến 255 ký tự.")
            priority_key = _text(row["priority"]).casefold() or "medium"
            if priority_key not in priorities:
                raise ValidationError(f"priority không hợp lệ ({priority_key}).")
            type_key = _text(row["type"]).casefold()
            if type_key and type_key not in task_types:
                raise ValidationError("type phải là tên loại công việc đang dùng trong dự án.")
            usernames = [name.strip().casefold() for name in _text(row["assignees"]).split(",") if name.strip()]
            invalid = sorted(set(usernames) - members.keys())
            if invalid:
                raise ValidationError(f"assignees không hợp lệ ({', '.join(invalid)}).")
            start, due = _date(row["start_date"]), _date(row["due_date"])
            estimated = HOURS_FIELD.clean(row["estimated_hours"]) or 0
            if not estimated and type_key:
                estimated = task_types[type_key].default_hours or 0
            schedule_errors = validate_task_schedule(
                project, start, due, estimated, 0, len(set(usernames)), confirm_outside
            )
            if schedule_errors:
                raise ValidationError(
                    [f"{field}: {message}" for field, message in schedule_errors.items()]
                )
            parsed.append((line, {
                "title": title, "description": _text(row["description"]), "priority": priorities[priority_key],
                "task_type": task_types.get(type_key), "start_date": start, "due_date": due,
                "estimated_hours": estimated,
            }, {members[name] for name in usernames}))
        except ValidationError as exc:
            errors.append(f"Dòng {line} — {' '.join(exc.messages)}")
    if errors:
        raise ValidationError(errors)
    return parsed


@transaction.atomic
def import_rows(project, actor, digest, rows, confirm_outside=False):
    project = lock_managed_project(project.pk, actor)
    if project.task_imports.filter(digest=digest).exists():
        raise ValidationError("Tệp này đã được nhập vào dự án.")
    tasks = parse_rows(project, rows, confirm_outside)
    for line, details, assignees in tasks:
        try:
            create_task(actor, project, details, assignees, warn_deadline=confirm_outside)
        except ValidationError as exc:
            raise ValidationError(f"Dòng {line} — {' '.join(exc.messages)}") from exc
    TaskImport.objects.create(project=project, digest=digest, task_count=len(tasks), imported_by=actor)
    log_activity(actor, "tasks_imported", f"Nhập {len(tasks)} công việc từ Excel vào {project.code}.", project=project)
    return len(tasks)


def build_template(project):
    workbook = Workbook()
    tasks = workbook.active
    tasks.title = "Tasks"
    tasks.append(HEADERS)
    tasks.freeze_panes = "B2"
    guide = workbook.create_sheet("Huong dan")
    guide.append(("Cột", "Giá trị", "Ví dụ"))
    guide.append(("title", "Bắt buộc, tối đa 255 ký tự", "Kiểm tra đăng nhập"))
    guide.append(("description", "Mô tả (tùy chọn)", "Kiểm tra đăng nhập với email"))
    guide.append(("type", "Tên loại đang dùng trong dự án (tùy chọn)", "Kiểm thử"))
    guide.append(("priority", "Mã ưu tiên. Để trống dùng medium.", "high"))
    guide.append(("start_date", "Ngày Excel, YYYY-MM-DD hoặc DD/MM/YYYY", "2026-12-01"))
    guide.append(("due_date", "Ngày Excel, YYYY-MM-DD hoặc DD/MM/YYYY", "2026-12-04"))
    guide.append(("estimated_hours", "Số giờ ước tính, tối đa một chữ số thập phân. Để trống thì lấy giờ mặc định của loại (nếu có).", 2.5))
    guide.append(("assignees", "Username, phân cách bằng dấu phẩy (tùy chọn)", "lan.pham,member"))
    guide.append(("Giới hạn", "500 dòng dữ liệu. Điền trong sheet Tasks. Mỗi dòng là một công việc."))

    values = workbook.create_sheet("Gia tri du an")
    values.append(("Mã ưu tiên", "Tên loại công việc", "Username có thể nhận việc"))
    from itertools import zip_longest

    for row in zip_longest(
        Priority.objects.filter(scope="TASK").values_list("slug", flat=True),
        project.task_types.filter(is_active=True).values_list("name", flat=True),
        assignable_members(project).order_by("user__username").values_list("user__username", flat=True),
    ):
        values.append(row)
        for cell in values[values.max_row]:
            if isinstance(cell.value, str):
                cell.data_type = "s"
    for sheet, widths in ((tasks, (34, 44, 26, 15, 16, 16, 20, 34)),
                          (guide, (24, 72, 38)), (values, (24, 34, 34))):
        for cell in sheet[1]:
            cell.font = Font(bold=True, color="FFFFFF")
            cell.fill = PatternFill("solid", fgColor="1E3A8A")
        for index, width in enumerate(widths, 1):
            sheet.column_dimensions[get_column_letter(index)].width = width
        sheet.sheet_view.showGridLines = False
    return workbook
