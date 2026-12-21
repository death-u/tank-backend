from datetime import timedelta
from django.conf import settings
from django.core.management.base import BaseCommand
from django.utils import timezone
from myapp.models import Tank, AlertEvent

class Command(BaseCommand):
    help = "Raise an alert when a sensor has sent no data for too long."

    def handle(self, *args, **options):
        limit = timedelta(minutes=settings.OFFLINE_MINUTES)
        now = timezone.now()
        for t in Tank.objects.filter(is_active=True):
            last = t.readings.first()
            if not last or now - last.recorded_at < limit:
                continue
            state = t.alerts.filter(kind__in=["offline", "online"]).first()
            if state and state.kind == "offline":
                continue  # already alerted, don't repeat
            mins = int((now - last.recorded_at).total_seconds() // 60)
            AlertEvent.objects.create(tank=t, kind="offline", message=f"No data for {mins} min")
            self.stdout.write(f"{t.name}: offline alert")