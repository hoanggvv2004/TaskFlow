import re

from django import forms
from django.db.models import Q

from core.models import Priority, Status
from projects.models import ProjectMember
from tasks.models import Task, TaskAssignment, TaskTransition, TaskType
from tasks.services import assignable_members, validate_task_schedule
from tasks.workflow import available_statuses, initial_status


class DateInput(forms.DateInput):
    input_type = "date"


class TypeSelect(forms.Select):
    """Ô chọn loại công việc, gắn data-hours (giờ ước tính mặc định) vào từng lựa chọn."""

    hours = {}

    def create_option(self, name, value, label, selected, index, subindex=None, attrs=None):
        option = super().create_option(name, value, label, selected, index, subindex, attrs)
        hours = self.hours.get(str(getattr(value, "value", value)))
        if hours:
            option["attrs"]["data-hours"] = hours
        return option


class TaskForm(forms.ModelForm):
    priority = forms.ModelChoiceField(
        queryset=Priority.objects.filter(scope="TASK"),
        widget=forms.Select(attrs={"class": "form-select"}),
        label="Mức ưu tiên",
    )
    assignees = forms.ModelMultipleChoiceField(
        queryset=ProjectMember.objects.none(),
        required=False,
        widget=forms.SelectMultiple(attrs={"class": "form-select", "size": "6"}),
        label="Người phụ trách",
    )
    confirm_outside_deadline = forms.BooleanField(
        required=False,
        label="Xác nhận hạn nhiệm vụ ngoài hạn chót dự án",
        widget=forms.CheckboxInput(attrs={"class": "form-check-input"}),
    )

    class Meta:
        model = Task
        fields = [
            "title",
            "description",
            "priority",
            "task_type",
            "start_date",
            "due_date",
            "estimated_hours",
            "progress",
        ]
        widgets = {
            "title": forms.TextInput(attrs={"class": "form-control", "placeholder": "Tiêu đề nhiệm vụ"}),
            "description": forms.Textarea(attrs={"class": "form-control", "rows": 4, "placeholder": "Mô tả công việc"}),
            "priority": forms.Select(attrs={"class": "form-select"}),
            "task_type": TypeSelect(attrs={"class": "form-select"}),
            "start_date": DateInput(attrs={"class": "form-control"}),
            "due_date": DateInput(attrs={"class": "form-control"}),
            "estimated_hours": forms.NumberInput(attrs={"class": "form-control", "step": "0.5", "min": "0"}),
            "progress": forms.NumberInput(attrs={"class": "form-control", "min": "0", "max": "100"}),
        }
        labels = {
            "title": "Tiêu đề",
            "description": "Mô tả",
            "priority": "Mức ưu tiên",
            "task_type": "Loại công việc",
            "start_date": "Ngày bắt đầu",
            "due_date": "Hạn hoàn thành",
            "estimated_hours": "Số giờ ước tính",
            "progress": "Tiến độ",
        }

    def __init__(self, *args, project, **kwargs):
        super().__init__(*args, **kwargs)
        self.project = project
        self.status = self.instance.status if self.instance.pk else initial_status(project)
        self.instance.project = project
        if self.instance.pk:
            self.initial["priority"] = self.instance.priority_id
        if not self.instance.pk:
            self.instance._pending_status = self.status
        self.fields["task_type"].queryset = project.task_types.filter(
            Q(is_active=True) | Q(pk=self.instance.task_type_id)
        )
        self.fields["task_type"].widget.hours = {
            str(pk): f"{hours:f}".rstrip("0").rstrip(".")
            for pk, hours in self.fields["task_type"].queryset.exclude(default_hours__isnull=True)
            .values_list("pk", "default_hours") if hours
        }
        members = assignable_members(project)
        if self.instance.pk:
            existing_user_ids = list(
                TaskAssignment.objects.filter(task=self.instance).values_list("user_id", flat=True)
            )
            members = ProjectMember.objects.filter(
                Q(pk__in=members.values("pk"))
                | Q(project=project, user_id__in=existing_user_ids)
            )
            self.fields["assignees"].initial = list(
                ProjectMember.objects.filter(project=project, user_id__in=existing_user_ids)
                .order_by("pk")
                .values_list("pk", flat=True)
            )
        self.fields["assignees"].queryset = members.select_related("user").order_by("pk")
        self.fields["assignees"].label_from_instance = lambda member: member.user.get_display_name()
        # Legacy tasks may have NULL dates; they must enter dates when edited.
        self.fields["start_date"].required = True
        self.fields["start_date"].error_messages["required"] = "Vui lòng nhập ngày bắt đầu."
        self.fields["due_date"].required = True
        self.fields["due_date"].error_messages["required"] = "Vui lòng nhập hạn hoàn thành."
        self.fields["start_date"].widget.attrs.update(
            min=project.start_date.isoformat(),
            max=project.end_date.isoformat(),
        )
        self.fields["due_date"].widget.attrs["min"] = project.start_date.isoformat()
        for field in ("estimated_hours",):
            self.fields[field].error_messages.update({
                "max_digits": "Số giờ không được vượt quá 99.999,9 và chỉ được có tối đa một chữ số thập phân.",
                "max_decimal_places": "Số giờ không được vượt quá 99.999,9 và chỉ được có tối đa một chữ số thập phân.",
                "max_whole_digits": "Số giờ không được vượt quá 99.999,9 và chỉ được có tối đa một chữ số thập phân.",
            })

    def clean_progress(self):
        progress = self.cleaned_data.get("progress") or 0
        if self.status.is_completed:
            return 100
        if progress >= 100:
            return 90
        return min(max(progress, 0), 100)

    def clean(self):
        cleaned = super().clean()
        errors = validate_task_schedule(
            self.project,
            cleaned.get("start_date"),
            cleaned.get("due_date"),
            cleaned.get("estimated_hours"),
            None,
            len(cleaned.get("assignees", [])),
            cleaned.get("confirm_outside_deadline"),
        )
        for field, message in errors.items():
            if field in self.errors:
                continue
            self.add_error(field, message)
        return cleaned

    def assignee_user_ids(self):
        return [member.user_id for member in self.cleaned_data.get("assignees", [])]


class QuickTaskForm(forms.Form):
    title = forms.CharField(max_length=255, widget=forms.TextInput(attrs={"class": "form-control", "placeholder": "Tên nhiệm vụ"}))
    priority_id = forms.ModelChoiceField(
        queryset=Priority.objects.filter(scope="TASK"),
        widget=forms.Select(attrs={"class": "form-select"}),
    )
    start_date = forms.DateField(
        required=True,
        error_messages={"required": "Vui lòng nhập ngày bắt đầu."},
        widget=DateInput(attrs={"class": "form-control"}),
    )
    due_date = forms.DateField(
        required=True,
        error_messages={"required": "Vui lòng nhập hạn hoàn thành."},
        widget=DateInput(attrs={"class": "form-control"}),
    )
    task_type = forms.ModelChoiceField(queryset=TaskType.objects.none(), required=False)
    confirm_outside_deadline = forms.BooleanField(required=False)

    def __init__(self, *args, project, **kwargs):
        super().__init__(*args, **kwargs)
        self.project = project
        self.fields["task_type"].queryset = project.task_types.filter(is_active=True)
        self.fields["start_date"].widget.attrs.update(
            min=project.start_date.isoformat(),
            max=project.end_date.isoformat(),
        )
        self.fields["due_date"].widget.attrs["min"] = project.start_date.isoformat()

    def clean(self):
        cleaned = super().clean()
        errors = validate_task_schedule(
            self.project,
            cleaned.get("start_date"),
            cleaned.get("due_date"),
            None,
            None,
            0,
            cleaned.get("confirm_outside_deadline"),
        )
        for field, message in errors.items():
            if field in self.errors:
                continue
            self.add_error(field, message)
        return cleaned


class CommentForm(forms.Form):
    content = forms.CharField(
        widget=forms.Textarea(attrs={"class": "form-control", "rows": 3, "placeholder": "Viết bình luận..."})
    )


class SubtaskForm(forms.Form):
    title = forms.CharField(
        widget=forms.TextInput(attrs={"class": "form-control", "placeholder": "Thêm hạng mục"})
    )


class WorkflowForm(forms.Form):
    statuses = forms.ModelMultipleChoiceField(
        queryset=Status.objects.none(), widget=forms.CheckboxSelectMultiple, label="Các cột được sử dụng",
    )
    initial = forms.ModelChoiceField(
        queryset=Status.objects.none(), widget=forms.Select(attrs={"class": "form-select"}),
        label="Trạng thái khi tạo công việc",
    )

    def __init__(self, *args, project, **kwargs):
        super().__init__(*args, **kwargs)
        statuses = available_statuses(project)
        self.fields["statuses"].queryset = statuses
        self.fields["initial"].queryset = statuses.filter(stage=Status.Stage.TODO)


class TransitionForm(forms.Form):
    source = forms.ModelChoiceField(queryset=Status.objects.none(), label="Từ")
    target = forms.ModelChoiceField(queryset=Status.objects.none(), label="Đến")
    role = forms.ChoiceField(choices=TaskTransition.Role.choices, label="Ai được chuyển")

    def __init__(self, *args, project, **kwargs):
        super().__init__(*args, **kwargs)
        statuses = available_statuses(project)
        for field in self.fields.values():
            field.widget.attrs["class"] = "form-select form-select-sm"
        self.fields["source"].queryset = statuses
        self.fields["target"].queryset = statuses


TransitionFormSet = forms.formset_factory(TransitionForm, extra=0, can_delete=True, max_num=200, validate_max=True)


class StatusForm(forms.ModelForm):
    class Meta:
        model = Status
        fields = ["name", "stage", "color", "sort_order"]
        labels = {"name": "Tên cột", "stage": "Giai đoạn", "color": "Màu", "sort_order": "Thứ tự"}
        widgets = {
            "name": forms.TextInput(attrs={"class": "form-control"}),
            "stage": forms.Select(attrs={"class": "form-select"}),
            "color": forms.TextInput(attrs={"class": "form-control form-control-color", "type": "color"}),
            "sort_order": forms.NumberInput(attrs={"class": "form-control"}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.instance.pk:
            self.fields["stage"].disabled = True

    def clean_color(self):
        color = self.cleaned_data["color"]
        if not re.fullmatch(r"#[a-fA-F0-9]{6}", color):
            raise forms.ValidationError("Màu phải là mã hex 6 ký tự.")
        return color


class TaskTypeForm(forms.ModelForm):
    class Meta:
        model = TaskType
        fields = ["name", "default_hours"]
        labels = {"name": "Tên loại công việc", "default_hours": "Số giờ ước tính mặc định"}
        help_texts = {"default_hours": "Tự điền vào việc mới thuộc loại này khi chưa nhập giờ. Để trống nếu không cần."}
        widgets = {
            "name": forms.TextInput(attrs={"class": "form-control"}),
            "default_hours": forms.NumberInput(attrs={"class": "form-control", "step": "0.5", "min": "0"}),
        }
        error_messages = {
            "default_hours": {
                "max_digits": "Số giờ không được vượt quá 99.999,9 và chỉ có tối đa một chữ số thập phân.",
                "max_decimal_places": "Số giờ không được vượt quá 99.999,9 và chỉ có tối đa một chữ số thập phân.",
                "max_whole_digits": "Số giờ không được vượt quá 99.999,9 và chỉ có tối đa một chữ số thập phân.",
            }
        }

    def clean_default_hours(self):
        hours = self.cleaned_data.get("default_hours")
        if hours is not None and hours < 0:
            raise forms.ValidationError("Số giờ không được âm.")
        return hours
