"""Tests for the optional admineverywhere.push_fcm FCM V1-only module."""
from __future__ import annotations

import io
import json
import urllib.error
import pytest
from django.contrib.auth import get_user_model
from django.test import RequestFactory, override_settings
from rest_framework.authtoken.models import Token

from admineverywhere.push_fcm import fcm_v1, views
from admineverywhere.push_fcm.models import DevicePushToken


def _make_user(username, *, is_staff=True):
    User = get_user_model()
    user, _ = User.objects.get_or_create(username=username, defaults={"is_staff": is_staff})
    user.is_staff = is_staff
    user.save()
    token, _ = Token.objects.get_or_create(user=user)
    return user, token.key


def test_register_and_unregister_device_token():
    DevicePushToken.objects.all().delete()
    user, auth_token = _make_user("push_staff")
    rf = RequestFactory()
    assert views.register_token_view(rf.post("/push/register/", data="{}", content_type="application/json")).status_code == 401
    reg = views.register_token_view(rf.post("/push/register/", data=json.dumps({"token": "fcm-tok-123", "platform": "android"}), content_type="application/json", HTTP_AUTHORIZATION=f"Token {auth_token}"))
    assert reg.status_code == 201
    unreg = views.unregister_token_view(rf.post("/push/unregister/", data=json.dumps({"token": "fcm-tok-123"}), content_type="application/json", HTTP_AUTHORIZATION=f"Token {auth_token}"))
    assert unreg.status_code == 200 and json.loads(unreg.content)["deactivated"] == 1
    assert DevicePushToken.objects.get(token="fcm-tok-123").is_active is False


def test_build_message_payload_sets_chat_route():
    msg = fcm_v1.build_message_payload("dev-1", "New team message", "Alice: Ready", route="/chat", extra_data={"type": "chat"})["message"]
    assert msg["token"] == "dev-1" and msg["data"]["route"] == "/chat" and msg["data"]["type"] == "chat"


@override_settings(FCM_SERVICE_ACCOUNT="")
def test_missing_service_account_raises(monkeypatch):
    monkeypatch.delenv("FCM_SERVICE_ACCOUNT", raising=False)
    with pytest.raises(RuntimeError, match="FCM_SERVICE_ACCOUNT"):
        fcm_v1.load_service_account()


def test_send_fcm_v1_deactivates_unregistered_token(monkeypatch):
    DevicePushToken.objects.all().delete()
    user, _ = _make_user("push_dead")
    row = DevicePushToken.objects.create(user=user, token="dead-tok", is_active=True)

    def fake_urlopen(req, timeout=15):
        err_body = json.dumps({"error": {"status": "UNREGISTERED", "message": "gone"}}).encode()
        raise urllib.error.HTTPError(req.full_url, 404, "Not Found", {}, io.BytesIO(err_body))

    monkeypatch.setattr(fcm_v1.urllib.request, "urlopen", fake_urlopen)
    with pytest.raises(RuntimeError, match="UNREGISTERED"):
        fcm_v1.send_fcm_v1("proj-test", "access-test", "dead-tok", "Ping", "Hello")
    row.refresh_from_db()
    assert row.is_active is False


def test_notify_users_uses_sender():
    DevicePushToken.objects.all().delete()
    user, _ = _make_user("push_ok")
    DevicePushToken.objects.create(user=user, token="live-tok", is_active=True)
    calls = []
    sent = fcm_v1.notify_users([user], "Team Chat", "Hi", route="/chat", extra_data={"type": "chat"}, sender=lambda *a, **kw: calls.append((a, kw)))
    assert sent == 1 and len(calls) == 1
