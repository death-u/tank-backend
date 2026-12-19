import hmac, json
from datetime import timedelta
from django.conf import settings
from django.db.models import Max
from django.http import JsonResponse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST
from .models import Tank, Reading, RawRequest, AlertEvent
from .utils import litres

DROP_L = 200      # alert if level falls this many litres within the window
REFILL_L = 1000   # log a refill if level rises this much
WINDOW = timedelta(minutes=30)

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

    now = timezone.now()
    cur = litres(h, tank.diameter_mm, tank.length_mm, tank.volume_factor)
    prev = tank.readings.first()
    peak = tank.readings.filter(recorded_at__gte=now - WINDOW).aggregate(m=Max("litres"))["m"]

    Reading.objects.create(tank=tank, fuel_height_mm=h, litres=cur,
                           battery=str(data.get("battery", "")), raw=data)

    if peak is not None and peak - cur >= DROP_L:
        if not tank.alerts.filter(kind="drop", created_at__gte=now - WINDOW).exists():
            AlertEvent.objects.create(tank=tank, kind="drop", litres=round(peak - cur),
                                      message=f"Sudden drop: {round(peak - cur)} L within 30 min")
    if prev and cur - prev.litres >= REFILL_L:
        AlertEvent.objects.create(tank=tank, kind="refill", litres=round(cur - prev.litres),
                                  message=f"Refill: +{round(cur - prev.litres)} L")
    return JsonResponse({"ok": True, "litres": round(cur)})