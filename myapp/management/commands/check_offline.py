from datetime import timedelta
from django.core.management.base import BaseCommand
from django.utils import timezone
from myapp.models import AlertEvent, Tank


class Command(BaseCommand):
    help = "Raise an alert when a sensor has sent no data for too long."

    def handle(self, *args, **options):
        now = timezone.now()
        for t in Tank.objects.filter(is_active=True):
            last_reading = t.readings.first()
            seen = t.last_seen_at or (last_reading.recorded_at if last_reading else None)
            if not seen:
                continue
            limit = timedelta(seconds=t.report_interval_s) + timedelta(minutes=10)
            if now - seen < limit:
                continue
            state = t.alerts.filter(kind__in=["offline", "online"]).first()
            if state and state.kind == "offline":
                continue
            mins = int((now - seen).total_seconds() // 60)
            last_str = timezone.localtime(seen).strftime("%Y-%m-%d %H:%M")
            AlertEvent.objects.create(
                tank=t,
                kind="offline",
                message=f"No data for {mins} min (Last seen: {last_str})",
            )
            self.stdout.write(f"{t.name}: offline alert")