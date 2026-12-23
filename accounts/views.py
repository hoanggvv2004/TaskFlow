import logging

from django.http import JsonResponse
from django.views.decorators.http import require_POST
from django.conf import settings
from django.contrib import messages
from django.contrib.auth import get_user_model, login, logout, update_session_auth_hash
from django.contrib.auth.decorators import login_required
from django.contrib.auth.tokens import default_token_generator
from django.core.exceptions import PermissionDenied
from django.core.mail import send_mail
from django.core.paginator import Paginator
from django.db import IntegrityError, transaction
from django.db.models import ProtectedError
from django.db.models import Count, Q
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.encoding import force_bytes, force_str
from django.utils.http import url_has_allowed_host_and_scheme, urlsafe_base64_decode, urlsafe_base64_encode

from accounts.forms import (
    AdminUserForm,
    DepartmentForm,
    LoginForm,
    PasswordChangeFormCustom,
    PasswordResetConfirmForm,
    PasswordResetRequestForm,
    PreferenceForm,
    ProfileForm,
    RegisterForm,
)
from accounts import department_services as dept_svc
from accounts.models import Department
from activity.models import ActivityLog
from core.permissions import is_admin, is_department_head
from core.utils import safe_int
from projects.models import Project
from tasks.models import Task

logger = logging.getLogger("taskflow")
User = get_user_model()


def register_view(request):
    if request.user.is_authenticated:
        return redirect("dashboard:home")
    form = RegisterForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        user = form.save()
        login(request, user, backend="accounts.backends.UsernameOrEmailBackend")
        messages.success(request, "Tạo tài khoản thành công.")
        return redirect("dashboard:home")
    return render(request, "accounts/register.html", {"form": form})


def login_view(request):
    if request.user.is_authenticated:
        return redirect("dashboard:home")
    form = LoginForm(request, data=request.POST or None)
    if request.method == "POST" and form.is_valid():
        user = form.get_user()
        login(request, user, backend="accounts.backends.UsernameOrEmailBackend")
        if form.cleaned_data.get("remember_me"):
            request.session.set_expiry(60 * 60 * 24 * 14)
        else:
            request.session.set_expiry(0)
        messages.success(request, f"Chào mừng trở lại, {user.get_display_name()}.")
        next_url = request.GET.get("next") or ""
        if not url_has_allowed_host_and_scheme(
            next_url, allowed_hosts={request.get_host()}, require_https=request.is_secure()
        ):
            next_url = reverse("dashboard:home")
        return redirect(next_url)
    if request.method == "POST":
        logger.warning("Authentication error for login=%s", request.POST.get("username"))
    return render(request, "accounts/login.html", {"form": form})


def logout_view(request):
    logout(request)
    messages.info(request, "Bạn đã đăng xuất.")
    return redirect("accounts:login")


def password_reset_request(request):
    form = PasswordResetRequestForm(request.POST or None)
    reset_link = None
    if request.method == "POST" and form.is_valid():
        email = form.cleaned_data["email"]
        user = User.objects.filter(email__iexact=email).first()
        if user:
            uid = urlsafe_base64_encode(force_bytes(user.pk))
            token = default_token_generator.make_token(user)
            reset_link = request.build_absolute_uri(
                reverse("accounts:password_reset_confirm", args=[uid, token])
            )
            try:
                send_mail(
                    "Đặt lại mật khẩu TaskFlow",
                    f"Nhấn vào liên kết sau để đặt lại mật khẩu:\n{reset_link}",
                    settings.DEFAULT_FROM_EMAIL,
                    [user.email],
                    fail_silently=True,
                )
            except Exception:
                logger.exception("Failed to send reset email to %s", user.email)
            logger.info("Password reset requested for user=%s", user.username)
        messages.success(request, "Nếu email tồn tại, hệ thống đã tạo liên kết đặt lại mật khẩu.")
        return render(
            request,
            "accounts/password_reset_done.html",
            {"reset_link": reset_link if settings.DEBUG else None},
        )
    return render(request, "accounts/password_reset.html", {"form": form})


def password_reset_confirm(request, uidb64, token):
    try:
        uid = force_str(urlsafe_base64_decode(uidb64))
        user = User.all_objects.get(pk=uid)
    except (User.DoesNotExist, ValueError, TypeError, OverflowError):
        user = None
    if user is None or not default_token_generator.check_token(user, token):
        messages.error(request, "Liên kết đặt lại mật khẩu không hợp lệ hoặc đã hết hạn.")
        return redirect("accounts:password_reset")
    form = PasswordResetConfirmForm(user, request.POST or None)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, "Đặt lại mật khẩu thành công. Hãy đăng nhập.")
        return redirect("accounts:login")
    return render(request, "accounts/password_reset_confirm.html", {"form": form})


@login_required
def profile_view(request):
    return render(request, "accounts/profile.html", {"profile_user": request.user})


@login_required
def settings_view(request):
    profile_form = ProfileForm(instance=request.user)
    password_form = PasswordChangeFormCustom(request.user)
    preference_form = PreferenceForm(instance=request.user)
    if request.method == "POST":
        action = request.POST.get("action")
        if action == "profile":
            profile_form = ProfileForm(request.POST, request.FILES, instance=request.user)
            if profile_form.is_valid():
                profile_form.save()
                messages.success(request, "Cập nhật hồ sơ thành công.")
                return redirect("accounts:settings")
        elif action == "password":
            password_form = PasswordChangeFormCustom(request.user, request.POST)
            if password_form.is_valid():
                password_form.save()
                update_session_auth_hash(request, request.user)
                messages.success(request, "Đổi mật khẩu thành công.")
                return redirect("accounts:settings")
        elif action == "preferences":
            preference_form = PreferenceForm(request.POST, instance=request.user)
            if preference_form.is_valid():
                preference_form.save()
                messages.success(request, "Đã lưu tùy chọn.")
                return redirect("accounts:settings")
    return render(
        request,
        "accounts/settings.html",
        {
            "profile_form": profile_form,
            "password_form": password_form,
            "preference_form": preference_form,
        },
    )


@login_required
def team_view(request):
    if is_admin(request.user):
        return redirect("accounts:admin_users")
    users = User.objects.filter(project_memberships__project__members__user=request.user).distinct()
    query = (request.GET.get("q") or "").strip()
    role = request.GET.get("role") or ""
    if query:
        users = users.filter(
            Q(username__icontains=query)
            | Q(first_name__icontains=query)
            | Q(last_name__icontains=query)
            | Q(email__icontains=query)
        )
    if role:
        users = users.filter(role=role)
    users = users.annotate(
        project_count=Count("project_memberships", distinct=True),
        task_count=Count("task_assignments", distinct=True),
    ).order_by("first_name", "username")
    paginator = Paginator(users, int(request.GET.get("page_size", 10)))
    page = paginator.get_page(request.GET.get("page"))
    return render(request, "accounts/team.html", {"page": page, "query": query, "role": role})


def _require_admin(user):
    if not is_admin(user):
        raise PermissionDenied("Chỉ Admin mới truy cập được khu vực này.")


@login_required
def department_list(request):
    _require_admin(request.user)
    departments = Department.objects.select_related("manager").annotate(
        staff_count=Count("staff", filter=Q(staff__is_deleted=False), distinct=True),
        project_count=Count("projects", filter=Q(projects__is_deleted=False), distinct=True),
    )
    return render(request, "accounts/departments.html", {"departments": departments})


@login_required
def department_detail(request, department_id):
    _require_admin(request.user)
    department = get_object_or_404(Department.objects.select_related("manager"), pk=department_id)
    staff = department.staff.filter(is_active=True, is_deleted=False).order_by("first_name", "username")
    candidates = User.objects.filter(
        department__isnull=True, is_active=True,
    ).exclude(role=User.Role.ADMIN).order_by("first_name", "username")
    projects = Project.objects.filter(department=department).with_current().order_by("archived_at", "name")
    return render(request, "accounts/department_detail.html", {
        "department": department, "staff": staff, "candidates": candidates, "projects": projects,
        "logs": department.logs.select_related("user", "actor")[:20],
        "leader_ids": {department.manager_id, department.deputy_id} - {None},
    })


@login_required
@require_POST
def department_member_add(request, department_id):
    _require_admin(request.user)
    department = get_object_or_404(Department, pk=department_id)
    user_ids = [safe_int(v) for v in request.POST.getlist("users")]
    users = User.objects.filter(
        pk__in=[v for v in user_ids if v], department__isnull=True, is_active=True,
    ).exclude(role=User.Role.ADMIN)
    count = 0
    for user in users:
        dept_svc.add_to_department(user, department, request.user)
        count += 1
    if count:
        messages.success(request, f"Đã thêm {count} thành viên vào phòng.")
    else:
        messages.error(request, "Vui lòng chọn ít nhất một nhân sự hợp lệ để thêm.")
    return redirect("accounts:department_detail", department_id=department.pk)


@login_required
@require_POST
@transaction.atomic
def department_member_remove(request, department_id, user_id):
    _require_admin(request.user)
    department = get_object_or_404(Department, pk=department_id)
    user = get_object_or_404(User.objects.select_for_update(), pk=user_id, department=department)
    from tasks.models import Task

    if Task.objects.open_tasks().filter(assignments__user=user, project__department=department).exists():
        messages.error(request, "Thành viên còn nhiệm vụ đang mở trong phòng. Hãy bàn giao trước khi xóa.")
    else:
        dept_svc.remove_from_department(user, department, request.user)
        messages.success(request, f"Đã xóa {user.get_display_name()} khỏi phòng.")
    return redirect("accounts:department_detail", department_id=department.pk)


@login_required
@require_POST
def department_role(request, department_id, user_id):
    """Bổ nhiệm nhanh một thành viên làm trưởng phòng hoặc phó phòng."""
    _require_admin(request.user)
    department = get_object_or_404(Department, pk=department_id)
    user = get_object_or_404(User.objects.filter(is_active=True), pk=user_id, department=department)
    error = dept_svc.change_role(department, user, request.POST.get("role"), request.user)
    if error:
        messages.error(request, error)
    else:
        messages.success(request, "Đã cập nhật vai trò trong phòng.")
    return redirect("accounts:department_detail", department_id=department.pk)


@login_required
@require_POST
def department_delete(request, department_id):
    _require_admin(request.user)
    department = get_object_or_404(Department, pk=department_id)
    name = department.name
    try:
        with transaction.atomic():
            department.delete()
    except ProtectedError:
        messages.error(
            request,
            f"Không thể xóa phòng {name} vì vẫn còn nhân sự hoặc dự án thuộc phòng. "
            "Hãy chuyển họ sang phòng khác hoặc chuyển dự án trước.",
        )
        return redirect("accounts:departments")
    messages.success(request, f"Đã xóa phòng ban {name}.")
    return redirect("accounts:departments")


@login_required
def own_department(request):
    user = request.user
    if is_admin(user):
        return redirect("accounts:departments")

    department = user.department
    context = {"department": department, "is_head": is_department_head(user)}
    if department:
        context["staff"] = department.staff.filter(is_active=True).order_by("first_name", "username")
        context["projects"] = Project.objects.filter(
            department=department, members__user=user,
        ).with_current().order_by("archived_at", "name")
    return render(request, "accounts/own_department.html", context)


@login_required
def department_form(request, department_id=None):
    _require_admin(request.user)
    department = get_object_or_404(Department, pk=department_id) if department_id else None
    form = DepartmentForm(request.POST if request.method == "POST" else None, instance=department)
    if request.method == "POST" and form.is_valid():
        try:
            with transaction.atomic():
                manager, deputy = form.cleaned_data["manager"], form.cleaned_data["deputy"]
                old = Department.objects.filter(pk=department.pk).first() if department else None
                saved = form.save(commit=False)
                # Trưởng/phó phòng được gán qua apply_leadership để ghi lịch sử và báo người được bổ nhiệm.
                saved.manager, saved.deputy = (old.manager, old.deputy) if old else (None, None)
                saved.save()
                dept_svc.apply_leadership(saved, manager, deputy, request.user)
        except IntegrityError:
            form.add_error(None, "Tên phòng, trưởng phòng hoặc phó phòng đã được sử dụng.")
        else:
            if not form.errors:
                messages.success(request, "Đã lưu phòng ban.")
                return redirect("accounts:departments")
    return render(request, "accounts/department_form.html", {"form": form, "department": department})


@login_required
def admin_user_list(request):
    _require_admin(request.user)
    users = User.all_objects.select_related("department")
    query = (request.GET.get("q") or "").strip()
    role = request.GET.get("role") or ""
    status = request.GET.get("status") or ""
    department_id = safe_int(request.GET.get("department"))
    if department_id:
        users = users.filter(department_id=department_id)
    if query:
        users = users.filter(
            Q(username__icontains=query)
            | Q(email__icontains=query)
            | Q(first_name__icontains=query)
            | Q(last_name__icontains=query)
        )
    if role:
        users = users.filter(role=role)
    if status == "active":
        users = users.filter(is_active=True, is_deleted=False)
    elif status == "locked":
        users = users.filter(is_active=False)
    users = users.annotate(
        project_count=Count("project_memberships", distinct=True),
        task_count=Count("task_assignments", distinct=True),
    ).order_by("-date_joined")
    page = Paginator(users, int(request.GET.get("page_size", 10))).get_page(request.GET.get("page"))
    return render(
        request,
        "accounts/admin_users.html",
        {"page": page, "query": query, "role": role, "status": status,
         "department_id": department_id, "departments": Department.objects.all()},
    )


@login_required
def admin_user_create(request):
    _require_admin(request.user)
    form = AdminUserForm(request.POST or None)
    if request.method == "POST" and request.POST.get("validate_only"):
        return JsonResponse({"valid": form.is_valid()})
    if request.method == "POST" and form.is_valid():
        user = form.save(commit=False)
        if not form.cleaned_data.get("password"):
            user.set_password("Welcome@123")
            user.save()
            messages.success(request, "Đã tạo tài khoản. Mật khẩu mặc định là Welcome@123.")
        else:
            user.save()
            messages.success(request, "Đã tạo tài khoản.")
        if user.department_id:
            dept_svc.log(user.department, dept_svc.Action.JOINED, user, request.user)
        return redirect("accounts:admin_users")
    return render(request, "accounts/admin_user_form.html", {"form": form, "title": "Thêm người dùng"})


@login_required
@transaction.atomic
def admin_user_edit(request, user_id):
    _require_admin(request.user)
    users = User.all_objects.select_for_update() if request.method == "POST" else User.all_objects
    user = get_object_or_404(users, pk=user_id)
    form = AdminUserForm(request.POST or None, instance=user)
    if request.method == "POST" and form.is_valid():
        old_department_id = User.all_objects.values_list("department_id", flat=True).get(pk=user.pk)
        form.save()
        dept_svc.sync_user_change(user, old_department_id, request.user)
        messages.success(request, "Cập nhật người dùng thành công.")
        return redirect("accounts:user_detail", user_id=user.pk)
    return render(request, "accounts/admin_user_form.html", {"form": form, "title": "Sửa người dùng", "target": user})


@login_required
def admin_user_toggle(request, user_id):
    _require_admin(request.user)
    user = get_object_or_404(User.all_objects, pk=user_id)
    if request.method == "POST":
        if user == request.user:
            messages.error(request, "Không thể khóa tài khoản đang đăng nhập.")
        elif user.is_active:
            user.lock(request.user)
            messages.success(request, "Đã khóa tài khoản.")
        else:
            user.unlock()
            messages.success(request, "Đã mở khóa tài khoản.")
    return redirect("accounts:user_detail", user_id=user.pk)


@login_required
def admin_user_reset_password(request, user_id):
    _require_admin(request.user)
    user = get_object_or_404(User.all_objects, pk=user_id)
    if request.method == "POST":
        user.set_password("Welcome@123")
        user.save(update_fields=["password"])
        messages.success(request, "Đã đặt lại mật khẩu thành Welcome@123.")
    return redirect("accounts:user_detail", user_id=user.pk)


@login_required
def user_detail(request, user_id):
    user = get_object_or_404(User.all_objects, pk=user_id)
    if not is_admin(request.user) and request.user.pk != user.pk:
        shared = Project.objects.filter(members__user=request.user).filter(members__user=user).exists()
        if not shared:
            raise PermissionDenied("Bạn không có quyền xem hồ sơ này.")
    projects = Project.objects.with_current().filter(members__user=user).select_related("owner").distinct()
    tasks = Task.objects.with_current().filter(assignments__user=user).select_related("project").distinct()
    logs = ActivityLog.objects.filter(user=user)[:30]
    return render(
        request,
        "accounts/user_detail.html",
        {"profile_user": user, "projects": projects, "tasks": tasks, "logs": logs},
    )
