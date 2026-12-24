import hmac
import json
import os
import re
from datetime import datetime, timedelta
from math import isfinite
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from django.conf import settings
from django.db.models import Sum
from django.http import JsonResponse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from .models import AlertEvent, FuelRequest, RawRequest, Reading, Tank
from .utils import calibrated_litres

DROP_L = 100.0
REFILL_L = 50.0
EVENT_WINDOW = timedelta(minutes=10)
CONFIRM_SLACK = timedelta(minutes=12)  # tolerance for 5-min packet jitter
ALERT_COOLDOWN = timedelta(hours=6)
FUTURE_CLOCK_SLACK = timedelta(minutes=30)
MAX_RAW_BODY = 4096
DISPENSE_WINDOW = timedelta(hours=int(os.environ.get("DISPENSE_WINDOW_HOURS", "12")))
RADAR_ERRORS = {"nosetupheight", "outrange", "inblindzone", "lackenergy"}
LAGOS = ZoneInfo("Africa/Lagos")


def _load_tz(name, fallback=LAGOS):
    cleaned = (name or "").strip()
    if not cleaned:
        return fallback
    try:
        return ZoneInfo(cleaned)
    except ZoneInfoNotFoundError:
        return fallback


SENSOR_TZ = _load_tz(os.environ.get("SENSOR_TZ", "Africa/Lagos"), fallback=LAGOS)

TANK_TELEMETRY_FIELDS = [
    "last_seen_at",
    "last_battery_pct",
    "last_battery_v",
    "is_charging",
    "last_solar_v",
    "last_charge_a",
    "last_signal_pct",
    "last_signal_csq",
    "is_wet",
    "sensor_error",
]


def parse_float(val, default=None):
    if val is None or isinstance(val, bool) or str(val).strip() == "":
        return default
    try:
        n = float(val)
        return n if isfinite(n) else default
    except (TypeError, ValueError):
        return default


def parse_int(val, default=None):
    n = parse_float(val)
    return int(round(n)) if n is not None else default


def parse_sensor_time(val, fallback=None):
    now = fallback or timezone.now()
    if not val:
        return now
    s = str(val).strip()
    # Normalize dotted dates (YYYY.MM.DD) without touching fractional seconds
    s = re.sub(r"^(\d{4})\.(\d{2})\.(\d{2})", r"\1-\2-\3", s)
    if s.endswith("Z"):
        s = f"{s[:-1]}+00:00"
    try:
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=SENSOR_TZ)
        return dt
    except ValueError:
        return now


def ok_resp(**extra):
    return JsonResponse({"ok": True, **extra}, status=200)


def alert_once(tank, kind, message, when, cooldown=ALERT_COOLDOWN, match_prefix=None):
    prefix = match_prefix if match_prefix is not None else message.split(":")[0]
    recent = tank.alerts.filter(
        kind=kind,
        message__startswith=prefix,
        created_at__gte=when - cooldown,
    ).exists()
    if not recent:
        AlertEvent.objects.create(
            tank=tank, kind=kind, message=message[:200], created_at=when
        )


def has_active_dispense(tank, when, lost_l):
    approved = (
        FuelRequest.objects.filter(
            tank=tank,
            status="approved",
            decided_at__gte=when - DISPENSE_WINDOW,
            decided_at__lte=when + timedelta(minutes=5),
        ).aggregate(total=Sum("litres"))["total"]
        or 0.0
    )
    return approved > 0 and lost_l <= approved * 1.1


@csrf_exempt
@require_POST
def ingest(request):
    raw_text = request.body.decode(errors="replace")
    RawRequest.objects.create(body=raw_text[:MAX_RAW_BODY])

    expected_token = getattr(settings, "SENSOR_TOKEN", "") or ""
    token = request.GET.get("token", "")
    if not expected_token or not hmac.compare_digest(
        token.encode(), expected_token.encode()
    ):
        return JsonResponse({"ok": False, "error": "unauthorized"}, status=401)

    try:
        data = json.loads(raw_text)
        if not isinstance(data, dict):
            return ok_resp(ignored=True, reason="json must be object")
        uid = str(data.get("uid", "")).strip()
        if not uid:
            return ok_resp(ignored=True, reason="missing uid")
        tank = Tank.objects.filter(sensor_uid=uid).first()
        if not tank:
            return ok_resp(ignored=True, reason="unknown uid")
    except Exception:
        return ok_resp(ignored=True, reason="bad json")

    now = timezone.now()
    measured_at = parse_sensor_time(data.get("time"), fallback=now)
    clock_clamped = False
    if measured_at > now + FUTURE_CLOCK_SLACK:
        measured_at = now
        clock_clamped = True

    def respond(**extra):
        if clock_clamped:
            extra["time_clamped"] = True
        return ok_resp(**extra)

    rd_raw = str(data.get("rdWater", "") or "").strip()
    air_gap_m = parse_float(data.get("airHeight"))
    sh_m = parse_float(data.get("sh"))
    battery_pct = parse_int(data.get("battery"))
    battery_v = parse_float(data.get("braw"))
    charge_raw = str(data.get("charge", "") or "").strip().lower()
    is_charging = charge_raw == "charging"
    solar_parsed = parse_float(data.get("solar"))
    has_solar = solar_parsed is not None
    solar_v = solar_parsed if has_solar else 0.0
    charge_a = parse_float(data.get("chargeC"), default=0.0)
    signal_pct = parse_int(data.get("signal"))
    signal_csq = str(data.get("sraw", "") or "").strip()[:20]
    rr = str(data.get("rr", "") or "").strip()[:20]
    is_wet = str(data.get("sj", "0") or "0").strip() == "1"
    battery_str = (
        str(battery_pct)
        if battery_pct is not None
        else str(data.get("battery", ""))[:20]
    )

    # Mark tank alive using server arrival time so clock drift won't cause false offline
    tank.last_seen_at = now
    tank.last_battery_pct = battery_pct
    tank.last_battery_v = battery_v
    tank.is_charging = is_charging
    tank.last_solar_v = solar_v
    tank.last_charge_a = charge_a
    tank.last_signal_pct = signal_pct
    tank.last_signal_csq = signal_csq
    tank.is_wet = is_wet

    # Online recovery notice
    state = tank.alerts.filter(kind__in=["offline", "online"]).first()
    if state and state.kind == "offline":
        AlertEvent.objects.create(
            tank=tank,
            kind="online",
            message="Sensor back online",
            created_at=measured_at,
        )

    # Device health / tamper alerts
    if rr.lower() == "hall":
        AlertEvent.objects.create(
            tank=tank,
            kind="tamper",
            message="Cover opened - possible tamper",
            created_at=measured_at,
        )

    if battery_pct is not None:
        if battery_pct < 10:
            alert_once(
                tank, "battery", f"Critical low battery: {battery_pct}%", measured_at
            )
        elif battery_pct < 20:
            alert_once(
                tank, "battery", f"Low battery warning: {battery_pct}%", measured_at
            )

    if battery_v is not None and battery_v < 3.6:
        alert_once(
            tank, "battery", f"Low battery voltage: {battery_v:.2f}V", measured_at
        )

    local_hour = timezone.localtime(measured_at, LAGOS).hour
    if (
        has_solar
        and charge_raw == "no"
        and battery_pct is not None
        and battery_pct < 30
        and 10 <= local_hour < 16
        and solar_v < 3.0
    ):
        alert_once(tank, "solar", "Solar not charging", measured_at)

    if signal_pct is not None and signal_pct < 30:
        alert_once(tank, "signal", f"Weak signal: {signal_pct}%", measured_at)

    common = dict(
        tank=tank,
        recorded_at=measured_at,
        battery=battery_str,
        battery_v=battery_v,
        is_charging=is_charging,
        solar_v=solar_v,
        charge_a=charge_a,
        signal_pct=signal_pct,
        signal_csq=signal_csq,
        radar_m=rd_raw[:40],
        air_gap_m=air_gap_m,
        report_reason=rr,
        is_wet=is_wet,
        raw=data,
    )

    # Check rdWater error strings & water depth validity
    water_raw = data.get("water")
    water_m = parse_float(water_raw)
    radar_err = rd_raw if rd_raw.lower() in RADAR_ERRORS else ""
    max_m = (tank.diameter_mm / 1000.0) + 0.1

    err_label = ""
    err_detail = ""
    if radar_err:
        err_label = radar_err
        err_detail = f"rdWater={rd_raw}"
    elif water_m is None:
        err_label = "InvalidDepth"
        err_detail = f"missing/non-numeric water={water_raw!r}"
    elif water_m < -0.02:
        err_label = "InvalidDepth"
        err_detail = f"water={water_m:.3f}m < -0.02m"
    elif water_m > max_m:
        err_label = "InvalidDepth"
        err_detail = f"water={water_m:.3f}m > max {max_m:.3f}m"

    if err_label:
        if air_gap_m is not None or sh_m is not None:
            err_detail += f" (air={air_gap_m}, sh={sh_m})"
        err_label = err_label[:50]
        tank.sensor_error = err_label
        tank.save(update_fields=TANK_TELEMETRY_FIELDS)
        Reading.objects.create(
            fuel_height_mm=None, litres=None, status="invalid", **common
        )
        alert_once(
            tank,
            "sensor_error",
            f"Sensor Error: {err_label} ({err_detail})",
            measured_at,
            match_prefix=f"Sensor Error: {err_label}",
        )
        return respond(valid=False, sensor_error=err_label, reason=err_detail)

    # Valid radar reading
    tank.sensor_error = ""
    tank.save(update_fields=TANK_TELEMETRY_FIELDS)

    h_mm = max(0.0, min(water_m * 1000.0, tank.diameter_mm))
    cur = calibrated_litres(tank, h_mm)

    last_valid = tank.readings.filter(status="valid", litres__isnull=False).first()
    if last_valid is None:
        Reading.objects.create(fuel_height_mm=h_mm, litres=cur, status="valid", **common)
        return respond(litres=cur)

    # Late/out-of-order reading: keep in DB, skip theft/refill comparison
    if measured_at < last_valid.recorded_at:
        Reading.objects.create(fuel_height_mm=h_mm, litres=cur, status="valid", **common)
        return respond(litres=cur, note="backdated")

    pending = tank.readings.filter(
        status="pending",
        litres__isnull=False,
        recorded_at__gt=last_valid.recorded_at,
    ).first()

    if pending and (measured_at - pending.recorded_at) <= CONFIRM_SLACK:
        base = last_valid.litres
        diff_pend = pending.litres - base
        diff_now = cur - base

        if diff_pend < -DROP_L and diff_now < -DROP_L:
            pending.status = "valid"
            pending.save(update_fields=["status"])
            Reading.objects.create(
                fuel_height_mm=h_mm, litres=cur, status="valid", **common
            )
            lost = base - cur
            if not has_active_dispense(tank, measured_at, lost):
                AlertEvent.objects.create(
                    tank=tank,
                    kind="drop",
                    litres=round(lost, 2),
                    level_litres=cur,
                    message=f"Theft: Sudden drop {round(lost)} L",
                    created_at=measured_at,
                )
                return respond(litres=cur, alert="drop")
            return respond(litres=cur, note="authorized_dispense")

        if diff_pend > REFILL_L and diff_now > REFILL_L:
            pending.status = "valid"
            pending.save(update_fields=["status"])
            Reading.objects.create(
                fuel_height_mm=h_mm, litres=cur, status="valid", **common
            )
            gained = cur - base
            AlertEvent.objects.create(
                tank=tank,
                kind="refill",
                litres=round(gained, 2),
                level_litres=cur,
                message=f"Refill +{round(gained)} L",
                created_at=measured_at,
            )
            return respond(litres=cur, alert="refill")

        # Pending reading did not hold -> mark it as spike and ignore
        pending.status = "spike"
        pending.save(update_fields=["status"])
        if (measured_at - last_valid.recorded_at) <= EVENT_WINDOW and (
            diff_now < -DROP_L or diff_now > REFILL_L
        ):
            Reading.objects.create(
                fuel_height_mm=h_mm, litres=cur, status="pending", **common
            )
            return respond(
                litres=cur, status="pending_confirm", note="spike_ignored"
            )
        Reading.objects.create(fuel_height_mm=h_mm, litres=cur, status="valid", **common)
        return respond(litres=cur, note="spike_ignored")

    # Clear stale unconfirmed pending reading if too old
    if pending:
        pending.status = "spike"
        pending.save(update_fields=["status"])

    dt = measured_at - last_valid.recorded_at
    diff = cur - last_valid.litres
    if dt <= EVENT_WINDOW and (diff < -DROP_L or diff > REFILL_L):
        Reading.objects.create(
            fuel_height_mm=h_mm, litres=cur, status="pending", **common
        )
        return respond(litres=cur, status="pending_confirm")

    Reading.objects.create(fuel_height_mm=h_mm, litres=cur, status="valid", **common)
    return respond(litres=cur)