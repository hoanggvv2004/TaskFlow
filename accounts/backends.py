from django.contrib.auth import get_user_model
from django.contrib.auth.backends import ModelBackend
from django.contrib.auth.hashers import check_password, make_password
from django.db.models import Q

User = get_user_model()
_DUMMY_HASH = make_password("taskflow-dummy-password")


class UsernameOrEmailBackend(ModelBackend):
    def authenticate(self, request, username=None, password=None, **kwargs):
        login_value = username or kwargs.get("email")
        if not login_value or not password:
            return None
        try:
            user = User.all_objects.get(Q(username__iexact=login_value) | Q(email__iexact=login_value))
        except User.DoesNotExist:
            check_password(password, _DUMMY_HASH)
            return None
        except User.MultipleObjectsReturned:
            user = User.all_objects.filter(
                Q(username__iexact=login_value) | Q(email__iexact=login_value)
            ).first()
        if user and user.check_password(password) and self.user_can_authenticate(user):
            return user
        return None

    def user_can_authenticate(self, user):
        return super().user_can_authenticate(user) and not getattr(user, "is_deleted", False)
