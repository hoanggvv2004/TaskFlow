from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_GET

from core.permissions import can_manage_project
from projects.models import Project
from projects.views import _detail_context
from reports.services import workbook_response
from tasks.excel_import import build_template, import_rows, read_uploaded_rows


class TaskImportForm(forms.Form):
    file = forms.FileField(label="Tệp Excel (.xlsx)", widget=forms.ClearableFileInput(
        attrs={"class": "form-control", "accept": ".xlsx"}
    ))
    confirm_outside = forms.BooleanField(required=False, label="Cho phép hạn công việc vượt deadline dự án",
                                         widget=forms.CheckboxInput(attrs={"class": "form-check-input"}))


def _managed_project(request, project_id):
    project = get_object_or_404(Project, pk=project_id)
    if not can_manage_project(request.user, project):
        raise PermissionDenied("Chỉ quản lý dự án đang hoạt động mới được nhập công việc.")
    return project


@login_required
def project_task_import(request, project_id):
    project = _managed_project(request, project_id)
    form = TaskImportForm(request.POST or None, request.FILES or None)
    errors = []
    if request.method == "POST" and form.is_valid():
        try:
            digest, rows = read_uploaded_rows(form.cleaned_data["file"])
            count = import_rows(project, request.user, digest, rows, form.cleaned_data["confirm_outside"])
        except ValidationError as exc:
            errors = exc.messages
        else:
            messages.success(request, f"Đã nhập {count} công việc vào {project.code}.")
            return redirect("projects:tasks", project_id=project.pk)
    context = _detail_context(request, project, "tasks")
    context.update({"form": form, "errors": errors[:40], "error_count": len(errors)})
    return render(request, "projects/task_import.html", context)


@login_required
@require_GET
def project_task_template(request, project_id):
    project = _managed_project(request, project_id)
    return workbook_response(build_template(project), f"{project.code}-import-tasks.xlsx")
