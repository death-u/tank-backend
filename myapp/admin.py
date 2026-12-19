from django.contrib import admin
from .models import Tank, Reading, RawRequest, AlertEvent, FuelRequest

for m in (Tank, Reading, RawRequest, AlertEvent, FuelRequest):
    admin.site.register(m)