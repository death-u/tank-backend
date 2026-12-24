from django.apps import apps
from django.contrib.auth import get_user_model
from rest_framework.exceptions import AuthenticationFailed
from rest_framework_simplejwt.authentication import JWTAuthentication
from rest_framework_simplejwt.settings import api_settings
from rest_framework_simplejwt.tokens import RefreshToken

from .models import get_or_create_profile

User = get_user_model()


def _check_user_access_allowed(user, token_tv):
    profile = get_or_create_profile(user)

    if profile.deleted_at is not None:
        raise AuthenticationFailed(
            "Your account has been archived.",
            code="account_deleted",
        )

    if not user.is_active:
        msg = "Your account has been blocked."
        if profile.blocked_reason:
            msg = f"{msg} Reason: {profile.blocked_reason}"
        raise AuthenticationFailed(msg, code="account_blocked")

    try:
        tv = int(token_tv) if token_tv is not None else None
    except (TypeError, ValueError):
        tv = None

    if tv is None or tv != profile.token_version:
        raise AuthenticationFailed(
            "Session expired or revoked. Please sign in again.",
            code="token_revoked",
        )

    return profile


def issue_tokens_for_user(user):
    profile = get_or_create_profile(user)
    refresh = RefreshToken.for_user(user)
    refresh["tv"] = profile.token_version
    refresh["role"] = profile.role

    access = refresh.access_token
    access["tv"] = profile.token_version
    access["role"] = profile.role

    return {
        "refresh": str(refresh),
        "access": str(access),
    }


def blacklist_all_user_tokens(user):
    if not apps.is_installed("rest_framework_simplejwt.token_blacklist"):
        return

    from rest_framework_simplejwt.token_blacklist.models import (
        BlacklistedToken,
        OutstandingToken,
    )

    for token in OutstandingToken.objects.filter(user=user):
        BlacklistedToken.objects.get_or_create(token=token)


class VersionedJWTAuthentication(JWTAuthentication):
    def get_user(self, validated_token):
        try:
            user_id = validated_token[api_settings.USER_ID_CLAIM]
        except KeyError:
            raise AuthenticationFailed(
                "Token contained no recognizable user identification.",
                code="invalid_token",
            )

        try:
            user = self.user_model.objects.get(**{api_settings.USER_ID_FIELD: user_id})
        except self.user_model.DoesNotExist:
            raise AuthenticationFailed("User not found.", code="user_not_found")

        _check_user_access_allowed(user, validated_token.get("tv"))
        return user