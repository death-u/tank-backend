from django.apps import apps
from django.contrib.auth import get_user_model
from django.db import transaction
from django.db.models import Q
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import status
from rest_framework.decorators import (
    api_view,
    authentication_classes,
    permission_classes,
)
from rest_framework.exceptions import AuthenticationFailed
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework_simplejwt.exceptions import TokenError
from rest_framework_simplejwt.settings import api_settings
from rest_framework_simplejwt.tokens import RefreshToken

from .auth import (
    _check_user_access_allowed,
    blacklist_all_user_tokens,
    issue_tokens_for_user,
)
from .models import AdminAuditLog, UserProfile, get_or_create_profile
from .permissions import IsOwnerOrAdmin
from .serializers_auth_admin import (
    AdminAuditLogSerializer,
    BlockUserSerializer,
    ChangeOwnPasswordSerializer,
    CreateAdminUserSerializer,
    SetPasswordSerializer,
    UpdateAdminUserSerializer,
    serialize_user,
    split_full_name,
)

User = get_user_model()


def _is_owner(user):
    return get_or_create_profile(user).role == UserProfile.Role.OWNER


def _active_owner_ids_locked():
    return list(
        User.objects.select_for_update()
        .filter(
            is_active=True,
            profile__role=UserProfile.Role.OWNER,
            profile__deleted_at__isnull=True,
        )
        .values_list("pk", flat=True)
    )


def _guard_can_manage_target(actor, target, target_profile):
    if target_profile.role == UserProfile.Role.OWNER and not _is_owner(actor):
        return Response(
            {"detail": "Only an owner can modify an owner account."},
            status=status.HTTP_403_FORBIDDEN,
        )
    return None


def _guard_not_last_active_owner(target, target_profile):
    if (
        target_profile.role == UserProfile.Role.OWNER
        and target.is_active
        and target_profile.deleted_at is None
    ):
        if len(_active_owner_ids_locked()) <= 1:
            return Response(
                {"detail": "Cannot block, archive, or demote the last active owner."},
                status=status.HTTP_400_BAD_REQUEST,
            )
    return None


# ── Auth & Self-Service ──────────────────────────────────────────────────────

@api_view(["POST"])
@authentication_classes([])
@permission_classes([AllowAny])
def login_view(request):
    identifier = (
        request.data.get("identifier")
        or request.data.get("email")
        or request.data.get("username")
        or ""
    ).strip()
    password = request.data.get("password") or ""

    if not identifier or not password:
        return Response(
            {"detail": "Email/username and password are required."},
            status=status.HTTP_400_BAD_REQUEST,
        )

    user = (
        User.objects.filter(Q(username__iexact=identifier) | Q(email__iexact=identifier))
        .order_by("id")
        .first()
    )

    if not user or not user.check_password(password):
        return Response(
            {"detail": "Invalid email/username or password."},
            status=status.HTTP_401_UNAUTHORIZED,
        )

    profile = get_or_create_profile(user)
    if profile.deleted_at is not None:
        return Response(
            {"detail": "Your account has been archived."},
            status=status.HTTP_403_FORBIDDEN,
        )
    if not user.is_active:
        msg = "Your account has been blocked."
        if profile.blocked_reason:
            msg = f"{msg} Reason: {profile.blocked_reason}"
        return Response({"detail": msg}, status=status.HTTP_403_FORBIDDEN)

    user.last_login = timezone.now()
    user.save(update_fields=["last_login"])

    tokens = issue_tokens_for_user(user)
    return Response({**tokens, "user": serialize_user(user)}, status=status.HTTP_200_OK)


@api_view(["POST"])
@authentication_classes([])
@permission_classes([AllowAny])
def refresh_view(request):
    raw_refresh = (request.data.get("refresh") or "").strip()
    if not raw_refresh:
        return Response(
            {"detail": "Refresh token is required."},
            status=status.HTTP_400_BAD_REQUEST,
        )

    try:
        token = RefreshToken(raw_refresh)
        user_id = token[api_settings.USER_ID_CLAIM]
        user = User.objects.get(**{api_settings.USER_ID_FIELD: user_id})
    except (TokenError, KeyError, User.DoesNotExist):
        return Response(
            {"detail": "Session expired. Please sign in again."},
            status=status.HTTP_401_UNAUTHORIZED,
        )

    try:
        _check_user_access_allowed(user, token.get("tv"))
    except AuthenticationFailed as exc:
        return Response({"detail": str(exc.detail)}, status=status.HTTP_401_UNAUTHORIZED)

    if apps.is_installed("rest_framework_simplejwt.token_blacklist"):
        try:
            token.blacklist()
        except AttributeError:
            pass

    tokens = issue_tokens_for_user(user)
    return Response(tokens, status=status.HTTP_200_OK)


@api_view(["POST"])
@authentication_classes([])
@permission_classes([AllowAny])
def logout_view(request):
    raw_refresh = (request.data.get("refresh") or "").strip()
    if raw_refresh and apps.is_installed("rest_framework_simplejwt.token_blacklist"):
        try:
            token = RefreshToken(raw_refresh)
            token.blacklist()
        except (TokenError, AttributeError):
            pass
    return Response({"ok": True}, status=status.HTTP_200_OK)


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def me_view(request):
    return Response(serialize_user(request.user), status=status.HTTP_200_OK)


@api_view(["POST"])
@permission_classes([IsAuthenticated])
def change_own_password(request):
    serializer = ChangeOwnPasswordSerializer(data=request.data, context={"request": request})
    serializer.is_valid(raise_exception=True)

    with transaction.atomic():
        user = User.objects.select_for_update().get(pk=request.user.pk)
        profile = UserProfile.objects.select_for_update().get(pk=get_or_create_profile(user).pk)

        user.set_password(serializer.validated_data["new_password"])
        user.save(update_fields=["password"])

        profile.must_change_password = False
        profile.token_version += 1
        profile.save(update_fields=["must_change_password", "token_version"])

        blacklist_all_user_tokens(user)
        AdminAuditLog.objects.create(
            actor=user,
            target_user=user,
            action=AdminAuditLog.Action.SELF_PASSWORD_CHANGE,
        )
        tokens = issue_tokens_for_user(user)

    return Response(
        {"ok": True, **tokens, "user": serialize_user(user)},
        status=status.HTTP_200_OK,
    )


# ── Admin User Management ────────────────────────────────────────────────────

@api_view(["GET", "POST"])
@permission_classes([IsOwnerOrAdmin])
def admin_users_collection(request):
    if request.method == "GET":
        qs = User.objects.select_related("profile").order_by("username")
        status_filter = (request.query_params.get("status") or "all").strip().lower()
        q = (request.query_params.get("q") or "").strip()

        if status_filter == "active":
            qs = qs.filter(is_active=True, profile__deleted_at__isnull=True)
        elif status_filter == "blocked":
            qs = qs.filter(is_active=False, profile__deleted_at__isnull=True)
        elif status_filter == "archived":
            qs = qs.filter(profile__deleted_at__isnull=False)

        if q:
            qs = qs.filter(
                Q(username__icontains=q)
                | Q(email__icontains=q)
                | Q(first_name__icontains=q)
                | Q(last_name__icontains=q)
                | Q(profile__phone__icontains=q)
            )

        return Response([serialize_user(u) for u in qs], status=status.HTTP_200_OK)

    serializer = CreateAdminUserSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    data = serializer.validated_data

    if data["role"] == UserProfile.Role.OWNER and not _is_owner(request.user):
        return Response(
            {"detail": "Only an owner can create another owner account."},
            status=status.HTTP_403_FORBIDDEN,
        )

    first_name, last_name = split_full_name(data.get("name", ""))

    with transaction.atomic():
        user = User.objects.create_user(
            username=data["username"],
            email=data.get("email", ""),
            password=data["temporary_password"],
            first_name=first_name,
            last_name=last_name,
            is_active=True,
        )
        profile = get_or_create_profile(user)
        profile.phone = (data.get("phone") or "").strip()
        profile.role = data["role"]
        profile.must_change_password = True
        profile.save(update_fields=["phone", "role", "must_change_password"])

        AdminAuditLog.objects.create(
            actor=request.user,
            target_user=user,
            action=AdminAuditLog.Action.CREATE,
            metadata={"role": profile.role},
        )

    return Response(serialize_user(user), status=status.HTTP_201_CREATED)


@api_view(["PATCH", "DELETE"])
@permission_classes([IsOwnerOrAdmin])
def admin_user_detail(request, user_id):
    if request.method == "PATCH":
        with transaction.atomic():
            target = get_object_or_404(User.objects.select_for_update(), pk=user_id)
            profile = UserProfile.objects.select_for_update().get(
                pk=get_or_create_profile(target).pk
            )

            err = _guard_can_manage_target(request.user, target, profile)
            if err:
                return err

            if profile.deleted_at is not None:
                return Response(
                    {"detail": "Archived users cannot be edited."},
                    status=status.HTTP_400_BAD_REQUEST,
                )

            serializer = UpdateAdminUserSerializer(
                data=request.data,
                partial=True,
                context={"target_user": target},
            )
            serializer.is_valid(raise_exception=True)
            data = serializer.validated_data

            user_updates = []
            profile_updates = []
            changes = {}
            old_role = profile.role

            if "name" in data:
                first_name, last_name = split_full_name(data["name"])
                target.first_name = first_name
                target.last_name = last_name
                user_updates.extend(["first_name", "last_name"])
                changes["name"] = data["name"]

            if "username" in data:
                target.username = data["username"]
                user_updates.append("username")
                changes["username"] = data["username"]

            if "email" in data:
                target.email = data["email"]
                user_updates.append("email")
                changes["email"] = data["email"]

            if "phone" in data:
                profile.phone = data["phone"].strip()
                profile_updates.append("phone")
                changes["phone"] = profile.phone

            if "role" in data and data["role"] != old_role:
                new_role = data["role"]
                if new_role == UserProfile.Role.OWNER and not _is_owner(request.user):
                    return Response(
                        {"detail": "Only an owner can assign the owner role."},
                        status=status.HTTP_403_FORBIDDEN,
                    )
                if target.pk == request.user.pk:
                    return Response(
                        {"detail": "You cannot change your own role."},
                        status=status.HTTP_400_BAD_REQUEST,
                    )
                last_err = _guard_not_last_active_owner(target, profile)
                if last_err:
                    return last_err

                profile.role = new_role
                profile_updates.append("role")

            if user_updates:
                target.save(update_fields=user_updates)
            if profile_updates:
                profile.save(update_fields=profile_updates)

            if "role" in data and data["role"] != old_role:
                AdminAuditLog.objects.create(
                    actor=request.user,
                    target_user=target,
                    action=AdminAuditLog.Action.ROLE_CHANGE,
                    metadata={"from": old_role, "to": data["role"]},
                )
            if changes:
                AdminAuditLog.objects.create(
                    actor=request.user,
                    target_user=target,
                    action=AdminAuditLog.Action.UPDATE,
                    metadata=changes,
                )

        return Response(serialize_user(target), status=status.HTTP_200_OK)

    # DELETE -> Soft delete (archive), preserving historical approvals & audit trails
    reason = (request.data.get("reason") or request.query_params.get("reason") or "").strip()[:255]
    with transaction.atomic():
        target = get_object_or_404(User.objects.select_for_update(), pk=user_id)
        profile = UserProfile.objects.select_for_update().get(
            pk=get_or_create_profile(target).pk
        )

        if target.pk == request.user.pk:
            return Response(
                {"detail": "You cannot archive your own account."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        err = _guard_can_manage_target(request.user, target, profile)
        if err:
            return err

        last_err = _guard_not_last_active_owner(target, profile)
        if last_err:
            return last_err

        target.is_active = False
        target.save(update_fields=["is_active"])

        profile.deleted_at = timezone.now()
        profile.deleted_by = request.user
        profile.token_version += 1
        profile.save(update_fields=["deleted_at", "deleted_by", "token_version"])

        blacklist_all_user_tokens(target)
        AdminAuditLog.objects.create(
            actor=request.user,
            target_user=target,
            action=AdminAuditLog.Action.DELETE,
            reason=reason,
        )

    return Response({"ok": True, "status": "archived"}, status=status.HTTP_200_OK)


@api_view(["POST"])
@permission_classes([IsOwnerOrAdmin])
def set_user_password(request, user_id):
    with transaction.atomic():
        target = get_object_or_404(User.objects.select_for_update(), pk=user_id)
        profile = UserProfile.objects.select_for_update().get(
            pk=get_or_create_profile(target).pk
        )

        if profile.deleted_at is not None:
            return Response(
                {"detail": "Cannot reset password for an archived user."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        err = _guard_can_manage_target(request.user, target, profile)
        if err:
            return err

        serializer = SetPasswordSerializer(data=request.data, context={"target_user": target})
        serializer.is_valid(raise_exception=True)

        target.set_password(serializer.validated_data["new_password"])
        target.save(update_fields=["password"])

        profile.must_change_password = True
        profile.token_version += 1
        profile.save(update_fields=["must_change_password", "token_version"])

        blacklist_all_user_tokens(target)
        AdminAuditLog.objects.create(
            actor=request.user,
            target_user=target,
            action=AdminAuditLog.Action.RESET_PASSWORD,
        )

    return Response({"ok": True}, status=status.HTTP_200_OK)


@api_view(["POST"])
@permission_classes([IsOwnerOrAdmin])
def block_user(request, user_id):
    serializer = BlockUserSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    reason = serializer.validated_data.get("reason", "").strip()

    with transaction.atomic():
        target = get_object_or_404(User.objects.select_for_update(), pk=user_id)
        profile = UserProfile.objects.select_for_update().get(
            pk=get_or_create_profile(target).pk
        )

        if profile.deleted_at is not None:
            return Response(
                {"detail": "Cannot block an archived user."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if target.pk == request.user.pk:
            return Response(
                {"detail": "You cannot block your own account."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        err = _guard_can_manage_target(request.user, target, profile)
        if err:
            return err

        last_err = _guard_not_last_active_owner(target, profile)
        if last_err:
            return last_err

        target.is_active = False
        target.save(update_fields=["is_active"])

        profile.blocked_reason = reason
        profile.blocked_at = timezone.now()
        profile.blocked_by = request.user
        profile.token_version += 1
        profile.save(
            update_fields=["blocked_reason", "blocked_at", "blocked_by", "token_version"]
        )

        blacklist_all_user_tokens(target)
        AdminAuditLog.objects.create(
            actor=request.user,
            target_user=target,
            action=AdminAuditLog.Action.BLOCK,
            reason=reason,
        )

    return Response({"ok": True, "status": "blocked"}, status=status.HTTP_200_OK)


@api_view(["POST"])
@permission_classes([IsOwnerOrAdmin])
def unblock_user(request, user_id):
    with transaction.atomic():
        target = get_object_or_404(User.objects.select_for_update(), pk=user_id)
        profile = UserProfile.objects.select_for_update().get(
            pk=get_or_create_profile(target).pk
        )

        if profile.deleted_at is not None:
            return Response(
                {"detail": "Cannot unblock an archived user."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        err = _guard_can_manage_target(request.user, target, profile)
        if err:
            return err

        target.is_active = True
        target.save(update_fields=["is_active"])

        profile.blocked_reason = ""
        profile.blocked_at = None
        profile.blocked_by = None
        profile.save(update_fields=["blocked_reason", "blocked_at", "blocked_by"])

        AdminAuditLog.objects.create(
            actor=request.user,
            target_user=target,
            action=AdminAuditLog.Action.UNBLOCK,
        )

    return Response({"ok": True, "status": "active"}, status=status.HTTP_200_OK)


@api_view(["POST"])
@permission_classes([IsOwnerOrAdmin])
def revoke_user_sessions(request, user_id):
    with transaction.atomic():
        target = get_object_or_404(User.objects.select_for_update(), pk=user_id)
        profile = UserProfile.objects.select_for_update().get(
            pk=get_or_create_profile(target).pk
        )

        err = _guard_can_manage_target(request.user, target, profile)
        if err:
            return err

        profile.token_version += 1
        profile.save(update_fields=["token_version"])

        blacklist_all_user_tokens(target)
        AdminAuditLog.objects.create(
            actor=request.user,
            target_user=target,
            action=AdminAuditLog.Action.REVOKE_SESSIONS,
        )

    return Response({"ok": True}, status=status.HTTP_200_OK)


@api_view(["GET"])
@permission_classes([IsOwnerOrAdmin])
def user_audit_log(request, user_id):
    get_object_or_404(User, pk=user_id)
    logs = (
        AdminAuditLog.objects.filter(target_user_id=user_id)
        .select_related("actor")[:100]
    )
    return Response(AdminAuditLogSerializer(logs, many=True).data, status=status.HTTP_200_OK)