from datetime import timedelta
from secrets import token_urlsafe

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from accounts.models import Department, User
from core.models import Priority, Status
from projects.models import Project, ProjectMember
from projects.services import add_project_member, create_project
from tasks.services import create_task


class Command(BaseCommand):
    help = "Tạo hai phòng ban, tài khoản và dự án mẫu để demo phân công nội bộ."

    @transaction.atomic
    def handle(self, *args, **options):
        status, _ = Status.objects.get_or_create(
            scope="PROJECT", slug="active", defaults={"name": "Active"},
        )
        priority, _ = Priority.objects.get_or_create(
            scope="PROJECT", slug="medium", defaults={"name": "Medium"},
        )
        task_priority, _ = Priority.objects.get_or_create(
            scope="TASK", slug="medium", defaults={"name": "Medium"},
        )
        today = timezone.localdate()
        credentials = []

        for key, room_name, lead_name, staff_name, project_name, task_title in [
            ("kt", "Kỹ thuật", "Minh Anh", "Quang Huy", "Nâng cấp cổng khách hàng", "Kiểm tra màn hình đăng nhập"),
            ("mkt", "Marketing", "Thu Hà", "Bảo Ngọc", "Ra mắt cổng khách hàng", "Soạn nội dung giới thiệu"),
        ]:
            department, _ = Department.objects.get_or_create(
                name=f"{room_name} (Demo)",
            )
            people = {}
            for kind, name, role in [
                ("lead", lead_name, User.Role.PROJECT_MANAGER),
                ("deputy", f"Phó {lead_name}", User.Role.PROJECT_MANAGER),
                ("staff", staff_name, User.Role.MEMBER),
            ]:
                username = f"demo-{key}-{kind}"
                email = f"{username}@projecthub.local"
                user = User.all_objects.filter(username=username).first()
                if user is None:
                    password = token_urlsafe(12)
                    user = User.objects.create_user(
                        username, email, password, role=role, first_name=name, department=department,
                    )
                    credentials.append((username, password))
                if user.email != email or user.department_id != department.pk or user.is_deleted:
                    raise CommandError(f"Tài khoản {username} đang được dùng ngoài dữ liệu demo.")
                people[kind] = user

            lead, staff = people["lead"], people["staff"]
            if department.manager_id is None:
                department.manager = lead
                department.deputy = people["deputy"]
                department.save(update_fields=["manager", "deputy"])
            project = Project.objects.filter(department=department, owner=lead, name=project_name).first()
            if project is None:
                project = create_project(lead, {
                    "name": project_name, "department": department, "category": "Demo phòng ban",
                    "start_date": today, "end_date": today + timedelta(days=21),
                    "status": status, "priority": priority,
                })
                add_project_member(project, staff, ProjectMember.Role.MEMBER, lead)
                create_task(lead, project, {"title": task_title, "priority": task_priority,
                                            "due_date": today + timedelta(days=7)}, [staff.pk])
            self.stdout.write(f"{department.name} · {project.code} · {project.get_absolute_url()}")
        if credentials:
            for username, password in credentials:
                self.stdout.write(f"{username} / {password}")
        else:
            self.stdout.write("Dữ liệu demo đã có. Giữ mật khẩu các tài khoản hiện tại.")
