from django.contrib import admin
from django.contrib.auth.admin import UserAdmin as BaseUserAdmin

from accounts.models import User


@admin.register(User)
class UserAdmin(BaseUserAdmin):
    list_display = ("username", "email", "get_display_name", "role", "is_active", "is_deleted")
    list_filter = ("role", "is_active", "is_deleted")
    search_fields = ("username", "email", "first_name", "last_name")
    fieldsets = BaseUserAdmin.fieldsets + (
        (
            "TaskFlow",
            {
                "fields": (
                    "role",
                    "phone",
                    "job_title",
                    "bio",
                    "address",
                    "avatar",
                    "language",
                    "email_notification",
                    "browser_notification",
                    "is_deleted",
                    "deleted_at",
                )
            },
        ),
    )
