"""Lightweight stdlib client for international Lark Custom App (open.larksuite.com).

Uses only tenant_access_token and the 7 base scopes:
  - im:message:send_as_bot
  - im:message:readonly
  - im:message.group_msg
  - im:chat:read
  - im:chat.members:read
  - contact:contact.base:readonly
  - contact:user.base:readonly

Optimized for Lark Starter plan API quotas:
  - Shares tenant_access_token via Django cache across requests (avoids auth call
    per request; refreshes 5 minutes before expiry).
  - Enforces a shared per-chat sync cooldown (LARK_SYNC_MIN_INTERVAL_SECONDS,
    default 60s) so multiple open admin tabs share one upstream poll.
  - Uses an incremental start_time cursor and small default page_size (20).
  - Backs off automatically on HTTP 429 / Lark code 99991400 (LARK_BACKOFF_SECONDS,
    default 120s) and serves cached DB messages during cooldown/backoff.

No Event URL / Encrypt Key is required for v1.
"""
from __future__ import annotations

import hashlib
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone as dt_timezone

from django.conf import settings
from django.core.cache import cache
from django.db import OperationalError, ProgrammingError

from .models import ChatMessage, LarkUserMapping, TeamChatSettings

DEFAULT_API_BASE = "https://open.larksuite.com"
DEFAULT_SYNC_MIN_INTERVAL_SECONDS = 60
DEFAULT_SYNC_PAGE_SIZE = 20
DEFAULT_BACKOFF_SECONDS = 120
CURSOR_OVERLAP_SECONDS = 5
RATE_LIMIT_CODES = frozenset({99991400})

REQUIRED_SCOPES = (
    "im:message:send_as_bot",
    "im:message:readonly",
    "im:message.group_msg",
    "im:chat:read",
    "im:chat.members:read",
    "contact:contact.base:readonly",
    "contact:user.base:readonly",
)


class LarkRateLimitError(RuntimeError):
    """Raised when Lark responds with HTTP 429 or a rate-limit error code."""


def _cfg(name: str, default: str = "") -> str:
    val = getattr(settings, name, None)
    if val is None or val == "":
        val = os.environ.get(name, default)
    return str(val or "").strip()


def _cfg_int(name: str, default: int, minimum: int = 0) -> int:
    raw = _cfg(name, str(default))
    try:
        return max(minimum, int(raw))
    except ValueError:
        return default


def api_base() -> str:
    return _cfg("LARK_BASE_URL", DEFAULT_API_BASE).rstrip("/")


def _db_chat_id() -> str:
    try:
        val = (
            TeamChatSettings.objects.filter(pk=1)
            .values_list("lark_chat_id", flat=True)
            .first()
        )
        return str(val or "").strip()
    except (OperationalError, ProgrammingError):
        return ""


def configured_chat_source() -> str:
    """Return 'database', 'env', or '' indicating where the active chat group is set."""
    if _db_chat_id():
        return "database"
    if _cfg("LARK_CHAT_ID", ""):
        return "env"
    return ""


def configured_chat_id() -> str:
    """Return the active Lark group chat_id (DB override first, else LARK_CHAT_ID)."""
    return _db_chat_id() or _cfg("LARK_CHAT_ID", "")


def sync_min_interval_seconds() -> int:
    return _cfg_int("LARK_SYNC_MIN_INTERVAL_SECONDS", DEFAULT_SYNC_MIN_INTERVAL_SECONDS, minimum=0)


def sync_page_size() -> int:
    return min(50, _cfg_int("LARK_SYNC_PAGE_SIZE", DEFAULT_SYNC_PAGE_SIZE, minimum=1))


def backoff_seconds() -> int:
    return _cfg_int("LARK_BACKOFF_SECONDS", DEFAULT_BACKOFF_SECONDS, minimum=10)


def _token_cache_key(base_url: str, app_id: str) -> str:
    digest = hashlib.sha256(f"{base_url}|{app_id}".encode("utf-8")).hexdigest()[:16]
    return f"team_chat:lark_tenant_token:{digest}"


def _chat_cache_prefix(chat_id: str) -> str:
    digest = hashlib.sha256(chat_id.encode("utf-8")).hexdigest()[:16]
    return f"team_chat:lark_sync:{digest}"


def _last_sync_key(chat_id: str) -> str:
    return f"{_chat_cache_prefix(chat_id)}:last_ts"


def _backoff_key(chat_id: str) -> str:
    return f"{_chat_cache_prefix(chat_id)}:backoff_until"


def _cursor_key(chat_id: str) -> str:
    return f"{_chat_cache_prefix(chat_id)}:cursor"


def next_poll_after_seconds(chat_id: str) -> int:
    """Seconds until the next upstream sync is permitted for this chat."""
    now = time.time()
    min_interval = sync_min_interval_seconds()
    backoff_until = cache.get(_backoff_key(chat_id))
    if backoff_until and backoff_until > now:
        return max(1, int(round(backoff_until - now)))
    last_ts = cache.get(_last_sync_key(chat_id))
    if last_ts and min_interval > 0:
        remaining = (last_ts + min_interval) - now
        if remaining > 0:
            return max(1, int(round(remaining)))
    return max(1, min_interval) if min_interval > 0 else 60


def _http_json(method: str, url: str, body: dict | None = None,
               headers: dict[str, str] | None = None, timeout: int = 15) -> dict:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req_headers = {"Accept": "application/json", **(headers or {})}
    if data is not None:
        req_headers.setdefault("Content-Type", "application/json; charset=utf-8")
    req = urllib.request.Request(url, data=data, method=method, headers=req_headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8") or "{}"
            payload = json.loads(raw)
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")
        if exc.code == 429:
            raise LarkRateLimitError(f"Lark API rate limited (HTTP 429): {detail}") from exc
        raise RuntimeError(f"Lark API HTTP {exc.code}: {detail}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"Lark API unreachable: {exc.reason}") from exc
    if isinstance(payload, dict) and payload.get("code") not in (None, 0):
        code = payload.get("code")
        msg = payload.get("msg") or "unknown error"
        if code in RATE_LIMIT_CODES:
            raise LarkRateLimitError(f"Lark API rate limited ({code}): {msg}")
        raise RuntimeError(f"Lark API error {code}: {msg}")
    return payload


class LarkClient:
    """Minimal international Lark REST client with shared Django cache token storage."""

    def __init__(self, app_id: str | None = None, app_secret: str | None = None,
                 base_url: str | None = None):
        self.app_id = (app_id if app_id is not None else _cfg("LARK_APP_ID")).strip()
        self.app_secret = (app_secret if app_secret is not None else _cfg("LARK_APP_SECRET")).strip()
        self.base_url = (base_url or api_base()).rstrip("/")
        self._tenant_token: str = ""
        self._token_expires_at: float = 0.0

    def get_tenant_access_token(self) -> str:
        now = time.time()
        if self._tenant_token and now < self._token_expires_at - 60:
            return self._tenant_token
        cache_key = _token_cache_key(self.base_url, self.app_id)
        if self.app_id:
            cached = cache.get(cache_key)
            if isinstance(cached, str) and cached:
                self._tenant_token = cached
                self._token_expires_at = now + 300
                return cached
        if not self.app_id or not self.app_secret:
            raise RuntimeError("LARK_APP_ID and LARK_APP_SECRET must be configured")
        url = f"{self.base_url}/open-apis/auth/v3/tenant_access_token/internal"
        resp = _http_json(
            "POST",
            url,
            body={"app_id": self.app_id, "app_secret": self.app_secret},
        )
        token = str(resp.get("tenant_access_token") or "").strip()
        if not token:
            raise RuntimeError("Lark auth response missing tenant_access_token")
        expire = int(resp.get("expire") or 7200)
        ttl = max(60, expire - 300)
        self._tenant_token = token
        self._token_expires_at = now + ttl
        cache.set(cache_key, token, timeout=ttl)
        return token

    def _auth_headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.get_tenant_access_token()}"}

    def send_group_message(self, chat_id: str, text: str) -> dict:
        url = f"{self.base_url}/open-apis/im/v1/messages?receive_id_type=chat_id"
        return _http_json(
            "POST",
            url,
            body={
                "receive_id": chat_id,
                "msg_type": "text",
                "content": json.dumps({"text": text}),
            },
            headers=self._auth_headers(),
        )

    def list_chats(self, page_size: int = 20, page_token: str | None = None) -> dict:
        params = {"page_size": str(max(1, min(int(page_size), 100)))}
        if page_token:
            params["page_token"] = page_token
        url = f"{self.base_url}/open-apis/im/v1/chats?{urllib.parse.urlencode(params)}"
        return _http_json("GET", url, headers=self._auth_headers())

    def list_messages(self, chat_id: str, page_size: int = DEFAULT_SYNC_PAGE_SIZE,
                      start_time: str | None = None,
                      page_token: str | None = None) -> dict:
        params = {
            "container_id_type": "chat",
            "container_id": chat_id,
            "page_size": str(max(1, min(int(page_size), 50))),
            "sort_type": "ByCreateTimeAsc",
        }
        if start_time:
            params["start_time"] = str(start_time)
        if page_token:
            params["page_token"] = page_token
        url = f"{self.base_url}/open-apis/im/v1/messages?{urllib.parse.urlencode(params)}"
        return _http_json("GET", url, headers=self._auth_headers())

    def list_chat_members(self, chat_id: str, page_size: int = 50) -> dict:
        params = {
            "member_id_type": "open_id",
            "page_size": str(max(1, min(int(page_size), 100))),
        }
        url = f"{self.base_url}/open-apis/im/v1/chats/{urllib.parse.quote(chat_id, safe='')}/members?{urllib.parse.urlencode(params)}"
        return _http_json("GET", url, headers=self._auth_headers())


def _extract_text(item: dict) -> str:
    body = item.get("body") or {}
    raw_content = body.get("content")
    if isinstance(raw_content, str):
        try:
            parsed = json.loads(raw_content)
            if isinstance(parsed, dict) and "text" in parsed:
                return str(parsed["text"])
        except ValueError:
            pass
        return raw_content
    if isinstance(raw_content, dict):
        return str(raw_content.get("text") or "")
    return ""


def _parse_lark_timestamp(raw_ms) -> datetime:
    try:
        ms = int(raw_ms)
        return datetime.fromtimestamp(ms / 1000.0, tz=dt_timezone.utc)
    except (TypeError, ValueError, OSError):
        return datetime.now(tz=dt_timezone.utc)


def staff_display_name(user) -> str:
    full = f"{getattr(user, 'first_name', '')} {getattr(user, 'last_name', '')}".strip()
    if full:
        return full
    mapping = LarkUserMapping.objects.filter(user=user).first()
    if mapping and mapping.display_name:
        return mapping.display_name
    return getattr(user, "username", str(user))


def _resolve_start_time(chat_id: str) -> str | None:
    cached_cursor = cache.get(_cursor_key(chat_id))
    if cached_cursor:
        return str(int(cached_cursor))
    latest = (
        ChatMessage.objects.filter(chat_id=chat_id)
        .order_by("-created_at")
        .values_list("created_at", flat=True)
        .first()
    )
    if latest is None:
        return None
    return str(max(0, int(latest.timestamp()) - CURSOR_OVERLAP_SECONDS))


def sync_incoming_messages(chat_id: str | None = None, client: LarkClient | None = None,
                           page_size: int | None = None, on_new_message=None,
                           respect_cooldown: bool = False) -> list[ChatMessage] | None:
    """Poll group messages from Lark with incremental cursor and optional cooldown.

    Returns the list of newly stored ``ChatMessage`` rows, or ``None`` when
    skipped due to cooldown or active rate-limit backoff.
    """
    target_chat = (chat_id or configured_chat_id()).strip()
    if not target_chat:
        raise RuntimeError("LARK_CHAT_ID is not configured")

    now = time.time()
    backoff_until = cache.get(_backoff_key(target_chat))
    if backoff_until and backoff_until > now:
        return None

    min_interval = sync_min_interval_seconds()
    if respect_cooldown and min_interval > 0:
        last_ts = cache.get(_last_sync_key(target_chat))
        if last_ts and (now - last_ts) < min_interval:
            return None

    lark = client or LarkClient()
    start_time = _resolve_start_time(target_chat)
    effective_page_size = page_size if page_size is not None else sync_page_size()
    try:
        resp = lark.list_messages(target_chat, page_size=effective_page_size, start_time=start_time)
    except LarkRateLimitError:
        wait = backoff_seconds()
        cache.set(_backoff_key(target_chat), now + wait, timeout=wait)
        return None

    # Record successful sync timestamp to throttle concurrent/rapid polls.
    cache.set(_last_sync_key(target_chat), now, timeout=max(60, min_interval * 2))

    items = (resp.get("data") or {}).get("items") or []
    mappings = {
        m.lark_open_id: m
        for m in LarkUserMapping.objects.select_related("user").all()
    }
    created: list[ChatMessage] = []
    newest_ts: int | None = None
    for item in items:
        msg_id = str(item.get("message_id") or "").strip()
        if not msg_id:
            continue
        msg_dt = _parse_lark_timestamp(item.get("create_time"))
        msg_sec = int(msg_dt.timestamp())
        if newest_ts is None or msg_sec > newest_ts:
            newest_ts = msg_sec
        if ChatMessage.objects.filter(lark_message_id=msg_id).exists():
            continue
        sender = item.get("sender") or {}
        if sender.get("sender_type") == "app":
            continue
        open_id = str(sender.get("id") or "").strip()
        mapping = mappings.get(open_id)
        sender_user = mapping.user if mapping else None
        if mapping and mapping.display_name:
            sender_name = mapping.display_name
        elif sender_user is not None:
            sender_name = staff_display_name(sender_user)
        else:
            sender_name = open_id or "Unknown"

        text = _extract_text(item).strip()
        if not text:
            continue
        msg = ChatMessage.objects.create(
            chat_id=target_chat,
            lark_message_id=msg_id,
            sender_user=sender_user,
            sender_open_id=open_id,
            sender_name=sender_name,
            direction=ChatMessage.DIRECTION_IN,
            text=text,
            created_at=msg_dt,
        )
        created.append(msg)
        if callable(on_new_message):
            on_new_message(msg)

    if newest_ts is not None:
        cache.set(_cursor_key(target_chat), max(0, newest_ts - CURSOR_OVERLAP_SECONDS), timeout=86400)
    return created
