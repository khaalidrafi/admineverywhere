"""Shared atomic rate limiting and unused DCR client cleanup (D4, D7, F6).

Uses a DB-backed atomic counter by default so limits hold across worker
processes without requiring Redis. Hosts may replace it by setting
``MCP_OAUTH_RATE_LIMITER`` to a callable (or dotted import path) taking
``(bucket: str, limit: int, window_seconds: int) -> bool``.
"""
from __future__ import annotations

import hashlib
from datetime import timedelta

from django.conf import settings
from django.db import transaction
from django.db.models import F
from django.utils import timezone
from django.utils.module_loading import import_string

from . import config
from .models import McpOAuthClient, McpOAuthCode, McpOAuthRateLimit


def _load_hook():
    hook = getattr(settings, "MCP_OAUTH_RATE_LIMITER", None)
    if hook is None:
        return None
    if isinstance(hook, str):
        return import_string(hook)
    return hook


def allow(bucket: str, limit: int, window_seconds: int) -> bool:
    """Atomically consume 1 hit from ``bucket``; return True iff allowed."""
    hook = _load_hook()
    if hook is not None:
        return bool(hook(bucket, limit, window_seconds))

    now = timezone.now()
    expires = now + timedelta(seconds=window_seconds)
    bucket_key = bucket if len(bucket) <= 191 else f"sha256:{hashlib.sha256(bucket.encode('utf-8')).hexdigest()}"
    with transaction.atomic():
        row, created = McpOAuthRateLimit.objects.select_for_update().get_or_create(
            bucket=bucket_key,
            defaults={"count": 1, "window_expires_at": expires},
        )
        if created:
            return True
        if row.window_expires_at <= now:
            row.count = 1
            row.window_expires_at = expires
            row.save(update_fields=["count", "window_expires_at"])
            return True
        if row.count >= limit:
            return False
        McpOAuthRateLimit.objects.filter(pk=row.pk).update(count=F("count") + 1)
        return True


def cleanup_unused(days: int | None = None) -> dict:
    """Remove expired codes, expired rate-limit rows, and unused DCR clients."""
    now = timezone.now()
    retention_days = config.client_cleanup_days() if days is None else days
    cutoff = now - timedelta(days=retention_days)

    codes_deleted, _ = McpOAuthCode.objects.filter(expires_at__lte=now).delete()
    limits_deleted, _ = McpOAuthRateLimit.objects.filter(window_expires_at__lte=now).delete()
    # Only prune self-registered (unverified) clients that were never used and
    # hold no tokens or active auth codes.
    clients_deleted, _ = (
        McpOAuthClient.objects
        .filter(
            is_verified_name=False,
            last_used_at__isnull=True,
            created_at__lte=cutoff,
            tokens__isnull=True,
            auth_codes__isnull=True,
        )
        .delete()
    )
    return {
        "codes_deleted": codes_deleted,
        "rate_limits_deleted": limits_deleted,
        "clients_deleted": clients_deleted,
    }
