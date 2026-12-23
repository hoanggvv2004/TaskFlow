from django.conf import settings
from django.db import models


class Notification(models.Model):
    class Type(models.TextChoices):
        TASK_ASSIGNED = "TASK_ASSIGNED", "Được giao nhiệm vụ"
        TASK_UNASSIGNED = "TASK_UNASSIGNED", "Bị gỡ khỏi nhiệm vụ"
        TASK_UPDATED = "TASK_UPDATED", "Nhiệm vụ được cập nhật"
        TASK_COMMENT = "TASK_COMMENT", "Bình luận nhiệm vụ"
        DEADLINE_CHANGED = "DEADLINE_CHANGED", "Đổi hạn chót"
        TASK_DUE_SOON = "TASK_DUE_SOON", "Nhiệm vụ sắp đến hạn"
        TASK_OVERDUE = "TASK_OVERDUE", "Nhiệm vụ quá hạn"
        PROJECT_MEMBER_ADDED = "PROJECT_MEMBER_ADDED", "Được thêm vào dự án"
        PROJECT_MEMBER_REMOVED = "PROJECT_MEMBER_REMOVED", "Bị xóa khỏi dự án"
        PROJECT_UPDATED ="PROJECT_UPDATED", "Dự án được cập nhật"
        TASK_COMPLETED = "TASK_COMPLETED", "Nhiệm vụ hoàn thành"
        DEPARTMENT_ROLE = "DEPARTMENT_ROLE", "Thay đổi nhân sự phòng ban"

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="notifications")
    type = models.CharField(max_length=40, choices=Type.choices)
    title = models.CharField(max_length=200)
    message = models.TextField()
    url = models.CharField(max_length=255, blank=True)
    is_read = models.BooleanField(default=False, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["user", "is_read"])]

    def __str__(self):
        return self.title
