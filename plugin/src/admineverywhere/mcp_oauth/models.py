"""Models for the optional admineverywhere.mcp_oauth Django app.

Adapted from the OAuth 2.1 models originally written by Gemini 4 Hydrogen,
with fresh plugin migration and extensions for unverified client names (D2),
unused client cleanup (D4/F6), lost-response refresh retry grace (F3),
shared atomic rate limiting (D7), and callback-host agent token binding (F8).
"""
from django.conf import settings
from django.db import models
from django.utils import timezone


class McpOAuthClient(models.Model):
    client_id = models.CharField(max_length=120, unique=True)
    client_name = models.CharField(max_length=160, blank=True, default="")
    # Self-registered (DCR) names are untrusted and shown as unverified (D2).
    is_verified_name = models.BooleanField(default=False)
    redirect_uris = models.JSONField(default=list)
    token_endpoint_auth_method = models.CharField(max_length=32, default="none")
    client_secret_hash = models.CharField(max_length=64, blank=True, default="")
    last_used_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return self.client_name or self.client_id


class McpOAuthCode(models.Model):
    code_hash = models.CharField(max_length=64, unique=True)
    client = models.ForeignKey(
        McpOAuthClient, on_delete=models.CASCADE, related_name="auth_codes",
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="mcp_oauth_codes",
    )
    redirect_uri = models.TextField()
    code_challenge = models.CharField(max_length=128, blank=True, default="")
    scope = models.CharField(max_length=255, blank=True, default="mcp")
    resource = models.TextField(blank=True, default="")
    callback_host = models.CharField(max_length=255, blank=True, default="")
    expires_at = models.DateTimeField()
    used_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)


class McpOAuthToken(models.Model):
    access_token_hash = models.CharField(max_length=64, unique=True)
    refresh_token_hash = models.CharField(
        max_length=64, unique=True, null=True, blank=True,
    )
    # Tracks the immediately preceding refresh hash for lost-response retries
    # within the rotation grace window (F3).
    previous_refresh_token_hash = models.CharField(
        max_length=64, null=True, blank=True, db_index=True,
    )
    rotated_at = models.DateTimeField(null=True, blank=True)
    client = models.ForeignKey(
        McpOAuthClient, on_delete=models.CASCADE, related_name="tokens",
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="mcp_oauth_tokens",
    )
    scope = models.CharField(max_length=255, blank=True, default="mcp")
    resource = models.TextField(blank=True, default="")
    callback_host = models.CharField(max_length=255, blank=True, default="")
    expires_at = models.DateTimeField()
    refresh_expires_at = models.DateTimeField(null=True, blank=True)
    revoked_at = models.DateTimeField(null=True, blank=True)
    last_used_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"Token #{self.pk} ({self.user_id} -> {self.callback_host})"


class McpOAuthRateLimit(models.Model):
    """Shared, DB-backed atomic rate-limit counter (D4, D7)."""
    bucket = models.CharField(max_length=191, unique=True)
    count = models.PositiveIntegerField(default=0)
    window_expires_at = models.DateTimeField(db_index=True)


def revoke_user_tokens(user) -> int:
    """Revoke all active OAuth tokens and unused auth codes for ``user`` (D6)."""
    now = timezone.now()
    McpOAuthCode.objects.filter(user=user, used_at__isnull=True).update(used_at=now)
    return McpOAuthToken.objects.filter(user=user, revoked_at__isnull=True).update(
        revoked_at=now
    )
