"""Optional Lark group bridge models for shared team chat."""
from __future__ import annotations

from django.conf import settings
from django.db import models
from django.utils import timezone


class TeamChatSettings(models.Model):
    """Singleton-style (pk=1) runtime settings for the shared Lark team group."""

    lark_chat_id = models.CharField(max_length=128, blank=True, default="")
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Team chat settings"
        verbose_name_plural = "Team chat settings"

    def __str__(self) -> str:
        return f"Lark chat group: {self.lark_chat_id or '(unset)'}"


class LarkUserMapping(models.Model):
    """Maps a Django staff user to their Lark open_id (ou_...)."""

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="lark_mapping",
    )
    lark_open_id = models.CharField(max_length=128, unique=True)
    display_name = models.CharField(max_length=120, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Lark user mapping"

    def __str__(self) -> str:
        return f"{self.user} -> {self.lark_open_id}"


class ChatMessage(models.Model):
    """Persisted message synced with one shared Lark group chat."""

    DIRECTION_IN = "in"
    DIRECTION_OUT = "out"
    DIRECTION_CHOICES = (
        (DIRECTION_IN, "Inbound (Lark -> Admin)"),
        (DIRECTION_OUT, "Outbound (Admin -> Lark)"),
    )

    chat_id = models.CharField(max_length=128, db_index=True)
    lark_message_id = models.CharField(max_length=128, unique=True, null=True, blank=True)
    sender_user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="team_chat_messages",
    )
    sender_open_id = models.CharField(max_length=128, blank=True, default="")
    sender_name = models.CharField(max_length=120, blank=True, default="")
    direction = models.CharField(max_length=8, choices=DIRECTION_CHOICES, default=DIRECTION_IN)
    text = models.TextField()
    created_at = models.DateTimeField(default=timezone.now, db_index=True)

    class Meta:
        ordering = ("created_at", "id")

    def __str__(self) -> str:
        return f"[{self.direction}] {self.sender_name or self.sender_open_id}: {self.text[:40]}"
