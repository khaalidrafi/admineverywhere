from django.contrib import admin

from .models import DevicePushToken


@admin.register(DevicePushToken)
class DevicePushTokenAdmin(admin.ModelAdmin):
    list_display = ("user", "platform", "device_label", "is_active", "updated_at")
    list_filter = ("platform", "is_active")
    search_fields = ("user__username", "device_label", "token")
