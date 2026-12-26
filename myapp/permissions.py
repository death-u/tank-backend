from rest_framework.permissions import BasePermission

from .models import UserProfile, get_or_create_profile
from rest_framework.permissions import BasePermission

from .models import UserProfile, get_or_create_profile


class IsOwnerOrAdmin(BasePermission):
    message = "Only owners or admins can perform this action."

    def has_permission(self, request, view):
        user = request.user
        if not user or not user.is_authenticated or not user.is_active:
            return False

        profile = get_or_create_profile(user)
        if profile.deleted_at is not None:
            return False

        return profile.role in (UserProfile.Role.OWNER, UserProfile.Role.ADMIN)


def user_role(user):
    if not user or not user.is_authenticated or not user.is_active:
        return None

    profile = get_or_create_profile(user)
    if profile.deleted_at is not None:
        return None

    return profile.role


def has_role(user, *allowed_roles):
    return user_role(user) in allowed_roles


class IsOwnerOrAdmin(BasePermission):
    message = "Only owners or admins can perform this action."

    def has_permission(self, request, view):
        return has_role(
            request.user,
            UserProfile.Role.OWNER,
            UserProfile.Role.ADMIN,
        )