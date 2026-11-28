from django.conf import settings
from django.db.models import Prefetch

from core.permissions import can_view_own_department, is_admin
from projects.models import Project, ProjectMember
from core.models import Priority
from tasks.models import TaskType


def site_context(request):
    context = {
        "SITE_NAME": settings.SITE_NAME,
        "SITE_TAGLINE": settings.SITE_TAGLINE,
        "DEBUG": settings.DEBUG,
        "quick_projects": [],
        "quick_priorities": [],
    }
    user = getattr(request, "user", None)
    if user and user.is_authenticated:
        context["show_own_department"] = can_view_own_department(user)
        projects = Project.objects.filter(archived_at__isnull=True).prefetch_related(
            Prefetch("task_types", queryset=TaskType.objects.filter(is_active=True), to_attr="quick_types")
        )
        if not is_admin(user):
            projects = projects.filter(members__user=user, members__role__in=[ProjectMember.Role.OWNER, ProjectMember.Role.MANAGER])
        context["quick_projects"] = list(projects[:20])
        context["quick_priorities"] = Priority.objects.filter(scope="TASK")
    return context
