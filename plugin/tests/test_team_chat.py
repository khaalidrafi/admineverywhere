"""Tests for the optional admineverywhere.team_chat Lark group bridge."""
from __future__ import annotations

import json
from django.contrib.auth import get_user_model
from django.test import RequestFactory, override_settings
from rest_framework.authtoken.models import Token

from admineverywhere.team_chat import lark_client, views
from admineverywhere.team_chat.models import ChatMessage, LarkUserMapping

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
    def __init__(self, items=None):
        self.items = items or []
        self.sent = []

    def send_group_message(self, chat_id, text):
        self.sent.append((chat_id, text))
        return {"code": 0, "data": {"message_id": f"om_sent_{len(self.sent)}"}}

    def list_messages(self, chat_id, page_size=50, start_time=None, page_token=None):
        return {"code": 0, "data": {"items": self.items, "has_more": False}}


def _make_user(username, *, is_staff=True, first_name="", last_name=""):
    User = get_user_model()
    user, _ = User.objects.get_or_create(
        username=username,
        defaults={"is_staff": is_staff, "first_name": first_name, "last_name": last_name},
    )
    user.is_staff = is_staff
    user.first_name = first_name
    user.last_name = last_name
    user.save()
    token, _ = Token.objects.get_or_create(user=user)
    return user, token.key


def _cleanup():
    ChatMessage.objects.all().delete()
    LarkUserMapping.objects.all().delete()


def test_required_scopes_match_exact_seven():
    assert tuple(lark_client.REQUIRED_SCOPES) == EXPECTED_SCOPES
    assert len(lark_client.REQUIRED_SCOPES) == 7


@override_settings(LARK_CHAT_ID="oc_team_1")
def test_sync_resolves_open_id_dedupes_and_skips_bot():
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
    assert ChatMessage.objects.get(lark_message_id="om_in_1").sender_user_id == staff.pk
    assert ChatMessage.objects.get(lark_message_id="om_in_2").sender_user_id is None
    assert not ChatMessage.objects.filter(lark_message_id="om_bot_1").exists()
    assert lark_client.sync_incoming_messages(chat_id="oc_team_1", client=stub) == []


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
