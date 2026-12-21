from datetime import timedelta
from django.contrib.auth.models import User, Group
from django.db.models import Avg
from django.db.models.functions import TruncHour, TruncDay
from django.utils import timezone
from rest_framework.decorators import api_view
from rest_framework.response import Response
from .models import Tank, Reading, AlertEvent, FuelRequest
from django.conf import settings

OFFLINE_AFTER = timedelta(minutes=settings.OFFLINE_MINUTES)

def role_of(user):
    if user.is_superuser:
        return "Admin"
    g = user.groups.first()
    return g.name if g else "User"

def is_staff_role(user):
    return role_of(user) in ("Admin", "Manager")

@api_view(["GET"])
def me(request):
    u = request.user
    return Response({"id": u.id, "username": u.username, "role": role_of(u)})

@api_view(["GET"])
def tanks(request):
    now = timezone.now()
    out = []
    for t in Tank.objects.filter(is_active=True).order_by("name"):
        r = t.readings.first()
        out.append({
            "id": t.id, "name": t.name, "capacity_litres": t.capacity_litres,
            "litres": round(r.litres) if r else None,
            "percent": round(r.litres / t.capacity_litres * 100, 1) if r else None,
            "battery": r.battery if r else None,
            "last_updated": r.recorded_at if r else None,
            "online": bool(r and now - r.recorded_at < OFFLINE_AFTER),
        })
    pending = None
    if is_staff_role(request.user):
        pending = FuelRequest.objects.filter(status="pending").count()
    return Response({"tanks": out, "pending_requests": pending})

@api_view(["GET"])
def history(request, tank_id):
    if not is_staff_role(request.user):
        return Response({"error": "forbidden"}, status=403)
    rng = request.GET.get("range", "24h")
    spans = {"24h": timedelta(hours=24), "7d": timedelta(days=7),
             "30d": timedelta(days=30), "1y": timedelta(days=365)}
    since = timezone.now() - spans.get(rng, spans["24h"])
    qs = Reading.objects.filter(tank_id=tank_id, recorded_at__gte=since)
    if rng == "24h":
        data = [{"t": r.recorded_at, "litres": round(r.litres)}
                for r in qs.order_by("recorded_at")]
    else:
        trunc = TruncHour if rng == "7d" else TruncDay
        rows = (qs.annotate(b=trunc("recorded_at")).values("b")
                  .annotate(l=Avg("litres")).order_by("b"))
        data = [{"t": x["b"], "litres": round(x["l"])} for x in rows]
    return Response(data)

@api_view(["GET"])
def alerts(request):
    if not is_staff_role(request.user):
        return Response({"error": "forbidden"}, status=403)
    qs = AlertEvent.objects.select_related("tank")[:100]
    return Response([{"id": a.id, "tank": a.tank.name, "kind": a.kind,
                      "litres": a.litres, "message": a.message,
                      "created_at": a.created_at} for a in qs])

def req_json(r):
    return {"id": r.id, "tank": r.tank.name, "tank_id": r.tank_id,
            "litres": r.litres, "reason": r.reason, "status": r.status,
            "requested_by": r.requested_by.username,
            "decided_by": r.decided_by.username if r.decided_by else None,
            "note": r.note, "created_at": r.created_at}

@api_view(["GET", "POST"])
def fuel_requests(request):
    if request.method == "POST":
        try:
            tank = Tank.objects.get(id=request.data["tank"], is_active=True)
            amount = float(request.data["litres"])
        except Exception:
            return Response({"error": "tank and litres are required"}, status=400)
        reason = str(request.data.get("reason", "")).strip()
        if not (amount > 0) or amount > tank.capacity_litres:
            return Response({"error": "litres must be above 0 and within tank capacity"}, status=400)
        if not reason or len(reason) > 200:
            return Response({"error": "reason is required (max 200 characters)"}, status=400)
        r = FuelRequest.objects.create(
            tank=tank, requested_by=request.user, litres=amount, reason=reason)
        return Response(req_json(r), status=201)
    qs = FuelRequest.objects.select_related("tank", "requested_by", "decided_by")
    if not is_staff_role(request.user):
        qs = qs.filter(requested_by=request.user)
    status = request.GET.get("status")
    if status:
        qs = qs.filter(status=status)
    return Response([req_json(r) for r in qs])

@api_view(["POST"])
def decide(request, req_id):
    if not is_staff_role(request.user):
        return Response({"error": "forbidden"}, status=403)
    try:
        r = FuelRequest.objects.get(id=req_id, status="pending")
    except FuelRequest.DoesNotExist:
        return Response({"error": "not found or already decided"}, status=404)
    action = request.data.get("action")
    if action not in ("approve", "reject"):
        return Response({"error": "action must be approve or reject"}, status=400)
    r.status = "approved" if action == "approve" else "rejected"
    r.decided_by = request.user
    r.decided_at = timezone.now()
    r.note = str(request.data.get("note", ""))[:200]
    r.save()
    return Response(req_json(r))

@api_view(["GET", "POST"])
def users(request):
    if role_of(request.user) != "Admin":
        return Response({"error": "forbidden"}, status=403)
    if request.method == "POST":
        d = request.data
        role = d.get("role", "User")
        if role not in ("Admin", "Manager", "User"):
            return Response({"error": "bad role"}, status=400)
        if not d.get("username") or not d.get("password"):
            return Response({"error": "username and password required"}, status=400)
        if User.objects.filter(username=d["username"]).exists():
            return Response({"error": "username taken"}, status=400)
        u = User.objects.create_user(d["username"], d.get("email", ""), d["password"])
        g, _ = Group.objects.get_or_create(name=role)
        u.groups.add(g)
        return Response({"id": u.id, "username": u.username, "role": role}, status=201)
    return Response([{"id": u.id, "username": u.username, "email": u.email,
                      "role": role_of(u)} for u in User.objects.all()])