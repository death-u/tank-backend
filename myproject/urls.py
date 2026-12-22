"""
URL configuration for myproject project.

The `urlpatterns` list routes URLs to views. For more information please see:
    https://docs.djangoproject.com/en/6.1/topics/http/urls/
Examples:
Function views
    1. Add an import:  from my_app import views
    2. Add a URL to urlpatterns:  path('', views.home, name='home')
Class-based views
    1. Add an import:  from other_app.views import Home
    2. Add a URL to urlpatterns:  path('', Home.as_view(), name='home')
Including another URLconf
    1. Import the include() function: from django.urls import include, path
    2. Add a URL to urlpatterns:  path('blog/', include('blog.urls'))
"""
# from django.contrib import admin
# from django.urls import path
# from myapp.views import ingest

# urlpatterns = [
#     path('admin/', admin.site.urls),
#     path("api/ingest/", ingest),
# ]
from django.contrib import admin
from django.urls import path
from rest_framework_simplejwt.views import TokenObtainPairView, TokenRefreshView
from myapp import api
from myapp.views import ingest

urlpatterns = [
    path("admin/", admin.site.urls),
    path("api/ingest/", ingest),
    path("api/auth/login/", TokenObtainPairView.as_view()),
    path("api/auth/refresh/", TokenRefreshView.as_view()),
    path("api/me/", api.me),
    path("api/tanks/", api.tanks),
    path("api/tanks/<int:tank_id>/history/", api.history),
    path("api/alerts/", api.alerts),
    path("api/requests/", api.fuel_requests),
    path("api/requests/<int:req_id>/decide/", api.decide),
    path("api/users/", api.users),
    path("api/tanks/<int:tank_id>/summary/", api.summary),
]