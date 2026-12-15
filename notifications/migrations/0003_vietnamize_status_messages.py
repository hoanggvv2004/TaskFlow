from django.db import migrations

REPLACEMENTS = [
    (" chuyển sang To-do.", " chuyển sang Mới."),
    (" chuyển sang In Progress.", " chuyển sang Đang làm."),
    (" chuyển sang Review.", " chuyển sang Chờ duyệt."),
    (" chuyển sang Completed.", " chuyển sang Đã duyệt."),
    (" chuyển sang Blocked.", " chuyển sang Bị chặn."),
]


def forwards(apps, schema_editor):
    Notification = apps.get_model("notifications", "Notification")
    for old, new in REPLACEMENTS:
        for item in Notification.objects.filter(message__endswith=old):
            item.message = item.message[: -len(old)] + new
            item.save(update_fields=["message"])


class Migration(migrations.Migration):
    dependencies = [("notifications", "0002_alter_notification_type")]
    operations = [migrations.RunPython(forwards, migrations.RunPython.noop)]
