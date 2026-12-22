from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo
from django.contrib.auth.models import Group, User
from django.db.models import Avg, Count, Max, Min
from django.db.models.functions import TruncDay, TruncHour
from django.utils import timezone
from rest_framework.decorators import api_view
from rest_framework.response import Response
from .models import AlertEvent, FuelRequest, Reading, Tank

LAGOS = ZoneInfo("Africa/Lagos")
PRESETS = {
    "1h": timedelta(hours=1),
    "6h": timedelta(hours=6),
    "24h": timedelta(hours=24),
    "7d": timedelta(days=7),
    "30d": timedelta(days=30),
    "90d": timedelta(days=90),
    "1y": timedelta(days=365),
}
KINDS = (
    "drop",
    "refill",
    "offline",
    "online",
    "tamper",
    "battery",
    "solar",
    "signal",
    "sensor_error",
)
STATUSES = ("pending", "approved", "rejected")
MAX_POINTS = 2000


# ---------- helpers ----------
def role_of(user):
    if user.is_superuser:
        return "Admin"
    g = user.groups.first()
    return g.name if g else "User"


def is_staff_role(user):
    return role_of(user) in ("Admin", "Manager")


def parse_day(s):
    try:
        return datetime.strptime(s, "%Y-%m-%d").date()
    except (TypeError, ValueError):
        raise ValueError(f"Bad date '{s}'. Use YYYY-MM-DD.")


def day_start(d):
    return datetime.combine(d, time.min, tzinfo=LAGOS)


def to_int(g, name, default, lo, hi):
    try:
        v = int(g.get(name, default))
    except (TypeError, ValueError):
        raise ValueError(f"{name} must be a number")
    return max(lo, min(v, hi))


def get_window(request):
    """Returns (start, end) as aware datetimes. end is exclusive."""
    g = request.GET
    now = timezone.now()
    if g.get("from") or g.get("to"):
        if not g.get("from"):
            raise ValueError("from is required when to is given")
        d1 = parse_day(g["from"])
        today = timezone.localtime(now, LAGOS).date()
        if d1 > today:
            raise ValueError("from is in the future")
        d2 = parse_day(g["to"]) if g.get("to") else today
        if d1 > d2:
            raise ValueError("from must not be after to")
        if (d2 - d1).days > 366:
            raise ValueError("Range too long (maximum 366 days)")
        start = day_start(d1)
        end = min(day_start(d2 + timedelta(days=1)), now + timedelta(seconds=1))
        return start, end
    rng = g.get("range", "24h")
    if rng not in PRESETS:
        raise ValueError("range must be one of " + ", ".join(PRESETS))
    return now - PRESETS[rng], now + timedelta(seconds=1)


def pick_resolution(request, start, end):
    res = request.GET.get("resolution", "auto") or "auto"
    if res == "auto":
        span = end - start
        if span <= timedelta(days=2):
            return "raw"
        return "hourly" if span <= timedelta(days=31) else "daily"
    if res not in ("raw", "hourly", "daily"):
        raise ValueError("resolution must be raw, hourly or daily")
    return res


def downsample(rows):
    if len(rows) > MAX_POINTS:
        step = -(-len(rows) // MAX_POINTS)
        last = rows[-1]
        rows = rows[::step]
        if rows[-1] != last:
            rows.append(last)
    return rows


def apply_dates(qs, g, field):
    if g.get("from"):
        qs = qs.filter(**{f"{field}__gte": day_start(parse_day(g["from"]))})
    if g.get("to"):
        qs = qs.filter(**{f"{field}__lt": day_start(parse_day(g["to"]) + timedelta(days=1))})
    return qs


def bad(msg, status=400):
    return Response({"error": msg}, status=status)


# ---------- basic ----------
@api_view(["GET"])
def me(request):
    u = request.user
    return Response({"id": u.id, "username": u.username, "role": role_of(u)})


@api_view(["GET"])
def tanks(request):
    now = timezone.now()
    out = []
    for t in Tank.objects.filter(is_active=True).order_by("name"):
        r = t.readings.filter(status="valid", litres__isnull=False).first()
        last_any = t.readings.first()
        seen = t.last_seen_at or (last_any.recorded_at if last_any else None)
        offline_limit = timedelta(seconds=t.report_interval_s) + timedelta(minutes=10)
        battery = str(t.last_battery_pct) if t.last_battery_pct is not None else (r.battery if r else None)
        out.append({
            "id": t.id,
            "name": t.name,
            "capacity_litres": t.capacity_litres,
            "litres": round(r.litres) if r else None,
            "percent": round(r.litres / t.capacity_litres * 100, 1) if r else None,
            "battery": battery,
            "battery_v": t.last_battery_v,
            "is_charging": t.is_charging,
            "solar_v": t.last_solar_v,
            "charge_a": t.last_charge_a,
            "signal_pct": t.last_signal_pct,
            "is_wet": t.is_wet,
            "sensor_error": t.sensor_error or None,
            "report_interval_s": t.report_interval_s,
            "last_seen_at": seen,
            "last_updated": r.recorded_at if r else None,
            "online": bool(seen and now - seen < offline_limit),
        })
    pending = None
    if is_staff_role(request.user):
        pending = FuelRequest.objects.filter(status="pending").count()
    return Response({"tanks": out, "pending_requests": pending})


# ---------- history and summary ----------
@api_view(["GET"])
def history(request, tank_id):
    if not is_staff_role(request.user):
        return bad("forbidden", 403)
    try:
        start, end = get_window(request)
        res = pick_resolution(request, start, end)
        agg_mode = (request.GET.get("agg", "last") or "last").lower()
        if agg_mode not in ("last", "avg"):
            raise ValueError("agg must be last or avg")
    except ValueError as e:
        return bad(str(e))
    qs = Reading.objects.filter(
        tank_id=tank_id,
        status="valid",
        litres__isnull=False,
        recorded_at__gte=start,
        recorded_at__lt=end,
    )
    if res == "raw":
        rows = downsample(list(qs.order_by("recorded_at", "id").values_list("recorded_at", "litres")))
        return Response([{"t": t, "litres": round(l)} for t, l in rows])

    trunc = TruncHour if res == "hourly" else TruncDay
    rows = downsample(list(
        qs.annotate(b=trunc("recorded_at", tzinfo=LAGOS))
          .values("b")
          .annotate(
              avg_l=Avg("litres"),
              mn=Min("litres"),
              mx=Max("litres"),
              last_ts=Max("recorded_at"),
          )
          .order_by("b")
    ))
    last_by_ts = {}
    if rows:
        last_ts_list = [x["last_ts"] for x in rows]
        for ts, val in (
            Reading.objects.filter(
                tank_id=tank_id,
                status="valid",
                litres__isnull=False,
                recorded_at__in=last_ts_list,
            )
            .order_by("recorded_at", "id")
            .values_list("recorded_at", "litres")
        ):
            last_by_ts[ts] = val

    data = []
    for x in rows:
        avg_val = round(x["avg_l"])
        last_val = round(last_by_ts.get(x["last_ts"], x["avg_l"]))
        data.append({
            "t": x["b"],
            "litres": last_val if agg_mode == "last" else avg_val,
            "avg": avg_val,
            "min": round(x["mn"]),
            "max": round(x["mx"]),
        })
    return Response(data)


@api_view(["GET"])
def summary(request, tank_id):
    if not is_staff_role(request.user):
        return bad("forbidden", 403)
    try:
        start, end = get_window(request)
    except ValueError as e:
        return bad(str(e))
    if not Tank.objects.filter(id=tank_id).exists():
        return bad("tank not found", 404)
    qs = Reading.objects.filter(
        tank_id=tank_id,
        status="valid",
        litres__isnull=False,
        recorded_at__gte=start,
        recorded_at__lt=end,
    )
    agg = qs.aggregate(mn=Min("litres"), mx=Max("litres"), av=Avg("litres"), n=Count("id"))
    ordered = qs.order_by("recorded_at", "id")
    first, last = ordered.first(), ordered.last()
    al = AlertEvent.objects.filter(tank_id=tank_id, created_at__gte=start, created_at__lt=end)
    r = lambda v: None if v is None else round(v)
    return Response({
        "start_litres": r(first.litres) if first else None,
        "end_litres": r(last.litres) if last else None,
        "min_litres": r(agg["mn"]),
        "max_litres": r(agg["mx"]),
        "avg_litres": r(agg["av"]),
        "readings_count": agg["n"],
        "drops": al.filter(kind="drop").count(),
        "refills": al.filter(kind="refill").count(),
    })


# ---------- alerts ----------
@api_view(["GET"])
def alerts(request):
    if not is_staff_role(request.user):
        return bad("forbidden", 403)
    g = request.GET
    qs = AlertEvent.objects.select_related("tank")
    try:
        if g.get("tank"):
            qs = qs.filter(tank_id=to_int(g, "tank", 0, 0, 10**9))
        kind = g.get("kind")
        if kind:
            if kind not in KINDS:
                raise ValueError("kind must be one of " + ", ".join(KINDS))
            qs = qs.filter(kind=kind)
        qs = apply_dates(qs, g, "created_at")
        limit = to_int(g, "limit", 100, 1, 500)
        offset = to_int(g, "offset", 0, 0, 10**9)
    except ValueError as e:
        return bad(str(e))
    return Response([
        {
            "id": a.id,
            "tank": a.tank.name,
            "kind": a.kind,
            "litres": a.litres,
            "message": a.message,
            "created_at": a.created_at,
        }
        for a in qs[offset:offset + limit]
    ])


# ---------- fuel requests ----------
def req_json(r):
    return {
        "id": r.id,
        "tank": r.tank.name,
        "tank_id": r.tank_id,
        "litres": r.litres,
        "reason": r.reason,
        "status": r.status,
        "requested_by": r.requested_by.username,
        "decided_by": r.decided_by.username if r.decided_by else None,
        "note": r.note,
        "created_at": r.created_at,
    }


@api_view(["GET", "POST"])
def fuel_requests(request):
    if request.method == "POST":
        try:
            tank = Tank.objects.get(id=request.data["tank"], is_active=True)
            amount = float(request.data["litres"])
        except Exception:
            return bad("tank and litres are required")
        reason = str(request.data.get("reason", "")).strip()
        if not (amount > 0) or amount > tank.capacity_litres:
            return bad("litres must be above 0 and within tank capacity")
        if not reason or len(reason) > 200:
            return bad("reason is required (max 200 characters)")
        r = FuelRequest.objects.create(
            tank=tank, requested_by=request.user, litres=amount, reason=reason
        )
        return Response(req_json(r), status=201)

    g = request.GET
    qs = FuelRequest.objects.select_related("tank", "requested_by", "decided_by")
    if not is_staff_role(request.user):
        qs = qs.filter(requested_by=request.user)
    try:
        status = g.get("status")
        if status:
            if status not in STATUSES:
                raise ValueError("status must be one of " + ", ".join(STATUSES))
            qs = qs.filter(status=status)
        if g.get("tank"):
            qs = qs.filter(tank_id=to_int(g, "tank", 0, 0, 10**9))
        qs = apply_dates(qs, g, "created_at")
    except ValueError as e:
        return bad(str(e))
    return Response([req_json(r) for r in qs])


@api_view(["POST"])
def decide(request, req_id):
    if not is_staff_role(request.user):
        return bad("forbidden", 403)
    try:
        r = FuelRequest.objects.get(id=req_id, status="pending")
    except FuelRequest.DoesNotExist:
        return bad("not found or already decided", 404)
    action = request.data.get("action")
    if action not in ("approve", "reject"):
        return bad("action must be approve or reject")
    r.status = "approved" if action == "approve" else "rejected"
    r.decided_by = request.user
    r.decided_at = timezone.now()
    r.note = str(request.data.get("note", ""))[:200]
    r.save()
    return Response(req_json(r))


# ---------- users ----------
@api_view(["GET", "POST"])
def users(request):
    if role_of(request.user) != "Admin":
        return bad("forbidden", 403)
    if request.method == "POST":
        d = request.data
        role = d.get("role", "User")
        if role not in ("Admin", "Manager", "User"):
            return bad("bad role")
        if not d.get("username") or not d.get("password"):
            return bad("username and password required")
        if User.objects.filter(username=d["username"]).exists():
            return bad("username taken")
        u = User.objects.create_user(d["username"], d.get("email", ""), d["password"])
        g, _ = Group.objects.get_or_create(name=role)
        u.groups.add(g)
        return Response({"id": u.id, "username": u.username, "role": role}, status=201)
    return Response([
        {"id": u.id, "username": u.username, "email": u.email, "role": role_of(u)}
        for u in User.objects.all()
    ])