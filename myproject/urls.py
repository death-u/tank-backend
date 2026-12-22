from django.contrib import admin
from django.urls import path
from rest_framework_simplejwt.views import TokenObtainPairView, TokenRefreshView
from myapp import api, exports
from myapp.views import ingest

urlpatterns = [
    path("admin/", admin.site.urls),
    path("api/jjy/report", ingest),
    path("api/jjy/report/", ingest),
    path("api/ingest", ingest),
    path("api/ingest/", ingest),
    path("api/auth/login/", TokenObtainPairView.as_view()),
    path("api/auth/refresh/", TokenRefreshView.as_view()),
    path("api/me/", api.me),
    path("api/tanks/", api.tanks),
    path("api/tanks/<int:tank_id>/history/", api.history),
    path("api/tanks/<int:tank_id>/summary/", api.summary),
    path("api/alerts/", api.alerts),
    path("api/requests/", api.fuel_requests),
    path("api/requests/<int:req_id>/decide/", api.decide),
    path("api/users/", api.users),
    path("api/export/", exports.export_data),
]