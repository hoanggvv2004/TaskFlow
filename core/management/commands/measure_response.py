"""Đo thời gian xử lý phía máy chủ và số truy vấn SQL của các trang chính (Bảng 5.4).

Chạy:  python manage.py measure_response
       python manage.py measure_response --runs 20 --username <pm_username>
"""
import math
import statistics
import time

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.db import connection
from django.test import Client
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from projects.models import Project
from tasks.models import Task


def p95_nearest_rank(values):
    """Phân vị 95 theo nearest-rank: với 20 lần đo là phần tử thứ 19 (lớn thứ hai)."""
    ordered = sorted(values)
    rank = math.ceil(0.95 * len(ordered))
    return ordered[rank - 1]


class Command(BaseCommand):
    help = "Đo thời gian xử lý phía máy chủ (trung vị, p95) và số truy vấn SQL của các trang chính."

    def add_arguments(self, parser):
        parser.add_argument("--runs", type=int, default=20, help="Số lần đo mỗi trang (mặc định 20).")
        parser.add_argument("--username", type=str, help="Tài khoản Project Manager dùng để đo.")

    def handle(self, *args, **options):
        User = get_user_model()
        runs = options["runs"]

        # 1. Chọn người dùng Project Manager
        if options["username"]:
            user = User.objects.filter(username=options["username"]).first()
        else:
            user = (
                User.objects.filter(role=User.Role.PROJECT_MANAGER, is_active=True, owned_projects__isnull=False)
                .distinct()
                .order_by("id")
                .first()
            )
        if not user:
            raise CommandError("Không tìm thấy Project Manager. Hãy chạy seed_data trước hoặc truyền --username.")

        # 2. Chọn một dự án mà người dùng là thành viên và một công việc trong dự án đó
        project = (
            Project.objects.filter(owner=user).order_by("id").first()
            or Project.objects.filter(members__user=user).order_by("id").first()
        )
        if not project:
            raise CommandError(f"{user.username} không thuộc dự án nào.")
        task = Task.objects.filter(project=project).order_by("id").first()
        if not task:
            raise CommandError(f"Dự án {project.pk} không có công việc nào.")

        pages = [
            ("Dashboard", reverse("dashboard:home")),
            ("Danh sách dự án", reverse("projects:list")),
            ("Kanban dự án", reverse("projects:kanban", args=[project.pk])),
            ("Danh sách công việc", reverse("tasks:list")),
            ("Chi tiết công việc", reverse("tasks:detail", args=[task.pk])),
            ("Báo cáo", reverse("reports:home")),
            ("Lịch", reverse("tasks:calendar")),
        ]

        # 3. Đăng nhập bằng test client (không cần mật khẩu)
        client = Client(HTTP_HOST="127.0.0.1")
        client.force_login(user)

        self.stdout.write(
            f"Người dùng: {user.username} ({user.get_role_display()}) | Dự án #{project.pk} | Công việc #{task.pk}\n"
            f"DB: {connection.vendor} {connection.mysql_server_info if connection.vendor == 'mysql' else ''} | "
            f"Số lần đo: {runs} (+1 lần khởi động)\n"
        )
        header = f"{'Trang':<22}{'Trung vị (ms)':>15}{'P95 (ms)':>11}{'Số truy vấn':>13}{'HTTP':>6}"
        self.stdout.write(header)
        self.stdout.write("-" * len(header))

        for name, url in pages:
            # Lần chạy khởi động: nạp template, cache... không tính vào kết quả
            client.get(url)

            durations, query_counts, status = [], [], None
            for _ in range(runs):
                with CaptureQueriesContext(connection) as ctx:
                    start = time.perf_counter()
                    response = client.get(url)
                    elapsed_ms = (time.perf_counter() - start) * 1000
                durations.append(elapsed_ms)
                query_counts.append(len(ctx.captured_queries))
                status = response.status_code

            queries = max(query_counts) if len(set(query_counts)) > 1 else query_counts[0]
            self.stdout.write(
                f"{name:<22}{statistics.median(durations):>15.0f}{p95_nearest_rank(durations):>11.0f}"
                f"{queries:>13}{status:>6}"
            )
