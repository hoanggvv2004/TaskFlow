from django.core.management.base import BaseCommand

from notifications.services import DUE_SOON_DAYS, send_due_reminders


class Command(BaseCommand):
    help = (
        f"Nhắc hạn cho người được giao: nhiệm vụ chưa đóng đến hạn trong {DUE_SOON_DAYS} ngày tới "
        "hoặc đã quá hạn. Nên chạy mỗi sáng bằng Task Scheduler / cron."
    )

    def handle(self, *args, **options):
        count = send_due_reminders()
        self.stdout.write(self.style.SUCCESS(f"Created {count} due reminder notification(s)."))
