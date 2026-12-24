from django.contrib.auth import get_user_model
from django.contrib.auth.password_validation import validate_password
from rest_framework import serializers

from .models import AdminAuditLog, UserProfile, get_or_create_profile

User = get_user_model()


def split_full_name(full_name: str):
    parts = (full_name or "").strip().split(None, 1)
    first_name = parts[0] if parts else ""
    last_name = parts[1] if len(parts) > 1 else ""
    return first_name, last_name


def serialize_user(user):
    profile = get_or_create_profile(user)
    full_name = user.get_full_name().strip() or user.username
    return {
        "id": user.pk,
        "username": user.username,
        "name": full_name,
        "email": user.email or "",
        "phone": profile.phone,
        "role": profile.role,
        "is_active": user.is_active,
        "must_change_password": profile.must_change_password,
        "blocked_reason": profile.blocked_reason,
        "blocked_at": profile.blocked_at.isoformat() if profile.blocked_at else None,
        "deleted_at": profile.deleted_at.isoformat() if profile.deleted_at else None,
        "last_login": user.last_login.isoformat() if user.last_login else None,
        "date_joined": user.date_joined.isoformat() if user.date_joined else None,
    }


class CreateAdminUserSerializer(serializers.Serializer):
    name = serializers.CharField(max_length=150, required=False, allow_blank=True)
    username = serializers.CharField(max_length=150, required=False, allow_blank=True)
    email = serializers.EmailField(required=False, allow_blank=True)
    phone = serializers.CharField(max_length=32, required=False, allow_blank=True, default="")
    role = serializers.ChoiceField(choices=UserProfile.Role.choices, default=UserProfile.Role.VIEWER)
    temporary_password = serializers.CharField(write_only=True, min_length=8)

    def validate(self, attrs):
        username = (attrs.get("username") or "").strip()
        email = (attrs.get("email") or "").strip().lower()

        if not username and not email:
            raise serializers.ValidationError("Provide at least an email or username.")

        if not username:
            username = email

        if User.objects.filter(username__iexact=username).exists():
            raise serializers.ValidationError({"username": "A user with this username already exists."})

        if email and User.objects.filter(email__iexact=email).exists():
            raise serializers.ValidationError({"email": "A user with this email already exists."})

        validate_password(attrs["temporary_password"])

        attrs["username"] = username
        attrs["email"] = email
        return attrs


class UpdateAdminUserSerializer(serializers.Serializer):
    name = serializers.CharField(max_length=150, required=False, allow_blank=True)
    username = serializers.CharField(max_length=150, required=False)
    email = serializers.EmailField(required=False, allow_blank=True)
    phone = serializers.CharField(max_length=32, required=False, allow_blank=True)
    role = serializers.ChoiceField(choices=UserProfile.Role.choices, required=False)

    def validate_username(self, value):
        value = value.strip()
        target = self.context["target_user"]
        if not value:
            raise serializers.ValidationError("Username cannot be blank.")
        if User.objects.filter(username__iexact=value).exclude(pk=target.pk).exists():
            raise serializers.ValidationError("A user with this username already exists.")
        return value

    def validate_email(self, value):
        value = (value or "").strip().lower()
        target = self.context["target_user"]
        if value and User.objects.filter(email__iexact=value).exclude(pk=target.pk).exists():
            raise serializers.ValidationError("A user with this email already exists.")
        return value


class SetPasswordSerializer(serializers.Serializer):
    new_password = serializers.CharField(write_only=True, min_length=8)

    def validate_new_password(self, value):
        target = self.context.get("target_user")
        validate_password(value, user=target)
        return value


class ChangeOwnPasswordSerializer(serializers.Serializer):
    current_password = serializers.CharField(write_only=True)
    new_password = serializers.CharField(write_only=True, min_length=8)

    def validate(self, attrs):
        user = self.context["request"].user
        if not user.check_password(attrs["current_password"]):
            raise serializers.ValidationError({"current_password": "Current password is incorrect."})
        if attrs["current_password"] == attrs["new_password"]:
            raise serializers.ValidationError({"new_password": "New password must be different from your current password."})
        validate_password(attrs["new_password"], user=user)
        return attrs


class BlockUserSerializer(serializers.Serializer):
    reason = serializers.CharField(max_length=255, required=False, allow_blank=True, default="")


class AdminAuditLogSerializer(serializers.ModelSerializer):
    actor_name = serializers.SerializerMethodField()
    timestamp = serializers.DateTimeField(source="created_at", read_only=True)

    class Meta:
        model = AdminAuditLog
        fields = ["id", "action", "actor_name", "reason", "metadata", "timestamp"]

    def get_actor_name(self, obj):
        if not obj.actor:
            return "System"
        return obj.actor.get_full_name().strip() or obj.actor.username