import re
from datetime import date, timedelta
from html import unescape
from urllib.parse import parse_qs, urlsplit

from django.core.exceptions import PermissionDenied, ValidationError
from django.test import TestCase
from django.urls import reverse

from accounts.models import Department, User
from core.models import Priority, Status
from projects.models import Project, ProjectMember, ProjectPriority, ProjectStatus
from projects.services import add_project_member, create_project, eligible_project_users
from core.permissions import is_task_assignee
from tasks.services import assign_users, create_task


def seed_lookups():
    status, _ = Status.objects.get_or_create(scope="PROJECT", slug="active", defaults={"name": "Active", "sort_order": 1})
    priority, _ = Priority.objects.get_or_create(scope="PROJECT", slug="medium", defaults={"name": "Medium", "sort_order": 2})
    return status, priority


class ProjectPermissionTests(TestCase):
    def setUp(self):
        self.status, self.priority = seed_lookups()
        self.admin = User.objects.create_user("admin", "admin@test.local", "Admin@123", role=User.Role.ADMIN, first_name="Admin")
        self.manager = User.objects.create_user(
            "manager", "manager@test.local", "Manager@123", role=User.Role.PROJECT_MANAGER, first_name="Lan"
        )
        self.member = User.objects.create_user("member", "member@test.local", "Member@123", role=User.Role.MEMBER, first_name="Bao")
        self.outsider = User.objects.create_user("other", "other@test.local", "Member@123", role=User.Role.MEMBER, first_name="Other")
        self.project = create_project(
            self.manager,
            {
                "name": "Website E-Commerce Platform",
                "description": "Demo",
                "category": "Web",
                "start_date": date.today(),
                "end_date": date.today() + timedelta(days=30),
                "status": self.status,
                "priority": self.priority,
            },
        )
        add_project_member(self.project, self.member, ProjectMember.Role.MEMBER, self.manager)

    def test_project_list_filter_form_renders_labeled_controls(self):
        self.client.force_login(self.manager)
        response = self.client.get(reverse("projects:list"))
        self.assertEqual(response.status_code, 200)
        for label in ("Vòng đời dự án", "Tìm kiếm", "Trạng thái", "Ưu tiên", "Quản lý", "Sắp xếp"):
            self.assertContains(response, label)
        self.assertContains(response, "Lọc</button>")
        self.assertNotContains(response, 'onchange="this.form.submit()"')
        self.assertContains(response, 'class="filter-form tf-card mb-3"')

    def test_project_list_filters_and_view_switch_preserve_query_values(self):
        other_status, _ = Status.objects.get_or_create(
            scope="PROJECT", slug="paused", defaults={"name": "Paused", "sort_order": 3}
        )
        other_priority, _ = Priority.objects.get_or_create(
            scope="PROJECT", slug="urgent", defaults={"name": "Urgent", "sort_order": 4}
        )
        shared = {
            "description": "Demo",
            "category": "Web",
            "start_date": date.today(),
            "end_date": date.today() + timedelta(days=30),
        }
        same_filters_different_query = create_project(
            self.manager,
            {
                **shared,
                "name": "Unrelated project",
                "status": self.status,
                "priority": self.priority,
            },
        )
        create_project(
            self.manager,
            {
                **shared,
                "name": "Website paused project",
                "status": other_status,
                "priority": self.priority,
            },
        )
        create_project(
            self.manager,
            {
                **shared,
                "name": "Website urgent project",
                "status": self.status,
                "priority": other_priority,
            },
        )
        self.client.force_login(self.manager)
        response = self.client.get(
            reverse("projects:list"),
            {
                "status": self.status.pk,
                "priority": self.priority.pk,
                "sort": "name",
                "q": "Website",
                "view": "list",
            },
        )
        self.assertEqual(response.status_code, 200)
        html = unescape(response.content.decode())
        self.assertIn(f'value="{self.status.pk}" selected', html)
        self.assertIn(f'value="{self.priority.pk}" selected', html)
        self.assertIn('value="name" selected', html)
        self.assertIn('id="id_q" name="q" value="Website"', html)
        result_ids = [project.pk for project in response.context["page"].object_list]
        self.assertEqual(result_ids, [self.project.pk])
        self.assertNotIn(same_filters_different_query.pk, result_ids)

    def test_manager_can_create_project(self):
        self.assertTrue(Project.objects.filter(name="Website E-Commerce Platform").exists())
        self.assertTrue(self.project.code.startswith("PRJ-"))

    def test_eligible_project_users_excludes_admins_and_superusers(self):
        superuser = User.objects.create_user(
            "superadmin", "superadmin@test.local", "Admin@123",
            role=User.Role.PROJECT_MANAGER, is_superuser=True,
        )
        eligible = eligible_project_users(self.project)
        eligible_ids = set(eligible.values_list("pk", flat=True))
        self.assertNotIn(self.admin.pk, eligible_ids)
        self.assertNotIn(superuser.pk, eligible_ids)
        self.assertIn(self.manager.pk, eligible_ids)
        self.assertIn(self.member.pk, eligible_ids)

    def test_member_cannot_create_project(self):
        self.client.force_login(self.member)
        response = self.client.get(reverse("projects:create"))
        self.assertEqual(response.status_code, 403)

    def test_add_project_member_unique(self):
        with self.assertRaises(ValueError):
            add_project_member(self.project, self.member, ProjectMember.Role.MEMBER, self.manager)

    def test_outsider_cannot_view_project(self):
        self.client.force_login(self.outsider)
        response = self.client.get(self.project.get_absolute_url())
        self.assertEqual(response.status_code, 403)

    def test_cannot_end_before_start(self):
        self.client.force_login(self.manager)
        response = self.client.post(
            reverse("projects:create"),
            {
                "name": "Bad Date",
                "description": "x",
                "category": "Web",
                "start_date": date.today() + timedelta(days=10),
                "end_date": date.today(),
                "status": self.status.id,
                "priority": self.priority.id,
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertFalse(Project.objects.filter(name="Bad Date").exists())

    def test_project_edit_displays_current_status_and_priority(self):
        self.client.force_login(self.manager)
        response = self.client.get(reverse("projects:edit", args=[self.project.pk]))
        self.assertEqual(response.status_code, 200)
        form = response.context["form"]
        self.assertEqual(form.initial["status"], self.status.pk)
        self.assertEqual(form.initial["priority"], self.priority.pk)
        for field, value in (("status", self.status.pk), ("priority", self.priority.pk)):
            field_html = str(form[field])
            self.assertIn("class=\"form-select\"", field_html)
            self.assertIn(f'value="{value}" selected', field_html)

        settings_response = self.client.get(reverse("projects:settings", args=[self.project.pk]))
        self.assertEqual(settings_response.status_code, 200)
        settings_form = settings_response.context["form"]
        self.assertEqual(settings_form.initial["status"], self.status.pk)
        self.assertEqual(settings_form.initial["priority"], self.priority.pk)

    def test_project_edit_link_is_available_from_settings_only(self):
        self.client.force_login(self.manager)
        edit_url = reverse("projects:edit", args=[self.project.pk])
        detail_response = self.client.get(reverse("projects:detail", args=[self.project.pk]))
        self.assertEqual(detail_response.status_code, 200)
        self.assertNotContains(detail_response, f'href="{edit_url}"')

        settings_response = self.client.get(reverse("projects:settings", args=[self.project.pk]))
        self.assertContains(settings_response, f'href="{edit_url}"')
        self.assertContains(settings_response, "Cập nhật dự án")

    def test_project_edit_saves_status_and_priority(self):
        new_status, _ = Status.objects.get_or_create(
            scope="PROJECT", slug="paused", defaults={"name": "Paused", "sort_order": 3}
        )
        new_priority, _ = Priority.objects.get_or_create(
            scope="PROJECT", slug="urgent", defaults={"name": "Urgent", "sort_order": 1}
        )
        self.client.force_login(self.manager)
        response = self.client.post(
            reverse("projects:edit", args=[self.project.pk]),
            {
                "name": self.project.name,
                "description": self.project.description,
                "category": self.project.category,
                "start_date": self.project.start_date.isoformat(),
                "end_date": self.project.end_date.isoformat(),
                "status": new_status.pk,
                "priority": new_priority.pk,
            },
        )
        self.assertEqual(response.status_code, 302)
        self.project.refresh_from_db()
        self.assertEqual(self.project.status, new_status)
        self.assertEqual(self.project.priority, new_priority)
        self.assertTrue(
            ProjectStatus.objects.filter(project=self.project, status=self.status, is_current=None).exists()
        )
        self.assertTrue(
            ProjectStatus.objects.filter(project=self.project, status=new_status, is_current=True).exists()
        )
        self.assertTrue(
            ProjectPriority.objects.filter(project=self.project, priority=self.priority, is_current=None).exists()
        )
        self.assertTrue(
            ProjectPriority.objects.filter(project=self.project, priority=new_priority, is_current=True).exists()
        )

    def test_project_with_archived_task_cannot_be_deleted(self):
        self.client.force_login(self.manager)
        priority, _ = Priority.objects.get_or_create(scope="TASK", slug="medium", defaults={"name": "Medium"})
        task = create_task(self.manager, self.project, {"title": "Việc đã phát sinh", "priority": priority})
        task.delete()
        response = self.client.post(reverse("projects:delete", args=[self.project.pk]), {"code": self.project.code})
        self.assertEqual(response.status_code, 302)
        self.assertTrue(Project.objects.filter(pk=self.project.pk).exists())

    def test_archive_makes_project_read_only_until_restored(self):
        priority, _ = Priority.objects.get_or_create(scope="TASK", slug="medium", defaults={"name": "Medium"})
        task = create_task(self.manager, self.project, {"title": "Việc đang làm", "priority": priority})
        self.client.force_login(self.manager)
        self.client.post(reverse("projects:archive", args=[self.project.pk]))
        self.project.refresh_from_db()
        self.assertIsNotNone(self.project.archived_at)
        self.assertContains(self.client.get(task.get_absolute_url()), "Dự án lưu trữ")
        self.assertNotContains(self.client.get(reverse("projects:list")), self.project.name)
        self.assertContains(self.client.get(reverse("projects:list"), {"lifecycle": "archived"}), self.project.name)
        self.assertEqual(self.client.get(reverse("tasks:edit", args=[task.pk])).status_code, 403)
        self.assertEqual(self.client.post(reverse("tasks:ajax_subtask_add", args=[task.pk]), {"title": "Bị chặn"}).status_code, 403)
        self.client.post(reverse("projects:restore", args=[self.project.pk]))
        self.project.refresh_from_db()
        self.assertIsNone(self.project.archived_at)
        self.assertEqual(self.client.get(reverse("tasks:edit", args=[task.pk])).status_code, 200)

    def test_empty_project_delete_requires_owner_and_matching_code(self):
        url = reverse("projects:delete", args=[self.project.pk])
        self.client.force_login(self.member)
        self.assertEqual(self.client.post(url, {"code": self.project.code}).status_code, 403)
        self.client.force_login(self.manager)
        self.client.post(url, {"code": "wrong"})
        self.assertTrue(Project.objects.filter(pk=self.project.pk).exists())
        self.client.post(url, {"code": self.project.code})
        self.assertFalse(Project.objects.filter(pk=self.project.pk).exists())


class DepartmentFlowTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.tech = Department.objects.create(name="Kỹ thuật")
        cls.marketing = Department.objects.create(name="Marketing")
        cls.head = User.objects.create_user("head", "head@test.local", department=cls.tech)
        cls.staff = User.objects.create_user(
            "staff", "staff@test.local", department=cls.tech, role=User.Role.PROJECT_MANAGER,
        )
        cls.outsider = User.objects.create_user("outside", "outside@test.local", department=cls.marketing)
        cls.deputy = User.objects.create_user(
            "deputy", "deputy@test.local", department=cls.tech, role=User.Role.PROJECT_MANAGER,
        )
        cls.admin = User.objects.create_user("root-admin", "root-admin@test.local", role=User.Role.ADMIN)
        cls.tech.manager = cls.head
        cls.tech.save(update_fields=["manager"])
        status, priority = seed_lookups()
        cls.data = {
            "name": "Cổng dịch vụ", "department": cls.tech, "start_date": date.today(),
            "end_date": date.today() + timedelta(days=10), "status": status, "priority": priority,
        }
        cls.project = create_project(cls.head, cls.data)
        add_project_member(cls.project, cls.staff, ProjectMember.Role.MEMBER, cls.head)
        cls.task_priority, _ = Priority.objects.get_or_create(scope="TASK", slug="medium", defaults={"name": "Medium"})

    def test_admin_can_manage_department_and_only_select_its_staff(self):
        url = reverse("accounts:department_edit", args=[self.tech.pk])
        self.client.force_login(self.head)
        self.assertEqual(self.client.get(url).status_code, 403)
        self.client.force_login(self.admin)
        self.assertContains(self.client.get(reverse("accounts:departments")), self.tech.name)
        fields = {"name": self.tech.name, "is_active": "on"}
        self.assertEqual(self.client.post(url, {**fields, "manager": self.outsider.pk}).status_code, 200)
        self.assertEqual(self.client.post(url, {**fields, "manager": self.staff.pk}).status_code, 200)  # thiếu phó phòng
        data = {**fields, "manager": self.staff.pk, "deputy": self.deputy.pk}
        self.assertEqual(self.client.post(url, data).status_code, 302)
        self.tech.refresh_from_db()
        self.assertEqual((self.tech.manager, self.tech.deputy), (self.staff, self.deputy))

    def test_only_department_head_can_open_project_for_their_team(self):
        self.client.force_login(self.staff)
        self.assertEqual(self.client.get(reverse("projects:create")).status_code, 403)
        self.client.force_login(self.head)
        self.assertContains(self.client.get(reverse("projects:create")), self.tech.name)
        self.assertNotContains(self.client.get(reverse("projects:create")), self.marketing.name)
        with self.assertRaises(ValidationError):
            create_project(self.head, {**self.data, "department": self.marketing})
        restored = create_project(self.admin, {**self.data, "name": "Dự án truyền thông", "department": self.marketing})
        self.assertEqual(restored.department, self.marketing)

    def test_other_department_staff_can_join_and_be_assigned(self):
        mkt_head = User.objects.create_user("mkt-head", "mkt-head@test.local", department=self.marketing)
        self.marketing.manager = mkt_head
        self.marketing.save(update_fields=["manager"])
        add_project_member(self.project, self.outsider, ProjectMember.Role.MEMBER, self.head)
        self.assertTrue(ProjectMember.objects.filter(project=self.project, user=self.outsider).exists())
        self.assertTrue(mkt_head.notifications.filter(title__contains="phòng bạn").exists())
        task = create_task(self.head, self.project, {"title": "Phối hợp", "priority": self.task_priority})
        assign_users(task, [self.outsider.pk], self.head)
        self.assertTrue(task.assignments.filter(user=self.outsider).exists())
        self.client.force_login(self.head)
        response = self.client.get(reverse("tasks:create"), {"project": self.project.pk})
        ids = list(response.context["form"].fields["assignees"].queryset.values_list("user_id", flat=True))
        self.assertIn(self.staff.pk, ids)
        self.assertIn(self.outsider.pk, ids)
        self.assertTrue(is_task_assignee(self.outsider, task))

    def test_only_project_lead_manages_deputies(self):
        from projects.services import change_member_role, remove_project_member

        Role = ProjectMember.Role
        deputy = add_project_member(self.project, self.outsider, Role.MANAGER, self.head)
        change_member_role(self.project, ProjectMember.objects.get(project=self.project, user=self.staff), Role.MANAGER, self.head)
        other = User.objects.create_user("other-dep", "other-dep@test.local", department=self.tech)
        # Phó dự án vẫn quản lý được Thành viên và Người xem.
        member = add_project_member(self.project, other, Role.MEMBER, self.staff)
        change_member_role(self.project, member, Role.VIEWER, self.staff)
        # Nhưng không được đụng tới Phó dự án.
        with self.assertRaises(PermissionDenied):
            change_member_role(self.project, member, Role.MANAGER, self.staff)
        with self.assertRaises(PermissionDenied):
            change_member_role(self.project, deputy, Role.MEMBER, self.staff)
        with self.assertRaises(PermissionDenied):
            remove_project_member(self.project, deputy, self.staff)
        self.client.force_login(self.staff)
        self.assertEqual(self.client.post(reverse("projects:member_remove", args=[self.project.pk, deputy.pk])).status_code, 403)
        # Trưởng dự án thì được.
        change_member_role(self.project, deputy, Role.MEMBER, self.head)
        self.assertEqual(ProjectMember.objects.get(pk=deputy.pk).role, Role.MEMBER)

    def test_removed_member_is_notified(self):
        from notifications.models import Notification
        from projects.services import remove_project_member

        member = add_project_member(self.project, self.outsider, ProjectMember.Role.MEMBER, self.head)
        remove_project_member(self.project, member, self.head)
        note = Notification.objects.get(user=self.outsider, type=Notification.Type.PROJECT_MEMBER_REMOVED)
        self.assertIn(self.project.name, note.message)
        self.assertEqual(note.url, reverse("projects:list"))

    def test_member_is_notified_when_role_changes(self):
        from projects.services import change_member_role

        Role = ProjectMember.Role
        member = add_project_member(self.project, self.outsider, Role.MEMBER, self.head)
        notes = self.outsider.notifications.filter(type="PROJECT_UPDATED")
        # Chọn lại đúng vai trò cũ thì không gửi thông báo.
        change_member_role(self.project, member, Role.MEMBER, self.head)
        self.assertFalse(notes.exists())
        logs = self.project.activity_logs.filter(action="member_role_changed")
        self.assertFalse(logs.exists())
        change_member_role(self.project, member, Role.VIEWER, self.head)
        self.assertIn("từ Thành viên thành Người xem", logs.get().description)
        note = notes.get()
        self.assertIn("từ Thành viên sang Người xem", note.message)
        self.assertEqual(note.url, self.project.get_absolute_url())

    def test_owner_transfer_notifies_people_involved(self):
        from projects.services import transfer_owner

        new_notes = self.outsider.notifications.filter(title="Bạn là Trưởng dự án mới")
        old_notes = self.head.notifications.filter(type="PROJECT_UPDATED")
        add_project_member(self.project, self.outsider, ProjectMember.Role.MEMBER, self.head)
        # Trưởng dự án tự chuyển chức: chỉ báo cho người nhận.
        transfer_owner(self.project, self.outsider, self.head)
        self.assertEqual(new_notes.count(), 1)
        self.assertFalse(old_notes.exists())
        # Admin chuyển chức: báo cho cả hai người.
        self.project.refresh_from_db()
        transfer_owner(self.project, self.head, self.admin)
        self.assertTrue(old_notes.filter(title="Bạn là Trưởng dự án mới").exists())
        self.assertTrue(self.outsider.notifications.filter(title="Bạn không còn là Trưởng dự án").exists())

    def test_user_edit_assigns_department(self):
        self.client.force_login(self.admin)
        data = {"username": self.outsider.username, "email": self.outsider.email,
                "role": self.outsider.role, "department": self.tech.pk, "is_active": "on"}
        response = self.client.post(reverse("accounts:admin_user_edit", args=[self.outsider.pk]), data)
        self.assertEqual(response.status_code, 302)
        self.outsider.refresh_from_db()
        self.assertEqual(self.outsider.department, self.tech)

    def test_manager_sees_department_after_admin_appointment(self):
        self.client.force_login(self.admin)
        self.client.post(reverse("accounts:department_edit", args=[self.tech.pk]), {
            "name": self.tech.name, "is_active": "on", "manager": self.staff.pk, "deputy": self.deputy.pk,
        })
        self.client.force_login(self.staff)
        dashboard = self.client.get(reverse("dashboard:home"))
        self.assertContains(dashboard, "Phòng ban phụ trách")
        self.assertContains(dashboard, self.tech.name)
        response = self.client.get(reverse("accounts:own_department"), {"department": self.marketing.pk})
        self.assertContains(response, "Bạn là trưởng phòng")
        self.assertContains(response, self.project.name)
        self.assertNotContains(response, f"@{self.outsider.username}")
        self.assertNotContains(response, self.marketing.name)

    def test_manager_with_or_without_department_sees_correct_state(self):
        self.client.force_login(self.staff)
        response = self.client.get(reverse("dashboard:home"))
        self.assertContains(response, "Phòng công tác")
        self.assertNotContains(response, "Phòng ban phụ trách")
        manager = User.objects.create_user("unassigned", "unassigned@test.local", role=User.Role.PROJECT_MANAGER)
        self.client.force_login(manager)
        self.assertContains(self.client.get(reverse("accounts:own_department")), "Chưa được gán phòng ban")
        self.client.force_login(self.outsider)
        self.assertEqual(self.client.get(reverse("accounts:own_department")).status_code, 200)

    def test_unassigned_member_sees_empty_department_state(self):
        member = User.objects.create_user(
            "unassigned-member", "unassigned-member@test.local", role=User.Role.MEMBER,
        )
        self.client.force_login(member)
        response = self.client.get(reverse("accounts:own_department"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Chưa được gán phòng ban")

    def test_unassigned_member_sees_department_link_in_sidebar(self):
        member = User.objects.create_user(
            "unassigned-member", "unassigned-member@test.local", role=User.Role.MEMBER,
        )
        self.client.force_login(member)
        response = self.client.get(reverse("dashboard:home"))
        self.assertContains(response, reverse("accounts:own_department"))

    def test_member_can_view_only_their_own_department(self):
        self.client.force_login(self.outsider)
        response = self.client.get(reverse("accounts:own_department"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, self.marketing.name)
        self.assertContains(response, f"@{self.outsider.username}")
        self.assertNotContains(response, self.tech.name)
        self.assertNotContains(response, self.project.name)

        dashboard = self.client.get(reverse("dashboard:home"))
        self.assertTemplateUsed(dashboard, "dashboard/member.html")
        self.assertContains(dashboard, reverse("accounts:own_department"))
