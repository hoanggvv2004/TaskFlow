from django.urls import path

from accounts import views

app_name = "accounts"

urlpatterns = [
    path("login/", views.login_view, name="login"),
    path("register/", views.register_view, name="register"),
    path("logout/", views.logout_view, name="logout"),
    path("password-reset/", views.password_reset_request, name="password_reset"),
    path("password-reset/<uidb64>/<token>/", views.password_reset_confirm, name="password_reset_confirm"),
    path("profile/", views.profile_view, name="profile"),
    path("settings/", views.settings_view, name="settings"),
    path("team/", views.team_view, name="team"),
    path("departments/", views.department_list, name="departments"),
    path("departments/mine/", views.own_department, name="own_department"),
    path("departments/<int:department_id>/", views.department_detail, name="department_detail"),
    path("departments/<int:department_id>/members/add/", views.department_member_add, name="department_member_add"),
    path("departments/<int:department_id>/members/<int:user_id>/remove/", views.department_member_remove, name="department_member_remove"),
    path("departments/<int:department_id>/members/<int:user_id>/role/", views.department_role, name="department_role"),
    path("departments/create/", views.department_form, name="department_create"),
    path("departments/<int:department_id>/edit/", views.department_form, name="department_edit"),
    path("departments/<int:department_id>/delete/", views.department_delete, name="department_delete"),
    path("users/", views.admin_user_list, name="admin_users"),
    path("users/create/", views.admin_user_create, name="admin_user_create"),
    path("users/<int:user_id>/", views.user_detail, name="user_detail"),
    path("users/<int:user_id>/edit/", views.admin_user_edit, name="admin_user_edit"),
    path("users/<int:user_id>/toggle/", views.admin_user_toggle, name="admin_user_toggle"),
    path("users/<int:user_id>/reset-password/", views.admin_user_reset_password, name="admin_user_reset_password"),
]
