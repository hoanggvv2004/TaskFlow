from django.test import TestCase
from django.urls import reverse

from accounts.models import User


class LoginTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username="an.nguyen",
            email="an@example.com",
            password="Secret123",
            first_name="Nguyen Van An",
            role=User.Role.MEMBER,
        )

    def test_login_with_username(self):
        response = self.client.post(reverse("accounts:login"), {"username": "an.nguyen", "password": "Secret123"})
        self.assertEqual(response.status_code, 302)

    def test_login_with_email(self):
        response = self.client.post(reverse("accounts:login"), {"username": "an@example.com", "password": "Secret123"})
        self.assertEqual(response.status_code, 302)

    def test_login_rejects_bad_password(self):
        response = self.client.post(reverse("accounts:login"), {"username": "an.nguyen", "password": "wrongpass"})
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "không đúng")

    def test_locked_user_cannot_login(self):
        self.user.is_active = False
        self.user.save(update_fields=["is_active"])
        response = self.client.post(reverse("accounts:login"), {"username": "an.nguyen", "password": "Secret123"})
        self.assertEqual(response.status_code, 200)


class DepartmentPersonnelTests(TestCase):
    """Trưởng phòng nghỉ việc, chuyển phòng, đổi trưởng/phó phòng."""

    def setUp(self):
        from accounts.models import Department

        self.dept = Department.objects.create(name="Kỹ thuật")
        self.other = Department.objects.create(name="Marketing")
        make = lambda name, role=User.Role.PROJECT_MANAGER, dept=self.dept: User.objects.create_user(
            name, f"{name}@test.local", password="Secret123", role=role, department=dept,
        )
        self.head, self.deputy, self.third = make("head"), make("deputy"), make("third")
        self.member = make("member", User.Role.MEMBER)
        self.admin = make("boss", User.Role.ADMIN, None)
        self.dept.manager, self.dept.deputy = self.head, self.deputy
        self.dept.save()

    def test_form_requires_deputy_when_head_set(self):
        self.client.force_login(self.admin)
        url = reverse("accounts:department_edit", args=[self.dept.pk])
        data = {"name": "Kỹ thuật", "manager": self.third.pk}
        self.assertEqual(self.client.post(url, data).status_code, 200)
        data["deputy"] = self.third.pk
        self.assertEqual(self.client.post(url, data).status_code, 200)  # trùng người
        data["deputy"] = self.head.pk
        self.assertEqual(self.client.post(url, {**data, "deputy": ""}).status_code, 200)
        self.assertEqual(self.client.post(url, data).status_code, 302)
        self.dept.refresh_from_db()
        self.assertEqual((self.dept.manager, self.dept.deputy), (self.third, self.head))
        self.assertTrue(self.dept.logs.filter(action="HEAD_APPOINTED", user=self.third).exists())

    def test_head_locked_deputy_succeeds_and_admin_is_alerted(self):
        other_admin = User.objects.create_user("boss2", "boss2@test.local", role=User.Role.ADMIN)
        self.client.force_login(self.admin)
        self.client.post(reverse("accounts:admin_user_toggle", args=[self.head.pk]))
        self.dept.refresh_from_db()
        self.assertEqual(self.dept.manager, self.deputy)
        self.assertIsNone(self.dept.deputy)
        self.assertEqual(self.dept.leadership_gap, "deputy")
        self.assertTrue(self.dept.logs.filter(action="SUCCESSION").exists())
        self.assertTrue(other_admin.notifications.filter(type="DEPARTMENT_ROLE").exists())
        self.assertTrue(self.deputy.notifications.filter(type="DEPARTMENT_ROLE").exists())
        self.assertContains(self.client.get(reverse("accounts:department_detail", args=[self.dept.pk])), "Thiếu phó phòng")

    def test_head_without_deputy_leaves_department_vacant(self):
        self.dept.deputy = None
        self.dept.save()
        self.head.soft_delete()
        self.dept.refresh_from_db()
        self.assertEqual(self.dept.leadership_gap, "head")

    def test_head_moved_to_other_department_hands_over(self):
        self.client.force_login(self.admin)
        data = {"username": "head", "email": "head@test.local", "role": User.Role.PROJECT_MANAGER,
                "department": self.other.pk, "is_active": "on"}
        self.assertEqual(self.client.post(reverse("accounts:admin_user_edit", args=[self.head.pk]), data).status_code, 302)
        self.dept.refresh_from_db()
        self.assertEqual(self.dept.manager, self.deputy)
        self.assertTrue(self.dept.logs.filter(action="LEFT", user=self.head).exists())
        self.assertTrue(self.other.logs.filter(action="JOINED", user=self.head).exists())

    def test_deputy_losing_role_clears_deputy(self):
        self.client.force_login(self.admin)
        data = {"username": "deputy", "email": "deputy@test.local", "role": User.Role.MEMBER,
                "department": self.dept.pk, "is_active": "on"}
        self.client.post(reverse("accounts:admin_user_edit", args=[self.deputy.pk]), data)
        self.dept.refresh_from_db()
        self.assertIsNone(self.dept.deputy)
        self.assertEqual(self.dept.manager, self.head)

    def test_quick_role_change_swaps_head_and_deputy(self):
        self.client.force_login(self.admin)
        url = reverse("accounts:department_role", args=[self.dept.pk, self.deputy.pk])
        self.client.post(url, {"role": "head"})
        self.dept.refresh_from_db()
        self.assertEqual((self.dept.manager, self.dept.deputy), (self.deputy, self.head))
        self.client.post(reverse("accounts:department_role", args=[self.dept.pk, self.third.pk]), {"role": "deputy"})
        self.dept.refresh_from_db()
        self.assertEqual(self.dept.deputy, self.third)
        # thành viên thường không thể được bổ nhiệm
        self.client.post(reverse("accounts:department_role", args=[self.dept.pk, self.member.pk]), {"role": "head"})
        self.dept.refresh_from_db()
        self.assertEqual(self.dept.manager, self.deputy)

    def test_removing_head_from_department_triggers_succession(self):
        self.client.force_login(self.admin)
        self.client.post(reverse("accounts:department_member_remove", args=[self.dept.pk, self.head.pk]))
        self.dept.refresh_from_db()
        self.head.refresh_from_db()
        self.assertEqual(self.dept.manager, self.deputy)
        self.assertIsNone(self.head.department)
