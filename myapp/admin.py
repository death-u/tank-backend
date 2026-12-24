from django.contrib import admin
from .models import (
    AdminAuditLog,
    AlertEvent,
    FuelRequest,
    RawRequest,
    Reading,
    Tank,
    TankCalibration,
    UserProfile,
)


@admin.register(Tank)
class TankAdmin(admin.ModelAdmin):
    list_display = (
        "name",
        "sensor_uid",
        "report_interval_s",
        "last_battery_pct",
        "last_battery_v",
        "last_signal_pct",
        "sensor_error",
        "last_seen_at",
    )


@admin.register(Reading)
class ReadingAdmin(admin.ModelAdmin):
    list_display = (
        "tank",
        "recorded_at",
        "status",
        "fuel_height_mm",
        "litres",
        "radar_m",
        "battery",
        "battery_v",
        "signal_pct",
        "report_reason",
    )
    list_filter = ("tank", "status", "report_reason")


@admin.register(AlertEvent)
class AlertEventAdmin(admin.ModelAdmin):
    list_display = ("tank", "kind", "litres", "message", "created_at")
    list_filter = ("tank", "kind")


@admin.register(TankCalibration)
class TankCalibrationAdmin(admin.ModelAdmin):
    list_display = ("tank", "depth_m", "litres_actual", "created_at")
    list_filter = ("tank",)


@admin.register(UserProfile)
class UserProfileAdmin(admin.ModelAdmin):
    list_display = ("user", "role", "phone", "token_version", "must_change_password", "deleted_at")
    list_filter = ("role", "must_change_password")


@admin.register(AdminAuditLog)
class AdminAuditLogAdmin(admin.ModelAdmin):
    list_display = ("created_at", "action", "actor", "target_user", "reason")
    list_filter = ("action",)
    readonly_fields = ("actor", "target_user", "action", "reason", "metadata", "created_at")


admin.site.register(RawRequest)
admin.site.register(FuelRequest)