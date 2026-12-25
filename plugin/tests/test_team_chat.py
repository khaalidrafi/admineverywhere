"""Tests for the optional admineverywhere.team_chat Lark group bridge."""
from __future__ import annotations

import json
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import RequestFactory, override_settings
from rest_framework.authtoken.models import Token

from admineverywhere.team_chat import lark_client, views
from admineverywhere.team_chat.models import ChatMessage, LarkUserMapping, TeamChatSettings

EXPECTED_SCOPES = (
    "im:message:send_as_bot",
    "im:message:readonly",
    "im:message.group_msg",
    "im:chat:read",
    "im:chat.members:read",
    "contact:contact.base:readonly",
    "contact:user.base:readonly",
)


class _StubLarkClient:
    def __init__(self, items=None, chats=None, fail_rate_limit=False):
        self.items = items or []
        self.chats = chats or []
        self.fail_rate_limit = fail_rate_limit
        self.sent = []
        self.list_calls = []

    def send_group_message(self, chat_id, text):
        if self.fail_rate_limit:
            raise lark_client.LarkRateLimitError("rate limited")
        self.sent.append((chat_id, text))
        return {"code": 0, "data": {"message_id": f"om_sent_{len(self.sent)}"}}

    def list_chats(self, page_size=20, page_token=None):
        if self.fail_rate_limit:
            raise lark_client.LarkRateLimitError("rate limited")
        return {"code": 0, "data": {"items": self.chats, "has_more": False}}

    def list_messages(self, chat_id, page_size=20, start_time=None, page_token=None):
        self.list_calls.append({"chat_id": chat_id, "page_size": page_size, "start_time": start_time})
        if self.fail_rate_limit:
            raise lark_client.LarkRateLimitError("rate limited")
        return {"code": 0, "data": {"items": self.items, "has_more": False}}


def _make_user(username, *, is_staff=True, is_superuser=False, first_name="", last_name=""):
    User = get_user_model()
    user, _ = User.objects.get_or_create(
        username=username,
        defaults={
            "is_staff": is_staff,
            "is_superuser": is_superuser,
            "first_name": first_name,
            "last_name": last_name,
        },
    )
    user.is_staff = is_staff
    user.is_superuser = is_superuser
    user.first_name = first_name
    user.last_name = last_name
    user.save()
    token, _ = Token.objects.get_or_create(user=user)
    return user, token.key


def _cleanup():
    cache.clear()
    ChatMessage.objects.all().delete()
    LarkUserMapping.objects.all().delete()
    TeamChatSettings.objects.all().delete()


def test_required_scopes_match_exact_seven():
    assert tuple(lark_client.REQUIRED_SCOPES) == EXPECTED_SCOPES
    assert len(lark_client.REQUIRED_SCOPES) == 7


def test_tenant_access_token_is_shared_via_django_cache(monkeypatch):
    _cleanup()
    calls = []

    def fake_http_json(method, url, body=None, headers=None, timeout=15):
        calls.append(url)
        return {"code": 0, "tenant_access_token": "t-cached-123", "expire": 7200}

    monkeypatch.setattr(lark_client, "_http_json", fake_http_json)
    c1 = lark_client.LarkClient(app_id="cli_a", app_secret="sec_a")
    c2 = lark_client.LarkClient(app_id="cli_a", app_secret="sec_a")
    assert c1.get_tenant_access_token() == "t-cached-123"
    assert c2.get_tenant_access_token() == "t-cached-123"
    assert len(calls) == 1


@override_settings(LARK_CHAT_ID="oc_team_1", LARK_SYNC_MIN_INTERVAL_SECONDS=60, LARK_SYNC_PAGE_SIZE=20)
def test_sync_resolves_open_id_dedupes_skips_bot_and_tracks_cursor():
    _cleanup()
    staff, _ = _make_user("alice_tc", first_name="Alice", last_name="Ng")
    LarkUserMapping.objects.create(user=staff, lark_open_id="ou_alice123", display_name="Alice Ng")
    stub = _StubLarkClient(
        items=[
            {"message_id": "om_in_1", "create_time": "1700000000000", "sender": {"sender_type": "user", "id": "ou_alice123"}, "body": {"content": json.dumps({"text": "Hello from Lark"})}},
            {"message_id": "om_bot_1", "create_time": "1700000001000", "sender": {"sender_type": "app", "id": "cli_bot"}, "body": {"content": json.dumps({"text": "Echo from bot"})}},
            {"message_id": "om_in_2", "create_time": "1700000002000", "sender": {"sender_type": "user", "id": "ou_unmapped"}, "body": {"content": json.dumps({"text": "Unmapped colleague"})}},
        ]
    )
    notified = []
    created = lark_client.sync_incoming_messages(chat_id="oc_team_1", client=stub, on_new_message=notified.append)
    assert len(created) == 2
    assert len(notified) == 2
    assert stub.list_calls[0]["page_size"] == 20
    assert stub.list_calls[0]["start_time"] is None
    assert ChatMessage.objects.get(lark_message_id="om_in_1").sender_user_id == staff.pk
    assert ChatMessage.objects.get(lark_message_id="om_in_2").sender_user_id is None
    assert not ChatMessage.objects.filter(lark_message_id="om_bot_1").exists()

    # Second sync uses incremental start_time cursor (with 5s overlap)
    assert lark_client.sync_incoming_messages(chat_id="oc_team_1", client=stub) == []
    assert stub.list_calls[1]["start_time"] == str(1700000002 - lark_client.CURSOR_OVERLAP_SECONDS)


@override_settings(LARK_CHAT_ID="oc_team_cd", LARK_SYNC_MIN_INTERVAL_SECONDS=120)
def test_messages_view_sync_cooldown_and_rate_limit_backoff():
    _cleanup()
    _, token = _make_user("dana_tc")
    stub = _StubLarkClient(
        items=[
            {"message_id": "om_cd_1", "create_time": "1700000010000", "sender": {"sender_type": "user", "id": "ou_x"}, "body": {"content": json.dumps({"text": "Once"})}},
        ]
    )
    rf = RequestFactory()
    r1 = views.messages_view(rf.get("/chat/messages/?sync=1", HTTP_AUTHORIZATION=f"Token {token}"), lark_factory=lambda: stub)
    b1 = json.loads(r1.content)
    assert r1.status_code == 200 and b1["synced"] is True and len(stub.list_calls) == 1
    assert b1["next_poll_after_seconds"] > 0

    # Within cooldown: serves DB messages without hitting Lark again
    r2 = views.messages_view(rf.get("/chat/messages/?sync=1", HTTP_AUTHORIZATION=f"Token {token}"), lark_factory=lambda: stub)
    b2 = json.loads(r2.content)
    assert r2.status_code == 200 and b2["synced"] is False and len(stub.list_calls) == 1
    assert len(b2["results"]) == 1

    # Rate limit triggers backoff cleanly without 502 spam
    cache.clear()
    rl_stub = _StubLarkClient(fail_rate_limit=True)
    r3 = views.messages_view(rf.get("/chat/messages/?sync=1", HTTP_AUTHORIZATION=f"Token {token}"), lark_factory=lambda: rl_stub)
    b3 = json.loads(r3.content)
    assert r3.status_code == 200 and b3["synced"] is False and len(rl_stub.list_calls) == 1
    # Next poll during backoff skips upstream completely
    r4 = views.messages_view(rf.get("/chat/messages/?sync=1", HTTP_AUTHORIZATION=f"Token {token}"), lark_factory=lambda: rl_stub)
    assert r4.status_code == 200 and json.loads(r4.content)["synced"] is False and len(rl_stub.list_calls) == 1


@override_settings(LARK_CHAT_ID="oc_team_2")
def test_messages_view_post_attaches_staff_name_and_lists():
    _cleanup()
    staff, token = _make_user("bob_tc", first_name="Bob", last_name="Lee")
    stub = _StubLarkClient()
    rf = RequestFactory()
    resp = views.messages_view(
        rf.post("/chat/messages/", data=json.dumps({"text": "Ready"}), content_type="application/json", HTTP_AUTHORIZATION=f"Token {token}"),
        lark_factory=lambda: stub,
    )
    assert resp.status_code == 201
    assert stub.sent == [("oc_team_2", "Bob Lee: Ready")]
    rows = json.loads(views.messages_view(rf.get("/chat/messages/", HTTP_AUTHORIZATION=f"Token {token}"), lark_factory=lambda: stub).content)["results"]
    assert len(rows) == 1 and rows[0]["sender_user_id"] == staff.pk


@override_settings(LARK_CHAT_ID="oc_team_3")
def test_messages_view_rejects_unauth_and_non_staff():
    _cleanup()
    _, non_staff_token = _make_user("guest_tc", is_staff=False)
    rf = RequestFactory()
    assert views.messages_view(rf.get("/chat/messages/")).status_code == 401
    assert views.messages_view(rf.get("/chat/messages/", HTTP_AUTHORIZATION=f"Token {non_staff_token}")).status_code == 403


def test_mapping_view_validates_open_id_prefix():
    _cleanup()
    staff, token = _make_user("carol_tc")
    rf = RequestFactory()
    assert views.mapping_view(rf.put("/chat/mapping/", data=json.dumps({"lark_open_id": "invalid_id"}), content_type="application/json", HTTP_AUTHORIZATION=f"Token {token}")).status_code == 400
    ok = views.mapping_view(rf.put("/chat/mapping/", data=json.dumps({"lark_open_id": "ou_carol999", "display_name": "Carol"}), content_type="application/json", HTTP_AUTHORIZATION=f"Token {token}"))
    assert ok.status_code == 200
    assert json.loads(ok.content)["user_id"] == staff.pk


@override_settings(LARK_CHAT_ID="oc_env_default")
def test_configured_chat_id_prefers_db_and_falls_back_to_env():
    _cleanup()
    assert lark_client.configured_chat_id() == "oc_env_default"
    assert lark_client.configured_chat_source() == "env"

    TeamChatSettings.objects.create(pk=1, lark_chat_id="oc_db_override")
    assert lark_client.configured_chat_id() == "oc_db_override"
    assert lark_client.configured_chat_source() == "database"

    TeamChatSettings.objects.filter(pk=1).update(lark_chat_id="")
    assert lark_client.configured_chat_id() == "oc_env_default"
    assert lark_client.configured_chat_source() == "env"


@override_settings(LARK_CHAT_ID="oc_env_fallback")
def test_settings_view_auth_and_validation():
    _cleanup()
    _, staff_token = _make_user("staff_s", is_staff=True, is_superuser=False)
    _, super_token = _make_user("super_s", is_staff=True, is_superuser=True)
    rf = RequestFactory()
    stub = _StubLarkClient(chats=[{"chat_id": "oc_ops_1", "name": "Ops"}])

    assert views.settings_view(rf.get("/chat/settings/")).status_code == 401
    staff_get = views.settings_view(rf.get("/chat/settings/", HTTP_AUTHORIZATION=f"Token {staff_token}"))
    assert staff_get.status_code == 200
    assert json.loads(staff_get.content)["can_edit"] is False

    assert views.settings_view(rf.get("/chat/settings/?list_chats=1", HTTP_AUTHORIZATION=f"Token {staff_token}"), lark_factory=lambda: stub).status_code == 403
    assert views.settings_view(rf.put("/chat/settings/", data=json.dumps({"lark_chat_id": "oc_x"}), content_type="application/json", HTTP_AUTHORIZATION=f"Token {staff_token}")).status_code == 403

    super_list = views.settings_view(rf.get("/chat/settings/?list_chats=1", HTTP_AUTHORIZATION=f"Token {super_token}"), lark_factory=lambda: stub)
    assert super_list.status_code == 200
    assert json.loads(super_list.content)["chats"] == [{"chat_id": "oc_ops_1", "name": "Ops"}]

    assert views.settings_view(rf.put("/chat/settings/", data=json.dumps({"lark_chat_id": "bad_id"}), content_type="application/json", HTTP_AUTHORIZATION=f"Token {super_token}")).status_code == 400
    assert views.settings_view(rf.put("/chat/settings/", data=json.dumps({"lark_chat_id": "oc_bad space"}), content_type="application/json", HTTP_AUTHORIZATION=f"Token {super_token}")).status_code == 400


@override_settings(LARK_CHAT_ID="oc_initial")
def test_settings_view_updates_messages_view_target_chat():
    _cleanup()
    _, super_token = _make_user("super_msg", is_staff=True, is_superuser=True, first_name="Sam", last_name="Bo")
    stub = _StubLarkClient()
    rf = RequestFactory()

    put = views.settings_view(
        rf.put("/chat/settings/", data=json.dumps({"lark_chat_id": "oc_chosen_group"}), content_type="application/json", HTTP_AUTHORIZATION=f"Token {super_token}")
    )
    assert put.status_code == 200
    assert json.loads(put.content)["lark_chat_id"] == "oc_chosen_group"
    assert json.loads(put.content)["source"] == "database"

    post = views.messages_view(
        rf.post("/chat/messages/", data=json.dumps({"text": "Hi"}), content_type="application/json", HTTP_AUTHORIZATION=f"Token {super_token}"),
        lark_factory=lambda: stub,
    )
    assert post.status_code == 201
    assert stub.sent == [("oc_chosen_group", "Sam Bo: Hi")]

    clear = views.settings_view(
        rf.put("/chat/settings/", data=json.dumps({"lark_chat_id": ""}), content_type="application/json", HTTP_AUTHORIZATION=f"Token {super_token}")
    )
    assert clear.status_code == 200
    assert json.loads(clear.content)["lark_chat_id"] == "oc_initial"
    assert json.loads(clear.content)["source"] == "env"
