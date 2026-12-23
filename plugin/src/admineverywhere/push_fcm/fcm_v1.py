"""Firebase Cloud Messaging HTTP V1 sender (FCM V1 ONLY).

Reads FCM_SERVICE_ACCOUNT from Django settings or environment (JSON string or
filesystem path outside git). Never commit service account keys into this repo.
No Firestore, Firebase Auth, Analytics, AI Logic, or App Check dependencies.
"""
from __future__ import annotations

import base64
import json
import os
import subprocess
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from django.conf import settings

from .models import DevicePushToken

FCM_SCOPE = "https://www.googleapis.com/auth/firebase.messaging"
OAUTH_TOKEN_URL = "https://oauth2.googleapis.com/token"


def load_service_account() -> dict:
    raw = getattr(settings, "FCM_SERVICE_ACCOUNT", None)
    if not raw:
        raw = os.environ.get("FCM_SERVICE_ACCOUNT", "")
    if isinstance(raw, dict):
        return raw
    text = str(raw or "").strip()
    if not text:
        raise RuntimeError("FCM_SERVICE_ACCOUNT is not configured")
    if text.startswith("{"):
        return json.loads(text)
    p = Path(text)
    if not p.is_file():
        raise RuntimeError(f"FCM_SERVICE_ACCOUNT file not found: {p}")
    return json.loads(p.read_text(encoding="utf-8"))


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _sign_rs256(unsigned: bytes, private_key_pem: str) -> bytes:
    try:
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import padding

        key = serialization.load_pem_private_key(private_key_pem.encode("utf-8"), password=None)
        return key.sign(unsigned, padding.PKCS1v15(), hashes.SHA256())
    except ImportError:
        with tempfile.NamedTemporaryFile("w", delete=False) as tf:
            tf.write(private_key_pem)
            key_path = tf.name
        try:
            return subprocess.check_output(
                ["openssl", "dgst", "-sha256", "-sign", key_path],
                input=unsigned,
            )
        finally:
            os.unlink(key_path)


def mint_access_token(service_account: dict) -> str:
    client_email = str(service_account.get("client_email") or "").strip()
    private_key = str(service_account.get("private_key") or "").strip()
    token_uri = str(service_account.get("token_uri") or OAUTH_TOKEN_URL).strip()
    if not client_email or not private_key:
        raise RuntimeError("FCM_SERVICE_ACCOUNT must include client_email and private_key")
    now = int(time.time())
    header = _b64url(json.dumps({"alg": "RS256", "typ": "JWT"}, separators=(",", ":")).encode())
    claims = _b64url(
        json.dumps(
            {
                "iss": client_email,
                "scope": FCM_SCOPE,
                "aud": token_uri,
                "iat": now,
                "exp": now + 3600,
            },
            separators=(",", ":"),
        ).encode()
    )
    unsigned = f"{header}.{claims}".encode("ascii")
    sig = _b64url(_sign_rs256(unsigned, private_key))
    assertion = f"{header}.{claims}.{sig}"
    body = urllib.parse.urlencode(
        {
            "grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
            "assertion": assertion,
        }
    ).encode("utf-8")
    req = urllib.request.Request(
        token_uri,
        data=body,
        method="POST",
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )
    with urllib.request.urlopen(req, timeout=15) as resp:
        data = json.loads(resp.read().decode("utf-8") or "{}")
    access_token = str(data.get("access_token") or "").strip()
    if not access_token:
        raise RuntimeError("OAuth token response missing access_token")
    return access_token


def build_message_payload(device_token: str, title: str, body: str,
                          route: str = "/chat", extra_data: dict | None = None) -> dict:
    data = {"route": route}
    if extra_data:
        for k, v in extra_data.items():
            data[str(k)] = str(v)
    return {
        "message": {
            "token": device_token,
            "notification": {"title": title, "body": body},
            "data": data,
            "android": {"priority": "HIGH"},
        }
    }


def send_fcm_v1(project_id: str, access_token: str, device_token: str,
                title: str, body: str, route: str = "/chat",
                extra_data: dict | None = None) -> dict:
    url = f"https://fcm.googleapis.com/v1/projects/{project_id}/messages:send"
    payload = build_message_payload(device_token, title, body, route=route, extra_data=extra_data)
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        method="POST",
        headers={
            "Authorization": f"Bearer {access_token}",
            "Content-Type": "application/json; charset=utf-8",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return json.loads(resp.read().decode("utf-8") or "{}")
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")
        if exc.code == 404 or "UNREGISTERED" in detail:
            DevicePushToken.objects.filter(token=device_token).update(is_active=False)
        raise RuntimeError(f"FCM V1 HTTP {exc.code}: {detail}") from exc


def notify_users(users, title: str, body: str, route: str = "/chat",
                 extra_data: dict | None = None, sender=None) -> int:
    """Send an FCM V1 push alert to active Android tokens for ``users``."""
    tokens = list(
        DevicePushToken.objects
        .filter(user__in=users, is_active=True)
        .values_list("token", flat=True)
    )
    if not tokens:
        return 0
    if sender is not None:
        sent = 0
        for tok in tokens:
            sender(tok, title, body, route=route, extra_data=extra_data)
            sent += 1
        return sent
    sa = load_service_account()
    project_id = str(sa.get("project_id") or "").strip()
    if not project_id:
        raise RuntimeError("FCM_SERVICE_ACCOUNT missing project_id")
    access_token = mint_access_token(sa)
    sent = 0
    for tok in tokens:
        send_fcm_v1(project_id, access_token, tok, title, body, route=route, extra_data=extra_data)
        sent += 1
    return sent
