from django.contrib import admin
from django.urls import path
from myapp import api, exports
from myapp import views_auth_admin as auth_views
from myapp.views import ingest

urlpatterns = [
    path("admin/", admin.site.urls),
    path("api/jjy/report", ingest),
    path("api/jjy/report/", ingest),
    path("api/ingest", ingest),
    path("api/ingest/", ingest),

    # Updated auth & self-service
    path("api/auth/login/", auth_views.login_view),
    path("api/auth/refresh/", auth_views.refresh_view),
    path("api/auth/logout/", auth_views.logout_view),
    path("api/me/", auth_views.me_view),
    path("api/me/change-password/", auth_views.change_own_password),

    # Admin user management
    path("api/admin/users/", auth_views.admin_users_collection),
    path("api/admin/users/<int:user_id>/", auth_views.admin_user_detail),
    path("api/admin/users/<int:user_id>/set-password/", auth_views.set_user_password),
    path("api/admin/users/<int:user_id>/block/", auth_views.block_user),
    path("api/admin/users/<int:user_id>/unblock/", auth_views.unblock_user),
    path("api/admin/users/<int:user_id>/revoke-sessions/", auth_views.revoke_user_sessions),
    path("api/admin/users/<int:user_id>/audit/", auth_views.user_audit_log),

    # Existing app endpoints (untouched)
    path("api/tanks/", api.tanks),
    path("api/tanks/<int:tank_id>/history/", api.history),
    path("api/tanks/<int:tank_id>/summary/", api.summary),
    path("api/alerts/", api.alerts),
    path("api/requests/", api.fuel_requests),
    path("api/requests/<int:req_id>/decide/", api.decide),
    path("api/users/", api.users),
    path("api/export/", exports.export_data),
]