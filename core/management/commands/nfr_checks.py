"""Các phép kiểm tra phụ cho yêu cầu phi chức năng (Chương 3, Phụ lục D).

Chạy:  python manage.py nfr_checks
Lệnh chỉ đọc dữ liệu: không lưu form, không tạo tài khoản, không ghi tệp.
"""
import statistics
import time

from django.contrib.auth import authenticate, get_user_model
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management.base import BaseCommand

from accounts.forms import RegisterForm
from core.validators import validate_upload_file


class Command(BaseCommand):
    help = "Kiểm tra độ mạnh mật khẩu, kiểm tra nội dung tệp tải lên và thời gian đăng nhập sai."

    def add_arguments(self, parser):
        parser.add_argument("--runs", type=int, default=20, help="Số lần đo thời gian đăng nhập sai (mặc định 20).")
        parser.add_argument("--rounds", type=int, default=3, help="Số lượt đo (mặc định 3).")

    def handle(self, *args, **options):
        self.check_passwords()
        self.check_upload_content()
        self.check_login_timing(options["runs"], options["rounds"])

    def check_passwords(self):
        self.stdout.write("[NFR03] Form đăng ký với các mật khẩu yếu (True = được chấp nhận):")
        for password in ["Ab@1234", "12345678", "password", "abcdefgh"]:
            form = RegisterForm(
                data={
                    "first_name": "Kiểm tra",
                    "email": "nfr_check@example.invalid",
                    "username": "nfr_check_user",
                    "password1": password,
                    "password2": password,
                }
            )
            self.stdout.write(f"  {password:<10} {len(password)} ký tự -> {form.is_valid()}")

    def check_upload_content(self):
        self.stdout.write("[NFR05] Tệp tên hoa_don.pdf nhưng nội dung bắt đầu bằng 'MZ' (tệp thực thi Windows):")
        fake = SimpleUploadedFile("hoa_don.pdf", b"MZ\x90\x00" + b"\x00" * 60)
        try:
            validate_upload_file(fake)
            self.stdout.write("  -> được chấp nhận (chỉ kiểm tra đuôi tên tệp)")
        except ValidationError as exc:
            self.stdout.write(f"  -> bị từ chối: {exc.messages[0]}")

    def check_login_timing(self, runs, rounds):
        User = get_user_model()
        existing = User.objects.filter(is_active=True).order_by("id").values_list("username", flat=True).first()
        cases = [("Tài khoản có thật, sai mật khẩu", existing), ("Tên đăng nhập không tồn tại", "khong_ton_tai_nfr")]
        authenticate(None, username="khoi_dong", password="khoi_dong")
        self.stdout.write(f"[NFR06] Thời gian xác thực khi đăng nhập sai, {runs} lần mỗi trường hợp mỗi lượt (ms).")
        self.stdout.write("  Hai trường hợp được đo xen kẽ trong cùng vòng lặp để tải của máy ảnh hưởng như nhau.")
        self.stdout.write("  Lượt   Có thật: trung vị (min-max)   Không tồn tại: trung vị (min-max)   Chênh lệch trung vị")
        for round_no in range(1, rounds + 1):
            times = {label: [] for label, _ in cases}
            for i in range(runs):
                for label, username in cases:
                    started = time.perf_counter()
                    user = authenticate(None, username=username, password=f"SaiMatKhau_{i}")
                    times[label].append((time.perf_counter() - started) * 1000)
                    assert user is None
            a, b = (times[label] for label, _ in cases)
            ma, mb = statistics.median(a), statistics.median(b)
            self.stdout.write(
                f"  {round_no:>4}   {ma:>8.0f} ({min(a):.0f}-{max(a):.0f})"
                f"            {mb:>8.0f} ({min(b):.0f}-{max(b):.0f})"
                f"              {abs(ma - mb) / max(ma, mb) * 100:>5.1f}%"
            )
