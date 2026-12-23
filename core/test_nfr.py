"""Kiểm tra các yêu cầu phi chức năng ghi trong báo cáo (Chương 3).

Chạy riêng nhóm này:  python manage.py test core.test_nfr -v 2
Mỗi lớp ứng với một mã yêu cầu (NFR02 ... NFR09). Các ca chạy trên CSDL kiểm thử
do Django tạo từ migration, không đụng tới dữ liệu đang dùng.
"""
import threading
import time
from datetime import date, timedelta
from io import BytesIO
from unittest import mock

from django.core.exceptions import PermissionDenied, ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection
from django.test import Client, TestCase, TransactionTestCase
from django.urls import reverse
from openpyxl import Workbook

from accounts.models import User
from activity.models import ActivityLog
from core.models import Priority, Status
from projects.models import ProjectMember
from projects.services import add_project_member, create_project
from tasks import services as task_services
from tasks.excel_import import HEADERS, read_uploaded_rows
from tasks.models import Document, Task
from tasks.services import create_task, update_task_status
from tasks.tests import seed


def build_project(test):
    """Dữ liệu chung: 1 quản lý, 1 thành viên, 1 người ngoài, 1 admin, 1 dự án, 1 công việc."""
    seed()
    test.admin = User.objects.create_user("nfr_admin", "nfr_admin@test.local", "Admin@12345", role=User.Role.ADMIN)
    test.manager = User.objects.create_user(
        "nfr_manager", "nfr_manager@test.local", "Manager@12345", role=User.Role.PROJECT_MANAGER
    )
    test.member = User.objects.create_user("nfr_member", "nfr_member@test.local", "Member@12345")
    test.outsider = User.objects.create_user("nfr_out", "nfr_out@test.local", "Member@12345")
    test.project = create_project(
        test.manager,
        {
            "name": "Dự án kiểm tra NFR",
            "description": "",
            "category": "Internal",
            "start_date": date.today() - timedelta(days=5),
            "end_date": date.today() + timedelta(days=60),
            "status": Status.objects.get(scope="PROJECT", slug="active"),
            "priority": Priority.objects.get(scope="PROJECT", slug="medium"),
        },
    )
    add_project_member(test.project, test.member, ProjectMember.Role.MEMBER, test.manager)
    test.todo = Status.objects.get(scope="TASK", slug="todo")
    test.doing = Status.objects.get(scope="TASK", slug="in-progress")
    test.review = Status.objects.get(scope="TASK", slug="review")
    test.done = Status.objects.get(scope="TASK", slug="completed")
    test.priority = Priority.objects.get(scope="TASK", slug="high")
    test.task = new_task(test, "Công việc mẫu", [test.member.id])


def new_task(test, title, assignee_ids=None):
    return create_task(
        test.manager,
        test.project,
        {
            "title": title,
            "description": "",
            "status": test.todo,
            "priority": test.priority,
            "start_date": date.today(),
            "due_date": date.today() + timedelta(days=5),
            "estimated_hours": 4,
            "actual_hours": 0,
            "progress": 0,
        },
        assignee_ids or [],
    )


def current_status_id(task):
    return Task.objects.with_current().get(pk=task.pk).current_status_id


class NFR02PaginationTests(TestCase):
    """NFR02: danh sách dài được phân trang, mặc định 10 dòng, tối đa 100 dòng một trang."""

    def setUp(self):
        build_project(self)
        for i in range(120):
            new_task(self, f"Công việc số {i:03d}")
        self.client.force_login(self.manager)

    def test_project_task_list_is_paginated(self):
        url = reverse("projects:tasks", args=[self.project.pk])
        page = self.client.get(url).context["page"]
        self.assertEqual(page.paginator.count, 121)
        self.assertEqual(len(page.object_list), 10)
        page = self.client.get(url, {"page_size": 100000}).context["page"]
        self.assertEqual(page.paginator.per_page, 100)
        self.assertEqual(len(page.object_list), 100)

    def test_global_task_list_caps_page_size(self):
        page = self.client.get(reverse("tasks:list"), {"page_size": 100000}).context["page"]
        self.assertEqual(page.paginator.per_page, 100)
        self.assertLessEqual(len(page.object_list), 100)


class NFR03PasswordTests(TestCase):
    """NFR03: mật khẩu lưu dạng băm, không lưu bản rõ; mật khẩu dưới 8 ký tự bị từ chối."""

    def register(self, username, password):
        return self.client.post(
            reverse("accounts:register"),
            {
                "first_name": "Người dùng thử",
                "email": f"{username}@test.local",
                "username": username,
                "password1": password,
                "password2": password,
            },
        )

    def test_password_is_hashed(self):
        self.register("nfr_hash", "Abc@12345")
        user = User.all_objects.get(username="nfr_hash")
        self.assertTrue(user.password.startswith("pbkdf2_sha256$"))
        self.assertNotIn("Abc@12345", user.password)
        self.assertTrue(user.check_password("Abc@12345"))

    def test_short_password_is_rejected(self):
        response = self.register("nfr_short", "Ab@1234")
        self.assertEqual(response.status_code, 200)
        self.assertFalse(User.all_objects.filter(username="nfr_short").exists())


class NFR04ServerSidePermissionTests(TestCase):
    """NFR04: gửi thẳng yêu cầu tới URL (bỏ qua giao diện) vẫn bị máy chủ chặn, dữ liệu không đổi."""

    def setUp(self):
        build_project(self)

    def assertDenied(self, response):
        self.assertIn(response.status_code, (403, 404), response)

    def test_member_cannot_manage_project(self):
        self.client.force_login(self.member)
        pk = self.project.pk
        cases = [
            ("projects:edit", {"name": "Đổi tên trái phép"}),
            ("projects:delete", {"confirm_code": self.project.code if hasattr(self.project, "code") else ""}),
            ("projects:archive", {}),
            ("projects:member_add", {"user": self.outsider.pk, "role": ProjectMember.Role.MANAGER}),
            ("projects:workflow", {"action": "status", "name": "Trạng thái lạ", "color": "#000000", "stage": "ACTIVE", "sort_order": 9}),
        ]
        for route, data in cases:
            with self.subTest(route=route):
                self.assertDenied(self.client.post(reverse(route, args=[pk]), data))
        self.project.refresh_from_db()
        self.assertEqual(self.project.name, "Dự án kiểm tra NFR")
        self.assertIsNone(self.project.archived_at)
        self.assertFalse(self.project.members.filter(user=self.outsider).exists())
        self.assertFalse(self.project.custom_task_statuses.filter(name="Trạng thái lạ").exists())

    def test_member_cannot_delete_or_edit_task(self):
        self.client.force_login(self.member)
        self.assertDenied(self.client.post(reverse("tasks:delete", args=[self.task.pk])))
        self.assertDenied(self.client.post(reverse("tasks:edit", args=[self.task.pk]), {"title": "Sửa trái phép"}))
        self.task.refresh_from_db()
        self.assertFalse(self.task.is_deleted)
        self.assertEqual(self.task.title, "Công việc mẫu")

    def test_member_cannot_use_admin_pages(self):
        self.client.force_login(self.member)
        self.assertDenied(self.client.get(reverse("accounts:admin_users")))
        self.assertDenied(self.client.post(reverse("accounts:admin_user_toggle", args=[self.manager.pk])))
        self.manager.refresh_from_db()
        self.assertTrue(self.manager.is_active)

    def test_outsider_cannot_read_or_change_project_data(self):
        self.client.force_login(self.outsider)
        self.assertDenied(self.client.get(reverse("projects:detail", args=[self.project.pk])))
        self.assertDenied(self.client.get(reverse("tasks:detail", args=[self.task.pk])))
        self.assertDenied(self.client.post(
            reverse("tasks:ajax_status", args=[self.task.pk]),
            {"status_id": self.doing.pk, "source_id": self.todo.pk},
        ))
        self.assertDenied(self.client.post(reverse("tasks:ajax_comment_add", args=[self.task.pk]), {"content": "x"}))
        self.assertEqual(current_status_id(self.task), self.todo.pk)
        self.assertEqual(self.task.comments.count(), 0)

    def test_anonymous_user_is_sent_to_login(self):
        response = self.client.get(reverse("projects:list"))
        self.assertEqual(response.status_code, 302)
        self.assertIn(reverse("accounts:login"), response["Location"])


class NFR05UploadLimitTests(TestCase):
    """NFR05: chặn tệp thực thi, đuôi lạ và tệp trên 10 MB; tệp Excel tối đa 5 MB và 500 dòng."""

    def setUp(self):
        build_project(self)
        self.client.force_login(self.member)
        self.url = reverse("tasks:ajax_document_upload", args=[self.task.pk])

    def upload(self, name, size):
        return self.client.post(self.url, {"file": SimpleUploadedFile(name, b"0" * size)})

    def test_attachment_limits(self):
        cases = [
            ("chuong_trinh.exe", 1024, 400),
            ("ghi_chu.txt", 1024, 400),
            ("qua_lon.pdf", 10 * 1024 * 1024 + 1, 400),
            ("bao_cao.pdf", 1024, 200),
        ]
        for name, size, expected in cases:
            with self.subTest(name=name):
                self.assertEqual(self.upload(name, size).status_code, expected)
        self.assertEqual(list(Document.objects.values_list("original_name", flat=True)), ["bao_cao.pdf"])

    def excel(self, data_rows):
        workbook = Workbook()
        sheet = workbook.active
        sheet.title = "Tasks"
        sheet.append(list(HEADERS))
        for i in range(data_rows):
            sheet.append([f"Công việc {i}"] + [None] * (len(HEADERS) - 1))
        buffer = BytesIO()
        workbook.save(buffer)
        return SimpleUploadedFile("nhap.xlsx", buffer.getvalue())

    def test_excel_row_limit(self):
        with self.assertRaisesMessage(ValidationError, "500 dòng"):
            read_uploaded_rows(self.excel(501))

    def test_excel_size_limit(self):
        with self.assertRaisesMessage(ValidationError, "5 MB"):
            read_uploaded_rows(SimpleUploadedFile("lon.xlsx", b"0" * (5 * 1024 * 1024 + 1)))


class NFR06LoginMessageTests(TestCase):
    """NFR06: sai mật khẩu, sai tên đăng nhập và tài khoản bị khóa nhận cùng một thông báo."""

    def setUp(self):
        User.objects.create_user("nfr_login", "nfr_login@test.local", "Member@12345")
        User.objects.create_user("nfr_locked", "nfr_locked@test.local", "Member@12345", is_active=False)

    def error_of(self, username, password):
        response = self.client.post(reverse("accounts:login"), {"username": username, "password": password})
        self.assertEqual(response.status_code, 200)
        return response.context["form"].non_field_errors()

    def test_same_message_for_every_failure(self):
        wrong_password = self.error_of("nfr_login", "SaiMatKhau1")
        unknown_user = self.error_of("khong_ton_tai", "SaiMatKhau1")
        locked_user = self.error_of("nfr_locked", "Member@12345")
        self.assertTrue(wrong_password)
        self.assertEqual(wrong_password, unknown_user)
        self.assertEqual(wrong_password, locked_user)


class NFR07KanbanRejectTests(TestCase):
    """NFR07: bước chuyển không được phép bị máy chủ từ chối kèm thông báo, trạng thái giữ nguyên."""

    def setUp(self):
        build_project(self)
        self.client.force_login(self.member)
        self.url = reverse("tasks:ajax_status", args=[self.task.pk])

    def test_forbidden_move_returns_message_and_keeps_status(self):
        response = self.client.post(self.url, {"status_id": self.done.pk, "source_id": self.todo.pk})
        self.assertEqual(response.status_code, 400)
        self.assertFalse(response.json()["success"])
        self.assertTrue(response.json()["message"])
        self.assertEqual(current_status_id(self.task), self.todo.pk)

    def test_allowed_move_is_saved(self):
        response = self.client.post(self.url, {"status_id": self.doing.pk, "source_id": self.todo.pk})
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["success"])
        self.assertEqual(current_status_id(self.task), self.doing.pk)


class NFR08AtomicTests(TestCase):
    """NFR08: tạo và giao việc lỗi giữa chừng thì không để lại công việc, nhật ký dở dang."""

    def setUp(self):
        build_project(self)

    def test_failed_assignment_leaves_no_partial_task(self):
        tasks_before = Task.all_objects.count()
        logs_before = ActivityLog.objects.count()
        with self.assertRaises((ValidationError, PermissionDenied)):
            new_task(self, "Giao cho người ngoài dự án", [self.outsider.id])
        self.assertEqual(Task.all_objects.count(), tasks_before)
        self.assertEqual(ActivityLog.objects.count(), logs_before)


class NFR09StaleStatusTests(TestCase):
    """NFR09: người thứ hai đổi trạng thái dựa trên trạng thái cũ bị báo xung đột, không ghi đè."""

    def setUp(self):
        build_project(self)

    def test_second_move_from_stale_source_is_rejected(self):
        url = reverse("tasks:ajax_status", args=[self.task.pk])
        self.client.force_login(self.member)
        self.assertEqual(self.client.post(url, {"status_id": self.doing.pk, "source_id": self.todo.pk}).status_code, 200)
        other = Client()
        other.force_login(self.manager)
        response = other.post(url, {"status_id": self.review.pk, "source_id": self.todo.pk})
        self.assertEqual(response.status_code, 400)
        self.assertIn("vừa thay đổi", response.json()["message"])
        self.assertEqual(current_status_id(self.task), self.doing.pk)


class NFR09ConcurrentStatusTests(TransactionTestCase):
    """NFR09: hai yêu cầu đổi trạng thái gửi cùng lúc được xếp tuần tự; chỉ một yêu cầu thành công."""

    def setUp(self):
        build_project(self)
        # Hai bước chuyển đều hợp lệ từ To-do: Thành viên chuyển sang In Progress, Quản lý chuyển sang Paused.
        self.paused, _ = Status.objects.update_or_create(
            scope="TASK", slug="paused", defaults={"name": "Paused", "sort_order": 6, "stage": Status.Stage.PAUSED}
        )

    def test_two_simultaneous_moves(self):
        original_log = task_services.log_activity

        def slow_log(*args, **kwargs):
            # Giữ khóa thêm 0,5 giây để yêu cầu kia chắc chắn phải chờ.
            time.sleep(0.5)
            return original_log(*args, **kwargs)

        barrier = threading.Barrier(2)
        results = {}

        def move(name, actor, target):
            try:
                barrier.wait()
                started = time.perf_counter()
                task = Task.objects.get(pk=self.task.pk)
                update_task_status(task, target, actor, expected_status_id=self.todo.pk)
                results[name] = ("ok", time.perf_counter() - started)
            except ValidationError as exc:
                results[name] = (exc.messages[0], time.perf_counter() - started)
            finally:
                connection.close()

        with mock.patch.object(task_services, "log_activity", slow_log):
            threads = [
                threading.Thread(target=move, args=("member", self.member, self.doing)),
                threading.Thread(target=move, args=("manager", self.manager, self.paused)),
            ]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()

        outcomes = sorted(result[0] for result in results.values())
        self.assertEqual(outcomes.count("ok"), 1, results)
        loser = next(result for result in results.values() if result[0] != "ok")
        self.assertIn("vừa thay đổi", loser[0])
        self.assertGreaterEqual(loser[1], 0.5, "Yêu cầu thứ hai phải chờ khóa của yêu cầu thứ nhất")
        self.assertEqual(self.task.status_links.filter(is_current=True).count(), 1)
        summary = {name: ("ok" if outcome == "ok" else "conflict", round(seconds, 2)) for name, (outcome, seconds) in results.items()}
        print(f"\n[NFR09] two simultaneous requests: {summary}")
