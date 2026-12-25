import re
import tempfile
from datetime import date, timedelta
from decimal import Decimal
from html import unescape
from io import BytesIO
from urllib.parse import parse_qs, urlsplit

from django.core.exceptions import PermissionDenied, ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from openpyxl import load_workbook

from accounts.models import User
from core.models import Priority, Status
from projects.models import ProjectMember
from projects.services import add_project_member, create_project
from tasks.forms import QuickTaskForm, TaskForm
from tasks.models import (
    Document,
    Task,
    TaskAssignment,
    SubTask,
    TaskComment,
    TaskImport,
    TaskPriority,
    TaskStatus,
    TaskTransition,
    TaskType,
)
from tasks.services import add_comment, assign_users, create_task, update_task_status
from tasks.workflow import save_configuration


def seed():
    Status.objects.get_or_create(scope="PROJECT", slug="active", defaults={"name": "Active", "sort_order": 1})
    Priority.objects.get_or_create(scope="PROJECT", slug="medium", defaults={"name": "Medium", "sort_order": 2})
    stage_map = {
        "todo": Status.Stage.TODO,
        "in-progress": Status.Stage.ACTIVE,
        "rework": Status.Stage.REWORK,
        "review": Status.Stage.REVIEW,
        "completed": Status.Stage.COMPLETED,
    }
    for slug, name, order in [
        ("todo", "To-do", 1),
        ("in-progress", "In Progress", 2),
        ("review", "Review", 3),
        ("completed", "Completed", 4),
        ("rework", "Rework", 5),
    ]:
        Status.objects.update_or_create(
            scope="TASK",
            slug=slug,
            defaults={"name": name, "sort_order": order, "stage": stage_map[slug]},
        )
    Priority.objects.get_or_create(scope="TASK", slug="high", defaults={"name": "High", "sort_order": 3})
    Priority.objects.get_or_create(scope="TASK", slug="medium", defaults={"name": "Medium", "sort_order": 2})


class AdminRouteRedirectTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_user(
            "admin", "admin@test.local", "Admin@123", role=User.Role.ADMIN
        )
        self.client.force_login(self.admin)

    def test_task_views_redirect_admin_to_dashboard(self):
        for route in ("tasks:mine", "tasks:calendar", "tasks:calendar_events"):
            with self.subTest(route=route):
                response = self.client.get(reverse(route))
                self.assertRedirects(
                    response,
                    reverse("dashboard:home"),
                    fetch_redirect_response=False,
                )

    def test_team_view_redirects_admin_to_user_management(self):
        response = self.client.get(reverse("accounts:team"))
        self.assertRedirects(
            response,
            reverse("accounts:admin_users"),
            fetch_redirect_response=False,
        )


class TaskWorkflowTests(TestCase):
    def setUp(self):
        seed()
        self.manager = User.objects.create_user(
            "manager", "manager@test.local", "Manager@123", role=User.Role.PROJECT_MANAGER, first_name="Lan"
        )
        self.member = User.objects.create_user("member", "member@test.local", "Member@123", role=User.Role.MEMBER, first_name="Bao")
        self.outsider = User.objects.create_user("out", "out@test.local", "Member@123", role=User.Role.MEMBER, first_name="Out")
        self.project = create_project(
            self.manager,
            {
                "name": "Customer CRM System",
                "description": "CRM",
                "category": "Internal",
                "start_date": date.today() - timedelta(days=5),
                "end_date": date.today() + timedelta(days=20),
                "status": Status.objects.get(scope="PROJECT", slug="active"),
                "priority": Priority.objects.get(scope="PROJECT", slug="medium"),
            },
        )
        add_project_member(self.project, self.member, ProjectMember.Role.MEMBER, self.manager)
        self.todo = Status.objects.get(scope="TASK", slug="todo")
        self.doing = Status.objects.get(scope="TASK", slug="in-progress")
        self.review = Status.objects.get(scope="TASK", slug="review")
        self.done = Status.objects.get(scope="TASK", slug="completed")
        self.priority = Priority.objects.get(scope="TASK", slug="high")
        self.task = create_task(
            self.manager,
            self.project,
            {
                "title": "Xây dựng đăng nhập",
                "description": "Auth",
                "status": self.todo,
                "priority": self.priority,
                "start_date": date.today(),
                "due_date": date.today() + timedelta(days=5),
                "estimated_hours": 8,
                "actual_hours": 0,
                "progress": 0,
            },
            [self.member.id],
        )

    def test_create_and_assign_task(self):
        self.assertTrue(self.task.code.startswith("TASK-"))
        self.assertTrue(self.task.assignments.filter(user=self.member).exists())

    def test_task_create_view_sets_initial_status_and_priority(self):
        self.client.force_login(self.manager)
        response = self.client.post(
            reverse("tasks:create") + "?project=%d" % self.project.pk,
            {
                "title": "Tạo qua form",
                "description": "Kiểm thử tạo task",
                "priority": self.priority.pk,
                "start_date": date.today().isoformat(),
                "due_date": (date.today() + timedelta(days=3)).isoformat(),
                "estimated_hours": "2",
                "actual_hours": "0",
                "progress": "0",
            },
        )
        self.assertEqual(response.status_code, 302)
        task = Task.objects.get(title="Tạo qua form")
        self.assertTrue(TaskStatus.objects.filter(task=task, status=self.todo, is_current=True).exists())
        self.assertTrue(TaskPriority.objects.filter(task=task, priority=self.priority, is_current=True).exists())

    def test_task_form_is_valid_for_new_instance(self):
        form = TaskForm(
            data={
                "title": "Task mới",
                "description": "",
                "priority": self.priority.pk,
                "start_date": date.today().isoformat(),
                "due_date": (date.today() + timedelta(days=3)).isoformat(),
                "estimated_hours": "1",
                "actual_hours": "0",
                "progress": "0",
            },
            project=self.project,
        )
        self.assertTrue(form.is_valid(), form.errors)

    def test_task_edit_displays_current_priority(self):
        self.client.force_login(self.manager)
        response = self.client.get(reverse("tasks:edit", args=[self.task.pk]))
        self.assertEqual(response.status_code, 200)
        form = response.context["form"]
        self.assertEqual(form.initial["priority"], self.priority.pk)
        self.assertIn(f'value="{self.priority.pk}" selected', str(form["priority"]))

    def test_task_edit_lists_each_assignee_once_and_selects_current_assignees(self):
        for title in ("Nhiệm vụ được giao thêm 1", "Nhiệm vụ được giao thêm 2"):
            create_task(self.manager, self.project, {"title": title, "priority": self.priority}, [self.member.pk])

        self.client.force_login(self.manager)
        response = self.client.get(reverse("tasks:edit", args=[self.task.pk]))
        self.assertEqual(response.status_code, 200)
        form = response.context["form"]
        member_link = self.project.members.get(user=self.member)
        listed_member_ids = list(
            form.fields["assignees"].queryset.filter(user=self.member).values_list("pk", flat=True)
        )
        self.assertEqual(listed_member_ids, [member_link.pk])
        self.assertEqual(form["assignees"].value(), [member_link.pk])

    def test_my_tasks_deadline_sort_puts_undated_and_closed_tasks_last(self):
        soon = create_task(
            self.manager,
            self.project,
            {
                "title": "Hạn gần",
                "status": self.todo,
                "priority": Priority.objects.get(scope="TASK", slug="medium"),
                "due_date": date.today() + timedelta(days=1),
            },
            [self.member.pk],
        )
        undated = create_task(
            self.manager,
            self.project,
            {"title": "Chưa có hạn", "status": self.todo, "priority": self.priority},
            [self.member.pk],
        )
        closed = create_task(
            self.manager,
            self.project,
            {
                "title": "Đã đóng",
                "status": self.todo,
                "priority": self.priority,
                "due_date": date.today() - timedelta(days=2),
            },
            [self.member.pk],
        )
        closed.set_status(self.done, self.manager)

        self.client.force_login(self.member)
        response = self.client.get(reverse("tasks:mine"))
        ordered_ids = [task.pk for task in response.context["page"].object_list]
        self.assertEqual(ordered_ids, [soon.pk, self.task.pk, undated.pk, closed.pk])
        self.assertEqual(response.context["sort"], "deadline")
        self.assertEqual(response.context["sort_label"], "deadline gần nhất")

    def test_my_tasks_supports_assigned_priority_and_default_fallback_sorts(self):
        medium = Priority.objects.get(scope="TASK", slug="medium")
        later = create_task(
            self.manager,
            self.project,
            {
                "title": "Giao gần đây, ưu tiên thường",
                "status": self.todo,
                "priority": medium,
                "due_date": date.today() + timedelta(days=10),
            },
            [self.member.pk],
        )
        now = timezone.now()
        TaskAssignment.objects.filter(task=self.task, user=self.member).update(
            assigned_at=now - timedelta(hours=10)
        )
        TaskAssignment.objects.filter(task=later, user=self.member).update(
            assigned_at=now - timedelta(hours=1)
        )
        self.client.force_login(self.member)

        priority_response = self.client.get(reverse("tasks:mine"), {"sort": "priority"})
        priority_ids = [task.pk for task in priority_response.context["page"].object_list]
        self.assertEqual(priority_ids[:2], [self.task.pk, later.pk])
        self.assertEqual(priority_response.context["sort_label"], "ưu tiên cao nhất")

        assigned_response = self.client.get(reverse("tasks:mine"), {"sort": "assigned"})
        assigned_ids = [task.pk for task in assigned_response.context["page"].object_list]
        self.assertEqual(assigned_ids[:2], [later.pk, self.task.pk])
        self.assertEqual(assigned_response.context["sort_label"], "mới được giao")

        invalid_response = self.client.get(reverse("tasks:mine"), {"sort": "unexpected"})
        self.assertEqual(invalid_response.context["sort"], "deadline")
        self.assertEqual(
            [task.pk for task in invalid_response.context["page"].object_list],
            [task.pk for task in self.client.get(reverse("tasks:mine")).context["page"].object_list],
        )

    def test_my_tasks_marks_assignments_from_last_48_hours(self):
        recent = create_task(
            self.manager,
            self.project,
            {
                "title": "Vừa được giao",
                "status": self.todo,
                "priority": self.priority,
                "due_date": date.today() + timedelta(days=2),
            },
            [self.member.pk],
        )
        stale = create_task(
            self.manager,
            self.project,
            {
                "title": "Giao từ lâu",
                "status": self.todo,
                "priority": self.priority,
                "due_date": date.today() + timedelta(days=3),
            },
            [self.member.pk],
        )
        now = timezone.now()
        TaskAssignment.objects.filter(task=self.task, user=self.member).update(
            assigned_at=now - timedelta(hours=49)
        )
        TaskAssignment.objects.filter(task=recent, user=self.member).update(
            assigned_at=now - timedelta(hours=47)
        )
        TaskAssignment.objects.filter(task=stale, user=self.member).update(
            assigned_at=now - timedelta(hours=49)
        )

        self.client.force_login(self.member)
        response = self.client.get(reverse("tasks:mine"))
        self.assertEqual(response.content.decode().count("Mới giao"), 1)
        self.assertIn(recent.code, response.content.decode())
        self.assertIn(stale.code, response.content.decode())

    def test_my_tasks_pagination_preserves_status_and_sort(self):
        medium = Priority.objects.get(scope="TASK", slug="medium")
        for index in range(10):
            create_task(
                self.manager,
                self.project,
                {"title": f"Task phân trang {index}", "status": self.todo, "priority": medium},
                [self.member.pk],
            )
        self.client.force_login(self.member)
        response = self.client.get(
            reverse("tasks:mine"),
            {"status": self.todo.pk, "sort": "priority"},
        )
        html = unescape(response.content.decode())
        page_two_link = re.search(r'href="([^"]*page=2[^"]*)"', html)
        self.assertIsNotNone(page_two_link)
        query = parse_qs(urlsplit(page_two_link.group(1)).query)
        self.assertEqual(query["status"], [str(self.todo.pk)])
        self.assertEqual(query["sort"], ["priority"])

    def test_my_tasks_filter_form_applies_selected_status_and_sort(self):
        other_status = create_task(
            self.manager,
            self.project,
            {"title": "Task trạng thái khác", "status": self.todo, "priority": self.priority},
            [self.member.pk],
        )
        other_status.set_status(self.doing, self.manager)
        self.client.force_login(self.member)

        response = self.client.get(
            reverse("tasks:mine"),
            {"status": self.todo.pk, "sort": "priority"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Trạng thái")
        self.assertContains(response, "Lọc</button>")
        self.assertNotContains(response, 'onchange="this.form.submit()"')
        html = unescape(response.content.decode())
        self.assertIn('id="id_status"', html)
        self.assertIn(f'value="{self.todo.pk}" selected', html)
        self.assertIn('value="priority" selected', html)
        listed_ids = [task.pk for task in response.context["page"].object_list]
        self.assertIn(self.task.pk, listed_ids)
        self.assertNotIn(other_status.pk, listed_ids)

    def test_task_forms_require_both_dates(self):
        task_data = {
            "title": "Task thiếu ngày",
            "description": "",
            "priority": self.priority.pk,
            "estimated_hours": "1",
            "actual_hours": "0",
            "progress": "0",
        }
        for field, message in (
            ("start_date", "Vui lòng nhập ngày bắt đầu."),
            ("due_date", "Vui lòng nhập hạn hoàn thành."),
        ):
            data = {
                **task_data,
                "start_date": date.today().isoformat(),
                "due_date": (date.today() + timedelta(days=1)).isoformat(),
            }
            data.pop(field)
            form = TaskForm(data=data, project=self.project)
            self.assertFalse(form.is_valid())
            self.assertEqual(form.errors[field], [message])

            quick_data = {
                "title": "Task nhanh thiếu ngày",
                "priority_id": self.priority.pk,
                "start_date": date.today().isoformat(),
                "due_date": (date.today() + timedelta(days=1)).isoformat(),
            }
            quick_data.pop(field)
            quick_form = QuickTaskForm(data=quick_data, project=self.project)
            self.assertFalse(quick_form.is_valid())
            self.assertEqual(quick_form.errors[field], [message])

    def test_task_form_validates_project_schedule_and_confirmation(self):
        base_data = {
            "title": "Task theo lịch dự án",
            "description": "",
            "priority": self.priority.pk,
            "start_date": self.project.start_date.isoformat(),
            "due_date": self.project.end_date.isoformat(),
            "estimated_hours": "1",
            "actual_hours": "0",
            "progress": "0",
        }
        before_project = TaskForm(
            data={**base_data, "start_date": (self.project.start_date - timedelta(days=1)).isoformat()},
            project=self.project,
        )
        self.assertFalse(before_project.is_valid())
        self.assertIn("Ngày bắt đầu không được trước ngày bắt đầu dự án", before_project.errors["start_date"][0])

        before_project_due = TaskForm(
            data={
                **base_data,
                "start_date": (self.project.start_date - timedelta(days=2)).isoformat(),
                "due_date": (self.project.start_date - timedelta(days=1)).isoformat(),
            },
            project=self.project,
        )
        self.assertFalse(before_project_due.is_valid())
        self.assertIn("Hạn hoàn thành không được trước ngày bắt đầu dự án", before_project_due.errors["due_date"][0])

        after_project = TaskForm(
            data={
                **base_data,
                "start_date": (self.project.end_date + timedelta(days=1)).isoformat(),
                "due_date": (self.project.end_date + timedelta(days=2)).isoformat(),
            },
            project=self.project,
        )
        self.assertFalse(after_project.is_valid())
        self.assertIn("Ngày bắt đầu không được sau ngày kết thúc dự án", after_project.errors["start_date"][0])

        reversed_dates = TaskForm(
            data={**base_data, "start_date": self.project.end_date.isoformat(),
                  "due_date": self.project.start_date.isoformat()},
            project=self.project,
        )
        self.assertFalse(reversed_dates.is_valid())
        self.assertIn("Hạn hoàn thành phải từ ngày bắt đầu trở đi", reversed_dates.errors["due_date"][0])

        late_due = self.project.end_date + timedelta(days=1)
        outside = TaskForm(
            data={**base_data, "due_date": late_due.isoformat()},
            project=self.project,
        )
        self.assertFalse(outside.is_valid())
        self.assertIn("Hạn task vượt quá deadline dự án", outside.errors["due_date"][0])

        confirmed = TaskForm(
            data={**base_data, "due_date": late_due.isoformat(), "confirm_outside_deadline": "on"},
            project=self.project,
        )
        self.assertTrue(confirmed.is_valid(), confirmed.errors)

        confirmed_start = TaskForm(
            data={
                **base_data,
                "start_date": late_due.isoformat(),
                "due_date": (late_due + timedelta(days=1)).isoformat(),
                "confirm_outside_deadline": "on",
            },
            project=self.project,
        )
        self.assertTrue(confirmed_start.is_valid(), confirmed_start.errors)

    def test_task_form_validates_hours_and_estimated_capacity(self):
        start = date.today()
        due = start + timedelta(days=1)
        base_data = {
            "title": "Task giới hạn giờ",
            "description": "",
            "priority": self.priority.pk,
            "start_date": start.isoformat(),
            "due_date": due.isoformat(),
            "estimated_hours": "48",
            "actual_hours": "0",
            "progress": "0",
        }
        for field in ("estimated_hours",):
            form = TaskForm(data={**base_data, field: "-1"}, project=self.project)
            self.assertFalse(form.is_valid())
            self.assertEqual(form.errors[field], ["Số giờ không được âm."])

        too_many_hours = TaskForm(
            data={**base_data, "estimated_hours": "48.5"},
            project=self.project,
        )
        self.assertFalse(too_many_hours.is_valid())
        self.assertIn("không được vượt quá 48 giờ", too_many_hours.errors["estimated_hours"][0])

        add_project_member(self.project, self.outsider, ProjectMember.Role.MEMBER, self.manager)
        assigned_data = {
            **base_data,
            "estimated_hours": "96",
            "assignees": [
                ProjectMember.objects.get(project=self.project, user=user).pk
                for user in (self.member, self.outsider)
            ],
        }
        assigned = TaskForm(data=assigned_data, project=self.project)
        self.assertTrue(assigned.is_valid(), assigned.errors)

        self.assertNotIn("actual_hours", TaskForm(project=self.project).fields)

    def test_only_assignee_can_toggle_subtask(self):
        from tasks.models import SubTask

        item = SubTask.objects.create(task=self.task, title="Việc con", created_by=self.manager)
        url = reverse("tasks:ajax_subtask_toggle", args=[item.pk])
        assign_users(self.task, [self.member.id], self.manager)
        self.client.force_login(self.manager)
        self.assertEqual(self.client.post(url).status_code, 403)
        self.client.force_login(self.member)
        self.assertEqual(self.client.post(url).status_code, 200)
        item.refresh_from_db()
        self.assertTrue(item.is_completed)

    def test_assignee_updates_actual_hours_but_outsider_cannot(self):
        url = reverse("tasks:update_hours", args=[self.task.pk])
        assign_users(self.task, [self.member.id], self.manager)
        self.client.force_login(self.member)
        self.client.post(url, {"actual_hours": "100000"})
        self.task.refresh_from_db()
        self.assertEqual(self.task.actual_hours, 0)
        self.client.post(url, {"actual_hours": "6.5"})
        self.task.refresh_from_db()
        self.assertEqual(str(self.task.actual_hours), "6.5")
        self.client.force_login(self.outsider)
        self.assertEqual(self.client.post(url, {"actual_hours": "1"}).status_code, 403)

    def test_cannot_assign_outsider(self):
        from django.core.exceptions import ValidationError

        with self.assertRaises(ValidationError):
            assign_users(self.task, [self.outsider.id], self.manager)

    def test_due_date_outside_project_requires_confirm(self):
        from django.core.exceptions import ValidationError

        with self.assertRaises(ValidationError):
            create_task(
                self.manager,
                self.project,
                {
                    "title": "Late task",
                    "description": "",
                    "status": self.todo,
                    "priority": self.priority,
                    "due_date": self.project.end_date + timedelta(days=3),
                    "progress": 0,
                },
            )

    def test_update_status_and_progress_rules(self):
        update_task_status(self.task, self.doing, self.member)
        self.task.refresh_from_db()
        self.assertEqual(self.task.status.slug, "in-progress")
        with self.assertRaises(ValidationError):
            update_task_status(self.task, self.done, self.manager)
        update_task_status(self.task, self.review, self.member)
        with self.assertRaises(ValidationError):
            update_task_status(self.task, self.done, self.member)
        update_task_status(self.task, self.done, self.manager)
        self.task.refresh_from_db()
        self.assertEqual(self.task.progress, 100)
        update_task_status(self.task, Status.objects.get(scope="TASK", slug="rework"), self.manager, "Bổ sung ví dụ")
        self.task.refresh_from_db()
        self.assertLess(self.task.progress, 100)
        last_log = self.task.activity_logs.filter(action="task_status_changed").first()
        self.assertIn("Ghi chú: Bổ sung ví dụ", last_log.description)

    def test_unassigned_member_cannot_move_task(self):
        add_project_member(self.project, self.outsider, ProjectMember.Role.MEMBER, self.manager)
        with self.assertRaises(PermissionDenied):
            update_task_status(self.task, self.doing, self.outsider)

    def test_form_edit_does_not_set_status(self):
        self.client.force_login(self.manager)
        response = self.client.post(reverse("tasks:edit", args=[self.task.pk]), {
            "title": "Tên mới", "priority": self.priority.pk, "status": self.done.pk,
            "start_date": self.task.start_date.isoformat(), "due_date": self.task.due_date.isoformat(),
            "estimated_hours": "8", "actual_hours": "0", "progress": "40",
        })
        self.assertEqual(response.status_code, 302)
        self.task.refresh_from_db()
        self.assertEqual(self.task.status, self.todo)
        self.assertEqual(self.task.title, "Tên mới")

    def test_workflow_configuration_from_project_settings(self):
        self.client.force_login(self.manager)
        url = reverse("projects:workflow", args=[self.project.pk])
        self.assertContains(self.client.get(url), "Lưu luồng công việc")
        self.client.post(url, {"action": "status", "name": "Đang thiết kế", "color": "#2359ff",
                               "stage": Status.Stage.ACTIVE, "sort_order": 10})
        custom = self.project.custom_task_statuses.get(name="Đang thiết kế")
        response = self.client.post(url, {
            "action": "workflow", "statuses": [self.todo.pk, custom.pk], "initial": self.todo.pk,
            "form-TOTAL_FORMS": 1, "form-INITIAL_FORMS": 0,
            "form-0-source": self.todo.pk, "form-0-target": custom.pk, "form-0-role": TaskTransition.Role.ASSIGNEE,
        })
        self.assertEqual(response.status_code, 302)
        with self.assertRaises(ValidationError):
            update_task_status(self.task, self.doing, self.member)
        update_task_status(self.task, custom, self.member)
        self.assertContains(self.client.get(reverse("projects:kanban", args=[self.project.pk])), "Đang thiết kế")
        with self.assertRaises(ValidationError):
            save_configuration(self.project, self.manager, self.todo, [self.todo], [])

    def test_excel_template_import_and_retry(self):
        self.client.force_login(self.manager)
        task_type = TaskType.objects.create(project=self.project, name="Kiểm thử")
        response = self.client.get(reverse("projects:task_template", args=[self.project.pk]))
        workbook = load_workbook(BytesIO(response.content))
        self.assertEqual(workbook["Gia tri du an"]["B2"].value, task_type.name)
        start = date.today().isoformat()
        due = (date.today() + timedelta(days=2)).isoformat()
        workbook["Tasks"].append(("Review đăng nhập", "Đối chiếu", task_type.name, "high", start, due, 2.5, self.member.username))
        workbook["Tasks"].append(("Dòng thiếu ngày", None, None, "high", None, due, 1, None))
        workbook["Tasks"].append(("Giờ không hợp lệ", None, None, "high", start, due, -1, None))

        def upload():
            buffer = BytesIO()
            workbook.save(buffer)
            return SimpleUploadedFile("tasks.xlsx", buffer.getvalue())

        url = reverse("projects:task_import", args=[self.project.pk])
        response = self.client.post(url, {"file": upload()})
        self.assertContains(response, "Dòng 3")
        self.assertContains(response, "Vui lòng nhập ngày bắt đầu.")
        self.assertContains(response, "Dòng 4")
        self.assertContains(response, "Số giờ không được âm.")
        self.assertEqual(self.project.tasks.count(), 1)
        workbook["Tasks"].delete_rows(3, 2)
        fixed = upload().read()
        self.assertEqual(self.client.post(url, {"file": SimpleUploadedFile("tasks.xlsx", fixed)}).status_code, 302)
        self.assertContains(self.client.post(url, {"file": SimpleUploadedFile("tasks.xlsx", fixed)}), "đã được nhập")
        imported = self.project.tasks.get(title="Review đăng nhập")
        self.assertEqual(imported.status, self.todo)
        self.assertEqual(imported.task_type, task_type)
        self.assertTrue(imported.assignments.filter(user=self.member).exists())
        self.assertEqual(TaskImport.objects.get(project=self.project).task_count, 1)
        self.client.force_login(self.member)
        self.assertEqual(self.client.get(url).status_code, 403)

    def test_member_report_and_export_only_include_assigned_tasks(self):
        secret = create_task(self.manager, self.project, {"title": "Việc chưa giao", "priority": self.priority})
        self.task.due_date = date.today() - timedelta(days=1)
        self.task.save()
        self.client.force_login(self.member)
        response = self.client.get(reverse("projects:reports", args=[self.project.pk]), {"focus": "all"})
        self.assertContains(response, self.task.title)
        self.assertNotContains(response, secret.title)
        self.assertNotContains(response, "Tải công việc theo thành viên")
        response = self.client.get(reverse("reports:home"), {"focus": "all", "export": "csv"})
        self.assertContains(response, self.task.code)
        self.assertNotContains(response, secret.code)
        response = self.client.get(reverse("reports:home"), {"focus": "all", "export": "pdf"})
        self.assertTrue(response.content.startswith(b"%PDF-"))
        self.client.force_login(self.manager)
        response = self.client.get(reverse("reports:home"))
        self.assertContains(response, self.task.title)
        self.assertNotContains(response, secret.title)

    def test_quick_create_resolves_type_for_selected_project(self):
        self.client.force_login(self.manager)
        task_type = TaskType.objects.create(project=self.project, name="Kiểm thử")
        data = {"title": "Việc tạo nhanh", "project_id": self.project.pk,
                "priority_id": self.priority.pk, "task_type": task_type.pk,
                "start_date": date.today().isoformat(),
                "due_date": (date.today() + timedelta(days=3)).isoformat()}
        self.assertEqual(self.client.post(reverse("tasks:quick_create"), data).status_code, 302)
        task = Task.objects.get(title="Việc tạo nhanh")
        self.assertEqual(task.task_type, task_type)
        self.assertEqual(task.status, self.todo)

    def test_manager_report_is_limited_to_managed_projects(self):
        other = User.objects.create_user("other_owner", "owner@test.local", "Test@123", role=User.Role.PROJECT_MANAGER)
        unrelated = create_project(other, {
            "name": "Dự án cộng tác", "start_date": self.project.start_date, "end_date": self.project.end_date,
            "status": self.project.status, "priority": self.project.priority,
        })
        add_project_member(unrelated, self.manager, ProjectMember.Role.MEMBER, other)
        task = create_task(other, unrelated, {"title": "Việc dự án cộng tác", "priority": self.priority}, [self.manager.pk])
        self.client.force_login(self.manager)
        report = reverse("reports:home")
        self.assertNotContains(self.client.get(report, {"focus": "all"}), task.title)
        self.assertContains(self.client.get(report, {"focus": "all", "scope": "mine"}), task.title)

    def test_kanban_permission_outsider(self):
        self.client.force_login(self.outsider)
        response = self.client.post(
            reverse("tasks:ajax_status", args=[self.task.id]),
            data='{"status_id": %s}' % self.doing.id,
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 403)

    def test_member_can_change_own_task_status(self):
        self.client.force_login(self.member)
        response = self.client.post(
            reverse("tasks:ajax_status", args=[self.task.id]),
            data='{"status_id": %s}' % self.doing.id,
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200)
        self.task.refresh_from_db()
        self.assertEqual(self.task.status.slug, "in-progress")

    def test_manager_can_delete_individual_subtask_item(self):
        self.client.force_login(self.manager)
        keep = SubTask.objects.create(task=self.task, title="Giữ hạng mục này", is_completed=True)
        response = self.client.post(reverse("tasks:ajax_subtask_add", args=[self.task.pk]), {"title": "Mục cần xóa"})
        item_id = response.json()["id"]
        url = reverse("tasks:ajax_subtask_delete", args=[item_id])
        self.assertIn(url, response.json()["html"])
        self.assertEqual(self.client.get(url).status_code, 405)
        self.assertTrue(self.client.post(url).json()["success"])
        self.assertFalse(SubTask.objects.filter(pk=item_id).exists())
        self.assertTrue(SubTask.objects.filter(pk=keep.pk, is_completed=True).exists())

    def test_member_cannot_add_subtask(self):
        self.client.force_login(self.member)
        response = self.client.post(
            reverse("tasks:ajax_subtask_add", args=[self.task.pk]),
            {"title": "Không được thêm"},
        )
        self.assertEqual(response.status_code, 403)
        self.assertFalse(SubTask.objects.filter(task=self.task).exists())

    def test_member_cannot_delete_subtask(self):
        item = SubTask.objects.create(task=self.task, title="Không được xóa")
        self.client.force_login(self.member)
        response = self.client.post(reverse("tasks:ajax_subtask_delete", args=[item.pk]))
        self.assertEqual(response.status_code, 403)
        self.assertTrue(SubTask.objects.filter(pk=item.pk).exists())

    def test_member_can_toggle_subtask(self):
        item = SubTask.objects.create(task=self.task, title="Có thể tích")
        self.client.force_login(self.member)
        response = self.client.post(reverse("tasks:ajax_subtask_toggle", args=[item.pk]))
        self.assertEqual(response.status_code, 200)
        item.refresh_from_db()
        self.assertTrue(item.is_completed)

    def test_task_type_default_hours_fill_when_hours_missing(self):
        from tasks.services import create_task

        task_type = TaskType.objects.create(project=self.project, name="Kiểm thử", default_hours=Decimal("4.5"))
        base = {
            "title": "Việc có loại", "priority": self.priority, "task_type": task_type,
            "start_date": self.project.start_date, "due_date": self.project.start_date + timedelta(days=3),
        }
        filled = create_task(self.manager, self.project, dict(base))
        self.assertEqual(filled.estimated_hours, Decimal("4.5"))
        explicit = create_task(self.manager, self.project, {**base, "estimated_hours": Decimal("2")})
        self.assertEqual(explicit.estimated_hours, Decimal("2"))
        no_type = create_task(self.manager, self.project, {**base, "task_type": None})
        self.assertEqual(no_type.estimated_hours, 0)

    def test_task_type_form_saves_default_hours_and_rejects_negative(self):
        from tasks.forms import TaskTypeForm

        form = TaskTypeForm({"name": "Họp", "default_hours": "1.5"})
        self.assertTrue(form.is_valid())
        self.assertFalse(TaskTypeForm({"name": "Họp", "default_hours": "-1"}).is_valid())
        self.assertTrue(TaskTypeForm({"name": "Họp", "default_hours": ""}).is_valid())

    def test_ticking_subtask_moves_new_task_to_in_progress(self):
        item = SubTask.objects.create(task=self.task, title="Bước đầu")
        other = SubTask.objects.create(task=self.task, title="Bước hai")
        assign_users(self.task, [self.member.id], self.manager)
        self.client.force_login(self.member)
        self.assertEqual(Task.objects.with_current().get(pk=self.task.pk).current_stage, "todo")
        data = self.client.post(reverse("tasks:ajax_subtask_toggle", args=[item.pk])).json()
        self.assertTrue(data["status_changed"])
        self.assertEqual(Task.objects.with_current().get(pk=self.task.pk).current_stage, "in-progress")
        # Tick tiếp, hoặc bỏ tick, không đổi trạng thái thêm lần nữa.
        data = self.client.post(reverse("tasks:ajax_subtask_toggle", args=[other.pk])).json()
        self.assertFalse(data["status_changed"])

    def test_unticking_subtask_does_not_change_status(self):
        item = SubTask.objects.create(task=self.task, title="Bước đầu")
        assign_users(self.task, [self.member.id], self.manager)
        self.client.force_login(self.member)
        url = reverse("tasks:ajax_subtask_toggle", args=[item.pk])
        self.client.post(url)
        self.client.post(url)
        self.assertEqual(Task.objects.with_current().get(pk=self.task.pk).current_stage, "in-progress")

    def test_subtask_records_completer_and_locks_after_done(self):
        item = SubTask.objects.create(task=self.task, title="Có dấu vết")
        assign_users(self.task, [self.member.id], self.manager)
        url = reverse("tasks:ajax_subtask_toggle", args=[item.pk])
        self.client.force_login(self.member)
        data = self.client.post(url).json()
        item.refresh_from_db()
        self.assertEqual(item.completed_by, self.member)
        self.assertIsNotNone(item.completed_at)
        self.assertIn(self.member.get_display_name(), data["completer"])
        # Quản lý không phải người được giao thì không bỏ tick được.
        self.client.force_login(self.manager)
        self.assertEqual(self.client.post(url).status_code, 403)
        # Người được giao khác cũng không bỏ tick phần của người khác.
        other = type(self.member).objects.create_user(username="other_assignee", password="x")
        from projects.models import ProjectMember
        ProjectMember.objects.create(project=self.project, user=other, role=ProjectMember.Role.MEMBER)
        assign_users(self.task, [self.member.id, other.id], self.manager)
        self.client.force_login(other)
        self.assertEqual(self.client.post(url).status_code, 403)
        item.refresh_from_db()
        self.assertTrue(item.is_completed)
        # Chính người đã tick thì bỏ tick được.
        self.client.force_login(self.member)
        self.assertEqual(self.client.post(url).status_code, 200)
        item.refresh_from_db()
        self.assertFalse(item.is_completed)
        self.assertIsNone(item.completed_by)

    def test_subtask_controls_are_limited_to_project_managers(self):
        item = SubTask.objects.create(task=self.task, title="Hạng mục")
        subtask_form = "id=\"subtaskForm\""
        delete_url = reverse("tasks:ajax_subtask_delete", args=[item.pk])

        self.client.force_login(self.member)
        member_response = self.client.get(self.task.get_absolute_url())
        self.assertNotContains(member_response, subtask_form)
        self.assertNotContains(member_response, delete_url)

        self.client.force_login(self.manager)
        manager_response = self.client.get(self.task.get_absolute_url())
        self.assertContains(manager_response, subtask_form)
        self.assertContains(manager_response, delete_url)

    def test_subtask_delete_requires_write_access_to_task(self):
        add_project_member(self.project, self.outsider, ProjectMember.Role.MEMBER, self.manager)
        item = SubTask.objects.create(task=self.task, title="Không xóa")
        url = reverse("tasks:ajax_subtask_delete", args=[item.pk])
        self.client.force_login(self.outsider)
        self.assertNotContains(self.client.get(self.task.get_absolute_url()), url)
        self.assertEqual(self.client.post(url).status_code, 403)
        self.client.force_login(self.manager)
        self.client.post(reverse("projects:archive", args=[self.project.pk]))
        self.assertNotContains(self.client.get(self.task.get_absolute_url()), url)
        self.assertEqual(self.client.post(url).status_code, 403)
        self.assertTrue(SubTask.objects.filter(pk=item.pk).exists())

    def test_comment_creates_record(self):
        comment = add_comment(self.task, self.member, "Đã bắt đầu triển khai.")
        self.assertEqual(TaskComment.objects.filter(pk=comment.pk).count(), 1)

    def test_member_cannot_edit_foreign_task(self):
        self.client.force_login(self.member)
        response = self.client.get(reverse("tasks:edit", args=[self.task.id]))
        self.assertEqual(response.status_code, 403)

    def test_deadline_badges(self):
        self.task.due_date = date.today() + timedelta(days=2)
        self.task.status = self.todo
        self.task.save()
        self.assertTrue(self.task.is_due_soon)
        self.task.due_date = date.today() - timedelta(days=1)
        self.task.save()
        self.assertTrue(self.task.is_overdue)


class BusinessRuleFixTests(TestCase):
    """Viewer không tải tài liệu, sửa nhiệm vụ có nhật ký/thông báo, việc đã đóng bị khóa, nhắc hạn."""

    def setUp(self):
        TaskWorkflowTests.setUp(self)
        self.viewer = User.objects.create_user("viewer", "viewer@test.local", "Member@123", first_name="Xem")
        add_project_member(self.project, self.viewer, ProjectMember.Role.VIEWER, self.manager)
        self.media = tempfile.TemporaryDirectory()
        self.addCleanup(self.media.cleanup)

    def _upload(self, user):
        from django.test import override_settings

        self.client.force_login(user)
        with override_settings(MEDIA_ROOT=self.media.name):
            return self.client.post(
                reverse("projects:documents", args=[self.project.pk]),
                {"file": SimpleUploadedFile("bien_ban.pdf", b"0" * 64)},
            )

    def test_viewer_cannot_upload_project_document(self):
        self.client.force_login(self.viewer)
        page = self.client.get(reverse("projects:documents", args=[self.project.pk]))
        self.assertNotContains(page, "Tải lên tài liệu")
        self.assertEqual(self._upload(self.viewer).status_code, 403)
        self.assertFalse(Document.objects.exists())
        self.assertEqual(self._upload(self.member).status_code, 302)
        self.assertEqual(Document.objects.count(), 1)

    def _edit(self, **changes):
        from tasks.services import edit_task

        cleaned = {
            "title": self.task.title, "description": self.task.description, "priority": self.priority,
            "task_type": None, "start_date": self.task.start_date, "due_date": self.task.due_date,
            "estimated_hours": self.task.estimated_hours, "progress": self.task.progress, **changes,
        }
        return edit_task(self.task, self.manager, cleaned, [self.member.id])

    def test_edit_task_logs_and_notifies_assignees(self):
        from activity.models import ActivityLog
        from notifications.models import Notification

        old_due = self.task.due_date
        self._edit()
        self.assertFalse(ActivityLog.objects.filter(task=self.task, action__in=["task_updated", "deadline_changed"]).exists())
        self.assertFalse(Notification.objects.filter(user=self.member, type=Notification.Type.TASK_UPDATED).exists())

        self._edit(title="Đăng nhập bằng email")
        log = ActivityLog.objects.get(task=self.task, action="task_updated")
        self.assertIn("tiêu đề", log.description)
        self.assertTrue(Notification.objects.filter(user=self.member, type=Notification.Type.TASK_UPDATED).exists())

        new_due = old_due + timedelta(days=2)
        self._edit(title="Đăng nhập bằng email", due_date=new_due)
        log = ActivityLog.objects.get(task=self.task, action="deadline_changed")
        self.assertEqual((log.old_value, log.new_value), (old_due.isoformat(), new_due.isoformat()))
        note = Notification.objects.get(user=self.member, type=Notification.Type.DEADLINE_CHANGED)
        self.assertIn(new_due.strftime("%d/%m/%Y"), note.message)
        # Người sửa (quản lý) không tự nhận thông báo của chính mình.
        self.assertFalse(Notification.objects.filter(
            user=self.manager, type__in=[Notification.Type.TASK_UPDATED, Notification.Type.DEADLINE_CHANGED]).exists())

    def test_closed_task_locks_subtasks_and_actual_hours(self):
        from tasks.models import SubTask

        item = SubTask.objects.create(task=self.task, title="Viết test", created_by=self.manager)
        self.task.set_status(self.done)
        self.client.force_login(self.member)
        response = self.client.post(reverse("tasks:ajax_subtask_toggle", args=[item.pk]))
        self.assertEqual(response.status_code, 400)
        self.assertIn("đã đóng", response.json()["message"])
        item.refresh_from_db()
        self.assertFalse(item.is_completed)
        self.client.post(reverse("tasks:update_hours", args=[self.task.pk]), {"actual_hours": "3"})
        self.task.refresh_from_db()
        self.assertEqual(self.task.actual_hours, 0)

        self.client.force_login(self.manager)
        self.assertEqual(self.client.post(reverse("tasks:ajax_subtask_add", args=[self.task.pk]), {"title": "Thêm"}).status_code, 400)
        self.assertEqual(self.client.post(reverse("tasks:ajax_subtask_delete", args=[item.pk])).status_code, 400)
        self.assertTrue(SubTask.objects.filter(pk=item.pk).exists())

        # Mở lại (Cần làm lại) thì sửa được như cũ.
        self.task.set_status(Status.objects.get(scope="TASK", slug="rework"))
        self.client.force_login(self.member)
        self.assertEqual(self.client.post(reverse("tasks:ajax_subtask_toggle", args=[item.pk])).status_code, 200)

    def test_due_reminders(self):
        from notifications.models import Notification
        from notifications.services import send_due_reminders

        Task.objects.filter(pk=self.task.pk).update(due_date=date.today() + timedelta(days=2))
        late = create_task(self.manager, self.project, {
            "title": "Việc trễ", "priority": self.priority,
            "start_date": date.today() - timedelta(days=4), "due_date": date.today() + timedelta(days=1),
        }, [self.member.id])
        Task.objects.filter(pk=late.pk).update(due_date=date.today() - timedelta(days=2))
        far = create_task(self.manager, self.project, {
            "title": "Còn xa", "priority": self.priority,
            "start_date": date.today(), "due_date": date.today() + timedelta(days=10),
        }, [self.member.id])
        closed = create_task(self.manager, self.project, {
            "title": "Đã xong", "priority": self.priority,
            "start_date": date.today(), "due_date": date.today() + timedelta(days=1),
        }, [self.member.id])
        closed.set_status(self.done)

        self.assertEqual(send_due_reminders(), 2)
        reminders = Notification.objects.filter(user=self.member, type__in=[
            Notification.Type.TASK_DUE_SOON, Notification.Type.TASK_OVERDUE])
        self.assertEqual(
            set(reminders.values_list("type", "url")),
            {(Notification.Type.TASK_DUE_SOON, self.task.get_absolute_url()),
             (Notification.Type.TASK_OVERDUE, late.get_absolute_url())},
        )
        self.assertIn("quá hạn 2 ngày", reminders.get(type=Notification.Type.TASK_OVERDUE).message)
        self.assertFalse(reminders.filter(url__in=[far.get_absolute_url(), closed.get_absolute_url()]).exists())
        # Chạy lại cùng ngày, kể cả khi đã đọc, không tạo trùng.
        reminders.update(is_read=True)
        self.assertEqual(send_due_reminders(), 0)

    def test_first_page_of_the_day_creates_reminders(self):
        from notifications.models import Notification

        Task.objects.filter(pk=self.task.pk).update(due_date=date.today())
        self.client.force_login(self.member)
        self.client.get(reverse("dashboard:home"))
        self.client.get(reverse("dashboard:home"))
        note = Notification.objects.get(user=self.member, type=Notification.Type.TASK_DUE_SOON)
        self.assertIn("hôm nay", note.message)
