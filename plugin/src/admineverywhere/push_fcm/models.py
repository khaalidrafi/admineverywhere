"""Android device push tokens for FCM HTTP V1 delivery only."""
from __future__ import annotations

from django.conf import settings
from django.db import models


class DevicePushToken(models.Model):
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="push_tokens",
    )
    token = models.CharField(max_length=512, unique=True)
    platform = models.CharField(max_length=24, default="android")
    device_label = models.CharField(max_length=120, blank=True, default="")
    is_active = models.BooleanField(default=True, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self) -> str:
        return f"{self.user} ({self.platform}) active={self.is_active}"
