from django.conf import settings
from django.db import models
from django.utils import timezone

class Tank(models.Model):
    name = models.CharField(max_length=50)
    sensor_uid = models.CharField(max_length=50, unique=True)
    capacity_litres = models.FloatField()
    diameter_mm = models.FloatField()
    length_mm = models.FloatField()
    volume_factor = models.FloatField(default=1.0)
    sensor_offset_mm = models.FloatField(default=50)
    is_active = models.BooleanField(default=True)

    def __str__(self):
        return self.name

class Reading(models.Model):
    tank = models.ForeignKey(Tank, on_delete=models.CASCADE, related_name="readings")
    recorded_at = models.DateTimeField(default=timezone.now)
    fuel_height_mm = models.FloatField()
    litres = models.FloatField()
    battery = models.CharField(max_length=20, blank=True)
    raw = models.JSONField(default=dict)

    class Meta:
        ordering = ["-recorded_at"]
        indexes = [models.Index(fields=["tank", "-recorded_at"])]

class RawRequest(models.Model):
    body = models.TextField()
    received_at = models.DateTimeField(auto_now_add=True)

class AlertEvent(models.Model):
    KINDS = [("drop", "Sudden drop"), ("refill", "Refill"),
             ("offline", "Sensor offline"), ("online", "Back online")]
    tank = models.ForeignKey(Tank, on_delete=models.CASCADE, related_name="alerts")
    kind = models.CharField(max_length=10, choices=KINDS)
    litres = models.FloatField(null=True, blank=True)
    level_litres = models.FloatField(null=True, blank=True)
    message = models.CharField(max_length=200)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-created_at"]

class FuelRequest(models.Model):
    STATUS = [("pending", "Pending"), ("approved", "Approved"), ("rejected", "Rejected")]
    tank = models.ForeignKey(Tank, on_delete=models.CASCADE)
    requested_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="fuel_requests")
    litres = models.FloatField()
    reason = models.CharField(max_length=200)
    status = models.CharField(max_length=10, choices=STATUS, default="pending")
    decided_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="decisions")
    decided_at = models.DateTimeField(null=True, blank=True)
    note = models.CharField(max_length=200, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]