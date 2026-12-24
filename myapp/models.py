from django.conf import settings
from django.db import models
from django.utils import timezone
from django.db.models.signals import post_save
from django.dispatch import receiver


class Tank(models.Model):
    name = models.CharField(max_length=50)
    sensor_uid = models.CharField(max_length=50, unique=True)
    capacity_litres = models.FloatField()
    diameter_mm = models.FloatField()
    length_mm = models.FloatField()
    volume_factor = models.FloatField(default=1.0)
    sensor_offset_mm = models.FloatField(default=50)
    report_interval_s = models.IntegerField(default=300)  # 60 test, 300 prod
    is_active = models.BooleanField(default=True)

    # Latest sensor telemetry / diagnostics
    sensor_error = models.CharField(max_length=50, blank=True, default="")
    last_seen_at = models.DateTimeField(null=True, blank=True)
    last_battery_pct = models.IntegerField(null=True, blank=True)
    last_battery_v = models.FloatField(null=True, blank=True)
    is_charging = models.BooleanField(default=False)
    last_solar_v = models.FloatField(null=True, blank=True)
    last_charge_a = models.FloatField(null=True, blank=True)
    last_signal_pct = models.IntegerField(null=True, blank=True)
    last_signal_csq = models.CharField(max_length=20, blank=True, default="")
    is_wet = models.BooleanField(default=False)

    def __str__(self):
        return self.name


class TankCalibration(models.Model):
    tank = models.ForeignKey(Tank, on_delete=models.CASCADE, related_name="calibrations")
    depth_m = models.FloatField()
    litres_actual = models.FloatField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["depth_m"]
        constraints = [
            models.UniqueConstraint(
                fields=["tank", "depth_m"], name="uniq_tank_cal_depth"
            )
        ]

    def __str__(self):
        return f"{self.tank.name}: {self.depth_m} m -> {self.litres_actual} L"


class Reading(models.Model):
    STATUS_CHOICES = [
        ("valid", "Valid"),
        ("pending", "Pending confirmation"),
        ("spike", "Spike ignored"),
        ("invalid", "Sensor error"),
    ]
    tank = models.ForeignKey(Tank, on_delete=models.CASCADE, related_name="readings")
    recorded_at = models.DateTimeField(default=timezone.now)
    fuel_height_mm = models.FloatField(null=True, blank=True)
    litres = models.FloatField(null=True, blank=True)
    status = models.CharField(
        max_length=12, choices=STATUS_CHOICES, default="valid", db_index=True
    )
    battery = models.CharField(max_length=20, blank=True)
    battery_v = models.FloatField(null=True, blank=True)
    is_charging = models.BooleanField(default=False)
    solar_v = models.FloatField(null=True, blank=True)
    charge_a = models.FloatField(null=True, blank=True)
    signal_pct = models.IntegerField(null=True, blank=True)
    signal_csq = models.CharField(max_length=20, blank=True, default="")
    radar_m = models.CharField(max_length=40, blank=True, default="")
    air_gap_m = models.FloatField(null=True, blank=True)
    report_reason = models.CharField(max_length=20, blank=True, default="")
    is_wet = models.BooleanField(default=False)
    raw = models.JSONField(default=dict)

    class Meta:
        ordering = ["-recorded_at"]
        indexes = [
            models.Index(fields=["tank", "-recorded_at"]),
            models.Index(fields=["tank", "status", "-recorded_at"]),
        ]


class RawRequest(models.Model):
    body = models.TextField()
    received_at = models.DateTimeField(auto_now_add=True)


class AlertEvent(models.Model):
    KINDS = [
        ("drop", "Sudden drop"),
        ("refill", "Refill"),
        ("offline", "Sensor offline"),
        ("online", "Back online"),
        ("tamper", "Cover opened"),
        ("battery", "Low battery"),
        ("solar", "Solar not charging"),
        ("signal", "Weak signal"),
        ("sensor_error", "Sensor error"),
    ]
    tank = models.ForeignKey(Tank, on_delete=models.CASCADE, related_name="alerts")
    kind = models.CharField(max_length=20, choices=KINDS)
    litres = models.FloatField(null=True, blank=True)
    level_litres = models.FloatField(null=True, blank=True)
    message = models.CharField(max_length=200)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-created_at"]


class FuelRequest(models.Model):
    STATUS = [("pending", "Pending"), ("approved", "Approved"), ("rejected", "Rejected")]
    tank = models.ForeignKey(Tank, on_delete=models.CASCADE)
    requested_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="fuel_requests"
    )
    litres = models.FloatField()
    reason = models.CharField(max_length=200)
    status = models.CharField(max_length=10, choices=STATUS, default="pending")
    decided_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="decisions",
    )
    decided_at = models.DateTimeField(null=True, blank=True)
    note = models.CharField(max_length=200, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]


class UserProfile(models.Model):
    class Role(models.TextChoices):
        OWNER = "owner", "Owner"
        ADMIN = "admin", "Admin"
        MANAGER = "manager", "Manager"
        VIEWER = "viewer", "Viewer"

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="profile",
    )
    phone = models.CharField(max_length=32, blank=True, default="")
    role = models.CharField(
        max_length=20,
        choices=Role.choices,
        default=Role.VIEWER,
    )
    token_version = models.PositiveIntegerField(default=1)
    must_change_password = models.BooleanField(default=False)

    blocked_reason = models.CharField(max_length=255, blank=True, default="")
    blocked_at = models.DateTimeField(null=True, blank=True)
    blocked_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="blocked_profiles",
    )

    deleted_at = models.DateTimeField(null=True, blank=True)
    deleted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="deleted_profiles",
    )

    def __str__(self):
        return f"{self.user} ({self.role})"


class AdminAuditLog(models.Model):
    class Action(models.TextChoices):
        CREATE = "CREATE", "Create User"
        UPDATE = "UPDATE", "Update User"
        ROLE_CHANGE = "ROLE_CHANGE", "Change Role"
        RESET_PASSWORD = "RESET_PASSWORD", "Reset Password"
        SELF_PASSWORD_CHANGE = "SELF_PASSWORD_CHANGE", "Self Password Change"
        BLOCK = "BLOCK", "Block User"
        UNBLOCK = "UNBLOCK", "Unblock User"
        DELETE = "DELETE", "Archive User"
        REVOKE_SESSIONS = "REVOKE_SESSIONS", "Revoke Sessions"

    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        on_delete=models.SET_NULL,
        related_name="audit_actions_made",
    )
    target_user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="audit_actions_received",
    )
    action = models.CharField(max_length=30, choices=Action.choices)
    reason = models.CharField(max_length=255, blank=True, default="")
    metadata = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.action} on {self.target_user} by {self.actor}"


def get_or_create_profile(user):
    default_role = UserProfile.Role.OWNER if user.is_superuser else UserProfile.Role.VIEWER
    profile, _ = UserProfile.objects.get_or_create(
        user=user,
        defaults={"role": default_role},
    )
    return profile


@receiver(post_save, sender=settings.AUTH_USER_MODEL)
def ensure_user_profile(sender, instance, created, **kwargs):
    if created:
        get_or_create_profile(instance)