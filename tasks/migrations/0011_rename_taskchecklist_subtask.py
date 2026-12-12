import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("tasks", "0010_remove_taskpriority_changed_by_and_more"),
    ]

    operations = [
        migrations.RenameModel(old_name="TaskChecklist", new_name="SubTask"),
        migrations.AlterField(
            model_name="subtask",
            name="task",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.CASCADE, related_name="subtasks", to="tasks.task"
            ),
        ),
        migrations.AlterField(
            model_name="subtask",
            name="created_by",
            field=models.ForeignKey(
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name="created_subtasks",
                to=settings.AUTH_USER_MODEL,
            ),
        ),
    ]
