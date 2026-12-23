"""Lightweight stdlib client for international Lark Custom App (open.larksuite.com).

Uses only tenant_access_token and the 7 base scopes:
  - im:message:send_as_bot
  - im:message:readonly
  - im:message.group_msg
  - im:chat:read
  - im:chat.members:read
  - contact:contact.base:readonly
  - contact:user.base:readonly

No Event URL / Encrypt Key is required for v1 (light polling).
"""
from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone as dt_timezone

from django.conf import settings

from .models import ChatMessage, LarkUserMapping

DEFAULT_API_BASE = "https://open.larksuite.com"

REQUIRED_SCOPES = (
    "im:message:send_as_bot",
    "im:message:readonly",
    "im:message.group_msg",
    "im:chat:read",
    "im:chat.members:read",
    "contact:contact.base:readonly",
    "contact:user.base:readonly",
)


def _cfg(name: str, default: str = "") -> str:
    val = getattr(settings, name, None)
    if val is None or val == "":
        val = os.environ.get(name, default)
    return str(val or "").strip()


def api_base() -> str:
    return _cfg("LARK_BASE_URL", DEFAULT_API_BASE).rstrip("/")


def configured_chat_id() -> str:
    return _cfg("LARK_CHAT_ID", "")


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
        raise RuntimeError(f"Lark API HTTP {exc.code}: {detail}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"Lark API unreachable: {exc.reason}") from exc
    if isinstance(payload, dict) and payload.get("code") not in (None, 0):
        raise RuntimeError(
            f"Lark API error {payload.get('code')}: {payload.get('msg') or 'unknown error'}"
        )
    return payload


class LarkClient:
    """Minimal international Lark REST client with in-memory tenant token cache."""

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
        self._tenant_token = token
        self._token_expires_at = now + expire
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

    def list_messages(self, chat_id: str, page_size: int = 50,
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


def sync_incoming_messages(chat_id: str | None = None, client: LarkClient | None = None,
                           page_size: int = 50, on_new_message=None) -> list[ChatMessage]:
    """Poll group messages from Lark, resolve ou_... -> DB staff user, and persist new rows."""
    target_chat = (chat_id or configured_chat_id()).strip()
    if not target_chat:
        raise RuntimeError("LARK_CHAT_ID is not configured")
    lark = client or LarkClient()
    resp = lark.list_messages(target_chat, page_size=page_size)
    items = (resp.get("data") or {}).get("items") or []

    mappings = {
        m.lark_open_id: m
        for m in LarkUserMapping.objects.select_related("user").all()
    }
    created: list[ChatMessage] = []
    for item in items:
        msg_id = str(item.get("message_id") or "").strip()
        if not msg_id:
            continue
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
            created_at=_parse_lark_timestamp(item.get("create_time")),
        )
        created.append(msg)
        if callable(on_new_message):
            on_new_message(msg)
    return created
