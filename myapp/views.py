import hmac
import json
from datetime import timedelta
from math import isfinite

from django.conf import settings
from django.db.models import Max
from django.http import JsonResponse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from .models import AlertEvent, RawRequest, Reading, Tank
from .utils import litres

DROP_L = 200           # litres lost that raise a theft alert
REFILL_L = 1000        # litres gained that count as a refill
WINDOW = timedelta(minutes=30)
SPIKE_BACK_L = 150     # back near the old level = sensor glitch


@csrf_exempt
@require_POST
def ingest(request):
    RawRequest.objects.create(body=request.body.decode(errors="replace"))
    token = request.GET.get("token", "")
    if not hmac.compare_digest(token.encode(), settings.SENSOR_TOKEN.encode()):
        return JsonResponse({"error": "unauthorized"}, status=401)
    try:
        data = json.loads(request.body)
        tank = Tank.objects.get(sensor_uid=data["uid"])
        h = float(data["water"]) * 1000   # metres to mm
    except Exception as e:
        return JsonResponse({"error": str(e)}, status=400)

    # Reject impossible depths (a real glitch, not fuel).
    if not isfinite(h) or h < -20 or h > tank.diameter_mm + 100:
        return JsonResponse({"error": "depth out of range"}, status=400)
    h = max(0.0, min(h, tank.diameter_mm))

    now = timezone.now()
    cur = litres(h, tank.diameter_mm, tank.length_mm, tank.volume_factor)
    prev = tank.readings.first()
    Reading.objects.create(
        tank=tank,
        recorded_at=now,
        fuel_height_mm=h,
        litres=cur,
        battery=str(data.get("battery", "")),
        raw=data,
    )

    # If this tank was marked offline, announce that it is back.
    state = tank.alerts.filter(kind__in=["offline", "online"]).first()
    if state and state.kind == "offline":
        AlertEvent.objects.create(
            tank=tank, kind="online", message="Sensor back online"
        )
    last_drop = tank.alerts.filter(kind="drop", created_at__gte=now - WINDOW).first()

    # Spike filter: level snapped back near the old level (not a large refill).
    if last_drop and last_drop.level_litres is not None:
        before = last_drop.level_litres + (last_drop.litres or 0)
        if before - SPIKE_BACK_L <= cur <= before + SPIKE_BACK_L * 2:
            last_drop.delete()
            return JsonResponse(
                {"ok": True, "litres": round(cur), "note": "glitch cancelled"}
            )

    # Theft: compare with the level at the last alert, or the 30-minute peak.
    if last_drop and last_drop.level_litres is not None:
        peak_after = (
            tank.readings.filter(recorded_at__gt=last_drop.created_at).aggregate(
                m=Max("litres")
            )["m"]
        )
        baseline = max(last_drop.level_litres, peak_after or 0)
    else:
        baseline = tank.readings.filter(recorded_at__gte=now - WINDOW).aggregate(
            m=Max("litres")
        )["m"]
    if baseline is not None and baseline - cur >= DROP_L:
        lost = round(baseline - cur)
        AlertEvent.objects.create(
            tank=tank,
            kind="drop",
            litres=lost,
            level_litres=cur,
            message=f"Sudden drop: {lost} L",
        )

    if prev and cur - prev.litres >= REFILL_L:
        gained = round(cur - prev.litres)
        AlertEvent.objects.create(
            tank=tank,
            kind="refill",
            litres=gained,
            message=f"Refill: +{gained} L",
        )
    return JsonResponse({"ok": True, "litres": round(cur)})