import csv
import io
import unicodedata
from collections import Counter
from datetime import timedelta
from pathlib import Path
from xml.sax.saxutils import escape

from django.http import HttpResponse
from django.utils import timezone
from openpyxl import Workbook
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.styles import ParagraphStyle
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import Paragraph, SimpleDocTemplate, Table

from core.permissions import is_admin, is_project_manager_role
from projects.models import Project, ProjectMember
from core.models import Status
from tasks.models import Task


def report_scope(user, project=None, personal=False):
    projects = Project.objects.with_current().select_related("owner", "department")
    if project:
        projects = projects.filter(pk=project.pk)
    if personal:
        return "member", projects if is_admin(user) else projects.filter(members__user=user)
    if is_admin(user):
        return "admin", projects
    managed = projects.filter(members__user=user, members__role__in=[ProjectMember.Role.OWNER, ProjectMember.Role.MANAGER])
    if (not project and is_project_manager_role(user)) or managed.exists():
        return "manager", managed
    return "member", projects.filter(members__user=user)


def report_data(projects, tasks, team):
    priority_counts = Counter()
    type_counts = Counter()
    project_rows = {p.pk: {"project": p, "total": 0, "completed": 0, "review": 0, "overdue": 0} for p in projects}
    member_rows = {}
    summary = {"total": 0, "completed": 0, "overdue": 0, "due_soon": 0, "review": 0, "rework": 0, "unassigned": 0}
    today = timezone.localdate()
    soon = today + timedelta(days=3)
    for task in tasks:
        stage = task.status.stage
        assignees = list(task.assignees.all()) if team else []
        overdue = bool(task.due_date and task.due_date < today and not task.status.is_closed)
        due_soon = bool(task.due_date and today <= task.due_date <= soon and not task.status.is_closed)
        reviewing = stage == Status.Stage.REVIEW
        priority_counts[task.priority.display_name] += 1
        type_counts[task.task_type.name if task.task_type_id else "Chưa phân loại"] += 1
        summary["total"] += 1
        summary["completed"] += task.is_completed
        summary["overdue"] += overdue
        summary["due_soon"] += due_soon
        summary["review"] += reviewing
        summary["rework"] += stage == Status.Stage.REWORK
        summary["unassigned"] += team and not task.status.is_closed and not assignees
        project_row = project_rows[task.project_id]
        project_row["total"] += 1
        project_row["completed"] += task.is_completed
        project_row["review"] += reviewing
        project_row["overdue"] += overdue
        for assignee in assignees:
            row = member_rows.setdefault(assignee.pk, {
                "user": assignee, "total": 0, "active": 0, "overdue": 0, "completed": 0, "estimated_hours": 0,
            })
            row["total"] += 1
            row["active"] += not task.status.is_closed
            row["overdue"] += overdue
            row["completed"] += task.is_completed
            if not task.status.is_closed:
                row["estimated_hours"] += task.estimated_hours

    for row in [summary, *project_rows.values(), *member_rows.values()]:
        row["rate"] = round(100 * row["completed"] / row["total"]) if row["total"] else 0
    return {
        "summary": summary,
        "project_rows": sorted(project_rows.values(), key=lambda row: (-row["overdue"], row["project"].name)),
        "member_rows": sorted(member_rows.values(), key=lambda row: (-row["overdue"], -row["active"])),
        "priority_rows": priority_counts.most_common(),
        "type_rows": type_counts.most_common(),
    }


def group_rows(project_rows, key):
    groups = {}
    for row in project_rows:
        obj = key(row["project"])
        group = groups.setdefault(obj.pk if obj else None, {
            "obj": obj, "projects": 0, "total": 0, "completed": 0, "review": 0, "overdue": 0,
        })
        group["projects"] += 1
        for field in ("total", "completed", "review", "overdue"):
            group[field] += row[field]
    for group in groups.values():
        group["rate"] = round(100 * group["completed"] / group["total"]) if group["total"] else 0
    return sorted(groups.values(), key=lambda g: (-g["overdue"], -g["total"]))


def export_excel(rows, headers, filename):
    workbook = Workbook()
    sheet = workbook.active
    sheet.append(headers)
    for index, row in enumerate(rows, 2):
        sheet.append(row)
        for cell in sheet[index]:
            if isinstance(cell.value, str):
                cell.data_type = "s"
    return workbook_response(workbook, filename)


def workbook_response(workbook, filename):
    buffer = io.BytesIO()
    workbook.save(buffer)
    buffer.seek(0)
    response = HttpResponse(
        buffer.getvalue(),
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
    response["Content-Disposition"] = f'attachment; filename="{filename}"'
    return response


def export_csv(rows, headers, filename):
    buffer = io.StringIO()
    buffer.write("\ufeff")
    writer = csv.writer(buffer)
    writer.writerow(headers)
    writer.writerows([
        "'" + value if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@")) else value
        for value in row
    ] for row in rows)
    response = HttpResponse(buffer.getvalue(), content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = f'attachment; filename="{filename}"'
    return response


def export_pdf(title, rows, headers, filename):
    buffer = io.BytesIO()
    font_name = "Helvetica"
    for path in (Path("C:/Windows/Fonts/arial.ttf"), Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf")):
        if path.is_file():
            font_name = "TaskFlow Unicode"
            if font_name not in pdfmetrics.getRegisteredFontNames():
                pdfmetrics.registerFont(TTFont(font_name, str(path)))
            break
    text_style = ParagraphStyle("Report text", fontName=font_name, fontSize=9, leading=12)
    heading = ParagraphStyle("Report title", parent=text_style, fontSize=16, leading=20, spaceAfter=16)

    def cell(value):
        value = str(value)
        if font_name == "Helvetica":
            value = unicodedata.normalize("NFKD", value.replace("đ", "d").replace("Đ", "D")).encode(
                "ascii", "ignore"
            ).decode("ascii")
        return Paragraph(escape(value), text_style)

    data = [[cell(value) for value in row] for row in [headers, *rows]]
    table = Table(data, colWidths=[90, 276, 84, 94, 61, 75, 60], repeatRows=1, style=[
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#E4EBF9")),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#F7F9FC")]),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
    ])
    SimpleDocTemplate(buffer, pagesize=landscape(A4), leftMargin=35, rightMargin=35).build([
        Paragraph(escape(title), heading), table,
    ])
    buffer.seek(0)
    response = HttpResponse(buffer.getvalue(), content_type="application/pdf")
    response["Content-Disposition"] = f'attachment; filename="{filename}"'
    return response
