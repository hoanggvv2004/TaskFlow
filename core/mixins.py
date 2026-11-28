from django.contrib.auth.mixins import LoginRequiredMixin, UserPassesTestMixin
from django.core.exceptions import PermissionDenied
from django.shortcuts import get_object_or_404

from core.permissions import can_manage_project, can_view_project, is_admin
from projects.models import Project


class AdminRequiredMixin(LoginRequiredMixin, UserPassesTestMixin):
    def test_func(self):
        return is_admin(self.request.user)

    def handle_no_permission(self):
        if self.request.user.is_authenticated:
            raise PermissionDenied("Bạn không có quyền truy cập khu vực quản trị.")
        return super().handle_no_permission()


class ProjectAccessMixin(LoginRequiredMixin):
    project_url_kwarg = "project_id"
    require_manage = False

    def dispatch(self, request, *args, **kwargs):
        self.project = get_object_or_404(Project, pk=kwargs.get(self.project_url_kwarg))
        if self.require_manage and not can_manage_project(request.user, self.project):
            raise PermissionDenied("Bạn không có quyền quản lý dự án này.")
        if not can_view_project(request.user, self.project):
            raise PermissionDenied("Bạn không thuộc dự án này.")
        return super().dispatch(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["project"] = self.project
        context["can_manage_project"] = can_manage_project(self.request.user, self.project)
        return context
