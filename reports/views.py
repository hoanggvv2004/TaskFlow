from django import forms
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.shortcuts import render, get_object_or_404

from core.permissions import can_view_project, is_admin
from projects.models import Project
from reports.services import export_csv, export_excel, export_pdf, group_rows, report_data, report_scope
from tasks.models import Task


TABLE_PAGE_SIZE = 5
FOCUS_OPTIONS = [
    ("overdue", "Quá hạn"), ("due_soon", "Hạn trong 3 ngày"), ("review", "Chờ duyệt"),
    ("rework", "Cần làm lại"), ("unassigned", "Chưa giao"), ("completed", "Đã duyệt"), ("all", "Tất cả"),
]


class ReportFilter(forms.Form):
    project = forms.ModelChoiceField(
        queryset=Project.objects.none(), required=False, empty_label="Mọi dự án",
        widget=forms.Select(attrs={"class": "form-select"}),
    )
    date_from = forms.DateField(required=False, label="Ngày tạo từ",
                               widget=forms.DateInput(attrs={"class": "form-control", "type": "date"}))
    date_to = forms.DateField(required=False, label="Ngày tạo đến",
                             widget=forms.DateInput(attrs={"class": "form-control", "type": "date"}))
    lifecycle = forms.ChoiceField(required=False, label="Vòng đời dự án", choices=[
        ("active", "Đang hoạt động"), ("archived", "Đã lưu trữ"), ("all", "Tất cả"),
    ], widget=forms.Select(attrs={"class": "form-select"}))

    def __init__(self, data, projects):
        super().__init__(data, label_suffix="")
        self.fields["project"].queryset = projects.order_by("name")

    def clean(self):
        data = super().clean()
        if data.get("date_from") and data.get("date_to") and data["date_from"] > data["date_to"]:
            self.add_error("date_to", "Ngày kết thúc phải từ ngày bắt đầu trở đi.")
        return data


@login_required
def reports_home(request, project_id=None):
    project = get_object_or_404(Project, pk=project_id) if project_id else None
    if project and not can_view_project(request.user, project):
        raise PermissionDenied("Bạn không có quyền xem báo cáo dự án.")
    personal = request.GET.get("scope") == "mine" and not is_admin(request.user)
    role, projects = report_scope(request.user, project, personal)
    team = role != "member"
    data = request.GET.copy()
    data.setdefault("lifecycle", "all" if project else "active")
    data.setdefault("date_from", data.get("from", ""))
    data.setdefault("date_to", data.get("to", ""))
    form = ReportFilter(data, projects)

    if form.is_valid():
        criteria = form.cleaned_data
        if criteria["project"]:
            projects = projects.filter(pk=criteria["project"].pk)
        if not project and criteria["lifecycle"] != "all":
            projects = projects.filter(archived_at__isnull=criteria["lifecycle"] != "archived")
        tasks = Task.objects.filter(project__in=projects)
        if criteria["date_from"]:
            tasks = tasks.filter(created_at__date__gte=criteria["date_from"])
        if criteria["date_to"]:
            tasks = tasks.filter(created_at__date__lte=criteria["date_to"])
    else:
        projects = projects.none()
        tasks = Task.objects.none()
    if not team:
        tasks = tasks.filter(assignments__user=request.user)
    tasks = tasks.with_current().select_related("project", "task_type").prefetch_related("assignees")
    focus_options = [option for option in FOCUS_OPTIONS if team or option[0] != "unassigned"]
    filtered_project = bool(form.is_valid() and form.cleaned_data["project"])
    focus = data.get("focus", "overdue")
    if focus not in dict(focus_options):
        focus = "overdue"
    queue = tasks.focused(focus, request.user).order_by("due_date", "pk")
    report = report_data(projects, tasks, team)
    export = data.get("export")
    if export and form.is_valid():
        if export in {"project-excel", "member-excel"}:
            if not team:
                raise PermissionDenied("Báo cáo tổng hợp dành cho quản lý.")
            if export == "project-excel":
                headers = ["Dự án", "Nhiệm vụ", "Đã duyệt", "Chờ duyệt", "Quá hạn", "Tỷ lệ duyệt"]
                rows = [(r["project"].name, r["total"], r["completed"], r["review"], r["overdue"], f"{r['rate']}%")
                        for r in report["project_rows"]]
            else:
                headers = ["Thành viên", "Được giao", "Đang mở", "Đã duyệt", "Quá hạn", "Giờ ước tính còn mở"]
                rows = [(r["user"].get_display_name(), r["total"], r["active"], r["completed"],
                         r["overdue"], r["estimated_hours"]) for r in report["member_rows"]]
            return export_excel(rows, headers, f"taskflow-{export}.xlsx")
        headers = ["Mã", "Nhiệm vụ", "Dự án", "Trạng thái", "Độ ưu tiên", "Hạn", "Tiến độ"]
        rows = [(t.code, t.title, t.project.code, t.status.display_name, t.priority.display_name,
                 t.due_date.isoformat() if t.due_date else "", t.progress) for t in queue]
        if export == "excel":
            return export_excel(rows, headers, "taskflow-tasks.xlsx")
        if export == "csv":
            return export_csv(rows, headers, "taskflow-tasks.csv")
        if export == "pdf":
            return export_pdf("TaskFlow Task Report", rows, headers, "taskflow-tasks.pdf")

    summary = report["summary"]
    cards = [
        ("all", "Tổng công việc", summary["total"], ""),
        ("overdue", "Quá hạn", summary["overdue"], "danger"),
        ("due_soon", "Hạn trong 3 ngày", summary["due_soon"], ""),
        ("review", "Chờ duyệt", summary["review"], ""),
        ("rework", "Cần làm lại", summary["rework"], ""),
        ("completed", "Đã duyệt", summary["completed"], ""),
    ]
    if team:
        cards.append(("unassigned", "Chưa giao", summary["unassigned"], ""))
    context = {
        **report, "cards": cards,
        "show_project_table": team and not project and not filtered_project,
        "project": project, "form": form, "report_role": role, "team": team, "personal": personal,
        "focus": focus, "focus_options": focus_options, "can_personalize": (team or personal) and not is_admin(request.user),
        "page": Paginator(queue, 10).get_page(request.GET.get("page")), "project_count": projects.count(),
        "archived_count": projects.filter(archived_at__isnull=False).count(),
    }
    context["admin_groups"] = role == "admin" and not project and not filtered_project
    tables = [("member", report["member_rows"]), ("project", report["project_rows"])]
    if context["admin_groups"]:
        tables += [
            ("department", group_rows(report["project_rows"], lambda p: p.department)),
            ("owner", group_rows(report["project_rows"], lambda p: p.owner)),
        ]
    for key, rows in tables:
        table_page = Paginator(rows, TABLE_PAGE_SIZE).get_page(request.GET.get(f"{key}_page"))
        context[f"{key}_page"] = table_page
        context[f"{key}_pad"] = range(TABLE_PAGE_SIZE - max(len(table_page.object_list), 1))
    if project:
        from projects.views import _detail_context

        context.update({**_detail_context(request, project, "reports"), **context})
    return render(request, "reports/index.html", context)
