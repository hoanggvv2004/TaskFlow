from django import forms
from django.contrib.auth import authenticate, get_user_model
from django.contrib.auth.forms import SetPasswordForm
from django.core.exceptions import ValidationError
from django.db.models import Q

from accounts.department_services import open_task_blocker
from accounts.models import Department

User = get_user_model()


class RegisterForm(forms.ModelForm):
    password1 = forms.CharField(
        label="Mật khẩu",
        widget=forms.PasswordInput(attrs={"class": "form-control", "placeholder": "Tối thiểu 8 ký tự"}),
        min_length=8,
    )
    password2 = forms.CharField(
        label="Xác nhận mật khẩu",
        widget=forms.PasswordInput(attrs={"class": "form-control", "placeholder": "Nhập lại mật khẩu"}),
    )

    class Meta:
        model = User
        fields = ["first_name", "email", "username"]
        widgets = {
            "first_name": forms.TextInput(attrs={"class": "form-control", "placeholder": "Họ và tên"}),
            "email": forms.EmailInput(attrs={"class": "form-control", "placeholder": "you@company.com"}),
            "username": forms.TextInput(attrs={"class": "form-control", "placeholder": "tên đăng nhập"}),
        }
        labels = {
            "first_name": "Họ tên",
            "email": "Email",
            "username": "Tên đăng nhập",
        }

    def clean_email(self):
        email = self.cleaned_data["email"].strip().lower()
        if User.all_objects.filter(email__iexact=email).exists():
            raise ValidationError("Email đã được sử dụng.")
        return email

    def clean_username(self):
        username = self.cleaned_data["username"].strip()
        if User.all_objects.filter(username__iexact=username).exists():
            raise ValidationError("Username đã tồn tại.")
        return username

    def clean(self):
        cleaned = super().clean()
        if cleaned.get("password1") != cleaned.get("password2"):
            self.add_error("password2", "Mật khẩu xác nhận không khớp.")
        return cleaned

    def save(self, commit=True):
        user = super().save(commit=False)
        user.email = self.cleaned_data["email"].lower()
        user.set_password(self.cleaned_data["password1"])
        user.role = User.Role.MEMBER
        if commit:
            user.save()
        return user


class LoginForm(forms.Form):
    username = forms.CharField(
        label="Tên đăng nhập hoặc email",
        widget=forms.TextInput(attrs={"class": "form-control", "placeholder": "tên đăng nhập hoặc email", "autofocus": True}),
    )
    password = forms.CharField(
        label="Mật khẩu",
        widget=forms.PasswordInput(attrs={"class": "form-control", "placeholder": "Mật khẩu", "id": "loginPassword"}),
    )
    remember_me = forms.BooleanField(
        required=False,
        initial=True,
        label="Ghi nhớ đăng nhập",
        widget=forms.CheckboxInput(attrs={"class": "form-check-input"}),
    )

    def __init__(self, request=None, *args, **kwargs):
        self.request = request
        self.user = None
        super().__init__(*args, **kwargs)

    def clean(self):
        cleaned = super().clean()
        username = cleaned.get("username")
        password = cleaned.get("password")
        if username and password:
            user = authenticate(self.request, username=username, password=password)
            if user is None:
                raise ValidationError("Thông tin đăng nhập không đúng hoặc tài khoản đã bị khóa.")
            self.user = user
        return cleaned

    def get_user(self):
        return self.user


class ProfileForm(forms.ModelForm):
    class Meta:
        model = User
        fields = ["first_name", "last_name", "phone", "job_title", "bio", "address", "avatar"]
        widgets = {
            "first_name": forms.TextInput(attrs={"class": "form-control", "placeholder": "Tên"}),
            "last_name": forms.TextInput(attrs={"class": "form-control", "placeholder": "Họ"}),
            "phone": forms.TextInput(attrs={"class": "form-control", "placeholder": "Số điện thoại"}),
            "job_title": forms.TextInput(attrs={"class": "form-control", "placeholder": "Chức vụ"}),
            "bio": forms.Textarea(attrs={"class": "form-control", "rows": 4, "placeholder": "Giới thiệu ngắn"}),
            "address": forms.TextInput(attrs={"class": "form-control", "placeholder": "Địa chỉ"}),
            "avatar": forms.ClearableFileInput(attrs={"class": "form-control"}),
        }
        labels = {
            "phone": "Số điện thoại",
            "job_title": "Chức vụ",
            "bio": "Giới thiệu",
            "address": "Địa chỉ",
            "avatar": "Ảnh đại diện",
        }


class PreferenceForm(forms.ModelForm):
    class Meta:
        model = User
        fields = ["email_notification", "browser_notification"]
        widgets = {
            "email_notification": forms.CheckboxInput(attrs={"class": "form-check-input"}),
            "browser_notification": forms.CheckboxInput(attrs={"class": "form-check-input"}),
        }
        labels = {
            "email_notification": "Thông báo qua email",
            "browser_notification": "Thông báo trên trình duyệt",
        }


class PasswordChangeFormCustom(forms.Form):
    old_password = forms.CharField(
        label="Mật khẩu hiện tại",
        widget=forms.PasswordInput(attrs={"class": "form-control"}),
    )
    new_password1 = forms.CharField(
        label="Mật khẩu mới",
        widget=forms.PasswordInput(attrs={"class": "form-control"}),
        min_length=8,
    )
    new_password2 = forms.CharField(
        label="Xác nhận mật khẩu mới",
        widget=forms.PasswordInput(attrs={"class": "form-control"}),
    )

    def __init__(self, user, *args, **kwargs):
        self.user = user
        super().__init__(*args, **kwargs)

    def clean_old_password(self):
        password = self.cleaned_data["old_password"]
        if not self.user.check_password(password):
            raise ValidationError("Mật khẩu hiện tại không đúng.")
        return password

    def clean(self):
        cleaned = super().clean()
        if cleaned.get("new_password1") != cleaned.get("new_password2"):
            self.add_error("new_password2", "Mật khẩu xác nhận không khớp.")
        return cleaned

    def save(self):
        self.user.set_password(self.cleaned_data["new_password1"])
        self.user.save(update_fields=["password"])
        return self.user


class PasswordResetRequestForm(forms.Form):
    email = forms.EmailField(
        widget=forms.EmailInput(attrs={"class": "form-control", "placeholder": "Email đã đăng ký"})
    )


class PasswordResetConfirmForm(SetPasswordForm):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["new_password1"].widget.attrs.update({"class": "form-control"})
        self.fields["new_password2"].widget.attrs.update({"class": "form-control"})

    def clean_new_password1(self):
        password = self.cleaned_data.get("new_password1")
        if password and len(password) < 8:
            raise ValidationError("Mật khẩu phải có ít nhất 8 ký tự.")
        return password

    def validate_password_for_user(self, user, password_field_name="password2"):
        # Bỏ qua AUTH_PASSWORD_VALIDATORS của Django (giống form đăng ký / đổi mật khẩu);
        # chỉ giữ kiểm tra độ dài và khớp xác nhận.
        return


class AdminUserForm(forms.ModelForm):
    password = forms.CharField(
        required=False,
        label="Mật khẩu",
        widget=forms.PasswordInput(attrs={"class": "form-control"}),
        min_length=8,
    )
    password_confirm = forms.CharField(
        required=False,
        label="Xác nhận mật khẩu",
        widget=forms.PasswordInput(attrs={"class": "form-control"}),
    )

    class Meta:
        model = User
        fields = [
            "username",
            "email",
            "first_name",
            "last_name",
            "role",
            "department",
            "job_title",
            "phone",
            "is_active",
        ]
        widgets = {
            "username": forms.TextInput(attrs={"class": "form-control"}),
            "email": forms.EmailInput(attrs={"class": "form-control"}),
            "first_name": forms.TextInput(attrs={"class": "form-control"}),
            "last_name": forms.TextInput(attrs={"class": "form-control"}),
            "role": forms.Select(attrs={"class": "form-select"}),
            "department": forms.Select(attrs={"class": "form-select"}),
            "job_title": forms.TextInput(attrs={"class": "form-control"}),
            "phone": forms.TextInput(attrs={"class": "form-control"}),
            "is_active": forms.CheckboxInput(attrs={"class": "form-check-input"}),
        }
        labels = {"role": "Vai trò", "job_title": "Chức vụ", "phone": "Số điện thoại"}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["department"].queryset = Department.objects.filter(
            Q(is_active=True) | Q(pk=self.instance.department_id)
        )
        self.fields["department"].empty_label = "Chưa phân phòng"

    def clean_department(self):
        department = self.cleaned_data["department"]
        user = self.instance
        if not user.pk:
            return department
        # Trưởng/phó phòng chuyển đi thì phó phòng tự lên thay (xem department_services).
        message = open_task_blocker(user, getattr(department, "pk", None))
        if message:
            raise ValidationError(message)
        return department

    def clean(self):
        cleaned = super().clean()
        password = cleaned.get("password")
        confirm = cleaned.get("password_confirm")
        if "password" not in self.errors and (password or confirm) and password != confirm:
            self.add_error("password_confirm", "Mật khẩu xác nhận không khớp.")
        return cleaned

    def clean_email(self):
        email = self.cleaned_data["email"].strip().lower()
        qs = User.all_objects.filter(email__iexact=email)
        if self.instance.pk:
            qs = qs.exclude(pk=self.instance.pk)
        if qs.exists():
            raise ValidationError("Email đã được sử dụng.")
        return email

    def save(self, commit=True):
        user = super().save(commit=False)
        password = self.cleaned_data.get("password")
        if password:
            user.set_password(password)
        if user.role == User.Role.ADMIN:
            user.is_staff = True
        if commit:
            user.save()
        return user


class DepartmentForm(forms.ModelForm):
    class Meta:
        model = Department
        fields = ["name", "manager", "deputy", "description"]
        widgets = {
            "name": forms.TextInput(attrs={"class": "form-control"}),
            "manager": forms.Select(attrs={"class": "form-select"}),
            "deputy": forms.Select(attrs={"class": "form-select"}),
            "description": forms.Textarea(attrs={"class": "form-control", "rows": 3}),
        }
        error_messages = {
            "name": {
                "required": "Vui lòng nhập tên phòng ban.",
                "unique": "Tên phòng ban đã tồn tại.",
                "max_length": "Tên phòng ban tối đa 100 ký tự.",
            },
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, label_suffix="", **kwargs)
        # Chỉ quản lý dự án đang hoạt động, chưa giữ chức trưởng/phó phòng nơi khác mới được chọn.
        own = self.instance.pk or None
        eligible = User.objects.filter(role=User.Role.PROJECT_MANAGER, is_active=True).filter(
            Q(managed_department__isnull=True) | Q(managed_department=own),
            Q(deputy_department__isnull=True) | Q(deputy_department=own),
        ).order_by("first_name", "username")
        for name, empty in (("manager", "Chưa bổ nhiệm"), ("deputy", "Chưa bổ nhiệm")):
            self.fields[name].queryset = eligible
            self.fields[name].empty_label = empty
            self.fields[name].label_from_instance = (
                lambda user: f"{user.get_display_name()} (@{user.username})"
            )
        self.fields["deputy"].help_text = "Bắt buộc khi đã có trưởng phòng; sẽ thay trưởng phòng khi họ nghỉ việc hoặc chuyển phòng."

    def clean(self):
        cleaned = super().clean()
        manager, deputy = cleaned.get("manager"), cleaned.get("deputy")
        if manager and not deputy:
            self.add_error("deputy", "Phòng có trưởng phòng thì phải có phó phòng.")
        elif deputy and not manager:
            self.add_error("manager", "Hãy chọn trưởng phòng trước khi bổ nhiệm phó phòng.")
        elif manager and deputy and manager.pk == deputy.pk:
            self.add_error("deputy", "Phó phòng phải là người khác trưởng phòng.")
        for field, person in (("manager", manager), ("deputy", deputy)):
            if person and not self.has_error(field):
                message = open_task_blocker(person, self.instance.pk)
                if message:
                    self.add_error(field, f"{person.get_display_name()} còn công việc mở ở phòng khác. {message}")
        return cleaned
