"""Tests for the optional admineverywhere.mcp_oauth Django app.

Covers reused OAuth 2.1 + PKCE S256 flows (item A), security fixes
D1-D8 and D10, and Claude + Gemini dual-app requirements (F1-F8).
"""
import base64
import hashlib
import json
import os
import time
from datetime import timedelta
from io import StringIO
from unittest import mock
from urllib.parse import parse_qs, urlparse

import pytest
from django.contrib.auth import get_user_model
from django.core.exceptions import ImproperlyConfigured
from django.core.management import call_command
from django.test import Client, override_settings
from django.utils import timezone

from admineverywhere.mcp_oauth import config, ratelimit
from admineverywhere.mcp_oauth.models import (
    McpOAuthClient,
    McpOAuthCode,
    McpOAuthRateLimit,
    McpOAuthToken,
)

GEMINI_CB = "https://gemini.google.com/oauth/callback"
GEMINI_CB_ALT = "https://gemini.google.com/callback"
CLAUDE_CB = "https://claude.ai/api/mcp/auth_callback"
LOOPBACK_CB = "http://127.0.0.1:53280/callback"
LOCALHOST_CB = "http://localhost:41234/callback"
PUBLIC_URL = "https://admin.example.com"
RESOURCE_URL = "https://admin.example.com/mcp"

AGENT_ENV = {
    "AGENT_TOKEN_GEMINI": "gem-agent-tok-123",
    "AGENT_TOKEN_CLAUDE": "cla-agent-tok-456",
}


def _pkce_pair(verifier="v" * 64):
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return verifier, challenge


def _oauth_settings(**extra):
    base_settings = {
        "DEBUG": False,
        "ALLOWED_HOSTS": ["testserver", "admin.example.com"],
        "ROOT_URLCONF": "admineverywhere.mcp_oauth.urls",
        "MCP_PUBLIC_URL": PUBLIC_URL,
        "MCP_OAUTH_ALLOWED_ORIGINS": ["https://claude.ai", "https://gemini.google.com"],
        "MCP_OAUTH_AGENT_TOKEN_MAP": {
            "gemini.google.com": "AGENT_TOKEN_GEMINI",
            "oauth.googleapis.com": "AGENT_TOKEN_GEMINI",
            "oauth-redirect.googleusercontent.com": "AGENT_TOKEN_GEMINI",
            "vertexaisearch.cloud.google.com": "AGENT_TOKEN_GEMINI",
            "cloud.google.com": "AGENT_TOKEN_GEMINI",
            "claude.ai": "AGENT_TOKEN_CLAUDE",
        },
        "MCP_OAUTH_ALLOW_LOOPBACK_CALLBACKS": False,
    }
    base_settings.update(extra)
    return base_settings


@pytest.fixture
def users():
    User = get_user_model()
    staff = User.objects.create_user(
        username="mcp-staff", password="staff-password-1", is_staff=True
    )
    nonstaff = User.objects.create_user(
        username="mcp-viewer", password="viewer-password-1", is_staff=False
    )
    super_user = User.objects.create_superuser(
        username="mcp-super", email="super@example.com", password="super-password-1"
    )
    return {"staff": staff, "nonstaff": nonstaff, "super": super_user}


@pytest.fixture(autouse=True)
def _clean_oauth_state():
    McpOAuthCode.objects.all().delete()
    McpOAuthToken.objects.all().delete()
    McpOAuthClient.objects.all().delete()
    McpOAuthRateLimit.objects.all().delete()
    get_user_model().objects.filter(username__startswith="mcp-").delete()


def _register(client, redirect_uris, name="Test Connector", auth_method="none"):
    return client.post(
        "/oauth/register",
        data=json.dumps({
            "client_name": name,
            "redirect_uris": redirect_uris,
            "token_endpoint_auth_method": auth_method,
        }),
        content_type="application/json",
    )


def _authorize_and_exchange(client, client_id, redirect_uri, username, password,
                            resource=RESOURCE_URL, client_secret=None, use_pkce=True,
                            auth_header=None, form_encoded=True):
    verifier, challenge = _pkce_pair()
    params = {
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "state": "st-abc",
        "scope": "mcp",
        "resource": resource,
    }
    if use_pkce:
        params["code_challenge"] = challenge
        params["code_challenge_method"] = "S256"
    resp = client.post("/oauth/authorize", {
        **params,
        "username": username,
        "password": password,
        "decision": "approve",
    })
    assert resp.status_code == 302, resp.content
    qs = parse_qs(urlparse(resp["Location"]).query)
    code = qs["code"][0]
    body = {
        "grant_type": "authorization_code",
        "redirect_uri": redirect_uri,
        "code": code,
        "resource": resource,
    }
    if not auth_header:
        body["client_id"] = client_id
    if client_secret and not auth_header:
        body["client_secret"] = client_secret
    if use_pkce:
        body["code_verifier"] = verifier
    kwargs = {}
    if auth_header:
        kwargs["HTTP_AUTHORIZATION"] = auth_header
    if form_encoded:
        tok_resp = client.post("/oauth/token", body, **kwargs)
    else:
        tok_resp = client.post(
            "/oauth/token", data=json.dumps(body), content_type="application/json", **kwargs
        )
    return tok_resp, code, verifier


def test_discovery_metadata_exact_resource_no_trailing_slash_and_single_as():
    c = Client()
    with override_settings(**_oauth_settings()):
        for path in (
            "/.well-known/oauth-protected-resource",
            "/.well-known/oauth-protected-resource/mcp",
        ):
            t0 = time.monotonic()
            res = c.get(path)
            elapsed = time.monotonic() - t0
            assert elapsed < 10.0  # F7
            assert res.status_code == 200
            data = res.json()
            assert data["resource"] == "https://admin.example.com/mcp"  # F4: no trailing slash
            assert not data["resource"].endswith("/")
            assert data["authorization_servers"] == ["https://admin.example.com"]  # F5: exactly one
            assert len(data["authorization_servers"]) == 1

        as_res = c.get("/.well-known/oauth-authorization-server")
        assert as_res.status_code == 200
        as_data = as_res.json()
        assert as_data["issuer"] == "https://admin.example.com"
        assert as_data["code_challenge_methods_supported"] == ["S256"]
        assert "none" in as_data["token_endpoint_auth_methods_supported"]
        assert "client_secret_post" in as_data["token_endpoint_auth_methods_supported"]
        assert "client_secret_basic" in as_data["token_endpoint_auth_methods_supported"]
        assert "offline_access" in as_data["scopes_supported"]


def test_public_base_url_required_in_production():
    c = Client()
    with override_settings(DEBUG=False, ALLOWED_HOSTS=["testserver"], MCP_PUBLIC_URL="",
                           ROOT_URLCONF="admineverywhere.mcp_oauth.urls"):
        with pytest.raises(ImproperlyConfigured):
            with mock.patch.dict(os.environ, {"MCP_PUBLIC_URL": ""}, clear=False):
                c.get("/.well-known/oauth-protected-resource")


def test_d1_f2_consent_csp_allows_self_and_validated_callback_origin(users):
    c = Client()
    with override_settings(**_oauth_settings()), mock.patch.dict(os.environ, AGENT_ENV):
        for cb, expected_origin in (
            (GEMINI_CB, "https://gemini.google.com"),
            (CLAUDE_CB, "https://claude.ai"),
        ):
            reg = _register(c, [cb], name="Connector")
            assert reg.status_code == 201
            cid = reg.json()["client_id"]
            _, challenge = _pkce_pair()
            page = c.get("/oauth/authorize", {
                "client_id": cid,
                "redirect_uri": cb,
                "response_type": "code",
                "code_challenge": challenge,
                "code_challenge_method": "S256",
                "resource": RESOURCE_URL,
            })
            assert page.status_code == 200
            csp = page["Content-Security-Policy"]
            assert f"form-action 'self' {expected_origin}" in csp
            assert "DENY" in page["X-Frame-Options"]
            # D2: callback host shown and self-registered name marked unverified
            host = urlparse(cb).netloc
            assert host.encode() in page.content
            assert b"unverified" in page.content.lower()


def test_d2_f1_callback_allowlist_and_loopback_disabled_by_default():
    c = Client()
    with override_settings(**_oauth_settings()):
        assert _register(c, [GEMINI_CB]).status_code == 201
        assert _register(c, [CLAUDE_CB]).status_code == 201
        # Arbitrary https callback rejected (D2)
        assert _register(c, ["https://evil.example.com/callback"]).status_code == 400
        # Wrong path on claude.ai rejected (F1: exact path only)
        assert _register(c, ["https://claude.ai/other/path"]).status_code == 400
        # Loopback callbacks rejected when option is off (default)
        assert _register(c, [LOOPBACK_CB]).status_code == 400
        assert _register(c, [LOCALHOST_CB]).status_code == 400

    # When explicitly enabled, loopback /callback on any port is allowed
    with override_settings(**_oauth_settings(MCP_OAUTH_ALLOW_LOOPBACK_CALLBACKS=True)):
        assert _register(c, [LOOPBACK_CB]).status_code == 201
        assert _register(c, [LOCALHOST_CB]).status_code == 201
        # Non-/callback path still rejected
        assert _register(c, ["http://127.0.0.1:53280/evil"]).status_code == 400


def test_d3_create_client_command_and_env_option_enforce_allowlist(users):
    with override_settings(**_oauth_settings()):
        with pytest.raises(Exception, match="allowlist|not allowed"):
            call_command(
                "create_mcp_oauth_client",
                "--name", "Bad Client",
                "--redirect-uri", "https://attacker.example.com/cb",
                stdout=StringIO(),
            )
        out = StringIO()
        call_command(
            "create_mcp_oauth_client",
            "--name", "Gemini Connector",
            "--redirect-uri", GEMINI_CB,
            "--auth-method", "client_secret_basic",
            stdout=out,
        )
        lines = dict(line.split("=", 1) for line in out.getvalue().strip().splitlines())
        cid = lines["client_id"]
        csecret = lines["client_secret"]
        assert McpOAuthClient.objects.get(client_id=cid).is_verified_name is True

        c = Client()
        basic = base64.b64encode(f"{cid}:{csecret}".encode()).decode("ascii")
        with mock.patch.dict(os.environ, AGENT_ENV):
            tok_resp, _, _ = _authorize_and_exchange(
                c, cid, GEMINI_CB, "mcp-staff", "staff-password-1",
                auth_header=f"Basic {basic}", use_pkce=False,
            )
        assert tok_resp.status_code == 200
        assert tok_resp.json()["access_token"].startswith("aemcp_at_")

        # Env client with disallowed redirect URI is rejected
        bad_env = {
            **AGENT_ENV,
            "MCP_OAUTH_CLIENT_ID": "env-bad",
            "MCP_OAUTH_CLIENT_SECRET": "env-secret",
            "MCP_OAUTH_REDIRECT_URIS": "https://evil.example.com/cb",
        }
        with mock.patch.dict(os.environ, bad_env):
            r = c.get("/oauth/authorize", {
                "client_id": "env-bad",
                "redirect_uri": "https://evil.example.com/cb",
                "response_type": "code",
            })
            assert r.status_code == 400

        # Env client with valid redirect URI works
        good_env = {
            **AGENT_ENV,
            "MCP_OAUTH_CLIENT_ID": "env-good",
            "MCP_OAUTH_CLIENT_SECRET": "env-secret",
            "MCP_OAUTH_REDIRECT_URIS": GEMINI_CB_ALT,
        }
        with mock.patch.dict(os.environ, good_env):
            tok_resp, _, _ = _authorize_and_exchange(
                c, "env-good", GEMINI_CB_ALT, "mcp-staff", "staff-password-1",
                client_secret="env-secret", use_pkce=False,
            )
            assert tok_resp.status_code == 200


def test_d4_f6_register_rate_limit_and_unused_client_cleanup():
    c = Client()
    with override_settings(**_oauth_settings(MCP_OAUTH_REGISTER_RATE_LIMIT=3,
                                             MCP_OAUTH_CLIENT_CLEANUP_DAYS=7)):
        # Create an old unused DCR client
        old = McpOAuthClient.objects.create(
            client_id="aemcp_old_unused",
            client_name="Stale",
            is_verified_name=False,
            redirect_uris=[CLAUDE_CB],
        )
        McpOAuthClient.objects.filter(pk=old.pk).update(
            created_at=timezone.now() - timedelta(days=10)
        )
        # First 3 registrations succeed and clean up old unused client
        assert _register(c, [CLAUDE_CB]).status_code == 201
        assert not McpOAuthClient.objects.filter(client_id="aemcp_old_unused").exists()
        assert _register(c, [CLAUDE_CB]).status_code == 201
        assert _register(c, [CLAUDE_CB]).status_code == 201
        # 4th is rate limited
        r4 = _register(c, [CLAUDE_CB])
        assert r4.status_code == 429


def test_d5_f3_refresh_token_per_client_type_google_vs_claude(users):
    c = Client()
    with override_settings(**_oauth_settings()), mock.patch.dict(os.environ, AGENT_ENV):
        # 1. Google-only client: DO NOT rotate, extend expiry
        reg_g = _register(c, [GEMINI_CB], name="Gemini")
        cid_g = reg_g.json()["client_id"]
        tok_g, _, _ = _authorize_and_exchange(
            c, cid_g, GEMINI_CB, "mcp-staff", "staff-password-1"
        )
        assert tok_g.status_code == 200
        g_data = tok_g.json()
        g_refresh = g_data["refresh_token"]
        row_g = McpOAuthToken.objects.get(client__client_id=cid_g)
        old_exp = row_g.refresh_expires_at
        McpOAuthToken.objects.filter(pk=row_g.pk).update(
            refresh_expires_at=timezone.now() + timedelta(days=1)
        )
        ref_g1 = c.post("/oauth/token", {
            "grant_type": "refresh_token",
            "client_id": cid_g,
            "refresh_token": g_refresh,
        })
        assert ref_g1.status_code == 200
        assert ref_g1.json()["refresh_token"] == g_refresh  # NOT rotated
        row_g.refresh_from_db()
        assert row_g.refresh_expires_at > timezone.now() + timedelta(days=2)  # Extended
        assert row_g.refresh_expires_at <= old_exp + timedelta(seconds=5)
        # Second refresh with same Google token still succeeds
        ref_g2 = c.post("/oauth/token", {
            "grant_type": "refresh_token",
            "client_id": cid_g,
            "refresh_token": g_refresh,
        })
        assert ref_g2.status_code == 200
        assert ref_g2.json()["refresh_token"] == g_refresh

        # 2. Claude public client: rotate on every refresh + retry grace window
        reg_c = _register(c, [CLAUDE_CB], name="Claude", auth_method="none")
        cid_c = reg_c.json()["client_id"]
        tok_c, _, _ = _authorize_and_exchange(
            c, cid_c, CLAUDE_CB, "mcp-staff", "staff-password-1", form_encoded=True
        )
        assert tok_c.status_code == 200
        c_access = tok_c.json()["access_token"]
        c_refresh = tok_c.json()["refresh_token"]

        ref_c1 = c.post("/oauth/token", {
            "grant_type": "refresh_token",
            "client_id": cid_c,
            "refresh_token": c_refresh,
        })
        assert ref_c1.status_code == 200
        new_c_access = ref_c1.json()["access_token"]
        new_c_refresh = ref_c1.json()["refresh_token"]
        assert new_c_access != c_access
        assert new_c_refresh != c_refresh
        # Old access token is immediately dead
        from admineverywhere.mcp_oauth.views import resolve_oauth_access_token
        assert resolve_oauth_access_token(c_access, RESOURCE_URL) is None
        assert resolve_oauth_access_token(new_c_access, RESOURCE_URL) is not None

        # Retry with previous refresh token within grace window succeeds (lost response)
        retry = c.post("/oauth/token", {
            "grant_type": "refresh_token",
            "client_id": cid_c,
            "refresh_token": c_refresh,
        })
        assert retry.status_code == 200
        assert retry.json()["refresh_token"] != c_refresh

        # Invalid refresh token returns invalid_grant
        bad = c.post("/oauth/token", {
            "grant_type": "refresh_token",
            "client_id": cid_c,
            "refresh_token": "aemcp_rt_does_not_exist",
        })
        assert bad.status_code == 400
        assert bad.json()["error"] == "invalid_grant"

        # Expired grace window rejects previous refresh token
        row_c = McpOAuthToken.objects.get(client__client_id=cid_c)
        McpOAuthToken.objects.filter(pk=row_c.pk).update(
            rotated_at=timezone.now() - timedelta(minutes=10)
        )
        # Keep a known prev hash
        prev_raw = "aemcp_rt_old_expired_grace"
        McpOAuthToken.objects.filter(pk=row_c.pk).update(
            previous_refresh_token_hash=hashlib.sha256(prev_raw.encode()).hexdigest()
        )
        late = c.post("/oauth/token", {
            "grant_type": "refresh_token",
            "client_id": cid_c,
            "refresh_token": prev_raw,
        })
        assert late.status_code == 400
        assert late.json()["error"] == "invalid_grant"


def test_d6_tokens_revoked_on_password_change_deactivation_and_staff_loss(users):
    from admineverywhere.mcp_oauth.views import resolve_oauth_access_token
    c = Client()
    staff = users["staff"]
    with override_settings(**_oauth_settings()), mock.patch.dict(os.environ, AGENT_ENV):
        cid = _register(c, [CLAUDE_CB]).json()["client_id"]

        # Password change revokes token
        tok1, _, _ = _authorize_and_exchange(c, cid, CLAUDE_CB, "mcp-staff", "staff-password-1")
        at1 = tok1.json()["access_token"]
        assert resolve_oauth_access_token(at1, RESOURCE_URL) is not None
        staff.set_password("new-staff-password-2")
        staff.save()
        assert resolve_oauth_access_token(at1, RESOURCE_URL) is None

        # Deactivation revokes token
        tok2, _, _ = _authorize_and_exchange(c, cid, CLAUDE_CB, "mcp-staff", "new-staff-password-2")
        at2 = tok2.json()["access_token"]
        assert resolve_oauth_access_token(at2, RESOURCE_URL) is not None
        staff.is_active = False
        staff.save()
        assert resolve_oauth_access_token(at2, RESOURCE_URL) is None
        staff.is_active = True
        staff.save()

        # Loss of staff status revokes token
        tok3, _, _ = _authorize_and_exchange(c, cid, CLAUDE_CB, "mcp-staff", "new-staff-password-2")
        at3 = tok3.json()["access_token"]
        assert resolve_oauth_access_token(at3, RESOURCE_URL) is not None
        staff.is_staff = False
        staff.save()
        assert resolve_oauth_access_token(at3, RESOURCE_URL) is None

        # Staff connection management UI: list and revoke
        staff.is_staff = True
        staff.save()
        tok4, _, _ = _authorize_and_exchange(c, cid, CLAUDE_CB, "mcp-staff", "new-staff-password-2")
        at4 = tok4.json()["access_token"]
        row = McpOAuthToken.objects.filter(revoked_at__isnull=True).first()
        c.force_login(staff)
        listed = c.get("/oauth/connections/")
        assert listed.status_code == 200
        assert b"claude.ai" in listed.content
        rev = c.post(f"/oauth/connections/{row.pk}/revoke/")
        assert rev.status_code in (200, 302)
        assert resolve_oauth_access_token(at4, RESOURCE_URL) is None


def test_d7_shared_atomic_login_rate_limiter_not_cleared_by_success_and_hook(users):
    c = Client()
    with override_settings(**_oauth_settings(MCP_OAUTH_LOGIN_RATE_LIMIT=2)), \
            mock.patch.dict(os.environ, AGENT_ENV):
        cid = _register(c, [CLAUDE_CB]).json()["client_id"]
        _, challenge = _pkce_pair()
        base = {
            "client_id": cid,
            "redirect_uri": CLAUDE_CB,
            "response_type": "code",
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "resource": RESOURCE_URL,
            "username": "mcp-staff",
            "decision": "approve",
        }
        # Attempt 1: bad password
        r1 = c.post("/oauth/authorize", {**base, "password": "wrong"})
        assert r1.status_code == 200
        # Attempt 2: valid login succeeds, but does NOT clear the shared IP/username counter
        r2 = c.post("/oauth/authorize", {**base, "password": "staff-password-1"})
        assert r2.status_code == 302
        # Attempt 3: blocked by shared counter (limit=2)
        r3 = c.post("/oauth/authorize", {**base, "password": "staff-password-1"})
        assert r3.status_code == 200
        assert b"Too many" in r3.content

    # Custom limiter hook respected
    calls = []
    def custom_limiter(bucket, limit, window):
        calls.append((bucket, limit, window))
        return False

    with override_settings(**_oauth_settings(MCP_OAUTH_RATE_LIMITER=custom_limiter)):
        assert ratelimit.allow("test:bucket", 5, 60) is False
        assert calls == [("test:bucket", 5, 60)]


def test_d8_resource_validated_at_authorize_and_token_use(users):
    from admineverywhere.mcp_oauth.views import resolve_oauth_access_token
    c = Client()
    with override_settings(**_oauth_settings()), mock.patch.dict(os.environ, AGENT_ENV):
        cid = _register(c, [CLAUDE_CB]).json()["client_id"]
        _, challenge = _pkce_pair()
        # Wrong resource at authorize rejected
        bad_auth = c.get("/oauth/authorize", {
            "client_id": cid,
            "redirect_uri": CLAUDE_CB,
            "response_type": "code",
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "resource": "https://other.example.com/mcp",
        })
        assert bad_auth.status_code == 302
        assert "invalid_target" in bad_auth["Location"]

        # Valid token rejected when presented for a different resource
        tok, _, _ = _authorize_and_exchange(c, cid, CLAUDE_CB, "mcp-staff", "staff-password-1")
        at = tok.json()["access_token"]
        assert resolve_oauth_access_token(at, RESOURCE_URL) is not None
        assert resolve_oauth_access_token(at, "https://other.example.com/mcp") is None
        assert resolve_oauth_access_token(at, RESOURCE_URL + "/") is None


def test_d10_cors_validates_origin_and_allows_missing_origin():
    c = Client()
    with override_settings(**_oauth_settings()):
        # Missing Origin stays allowed
        no_origin = c.get("/.well-known/oauth-protected-resource")
        assert no_origin.status_code == 200
        assert no_origin.get("Access-Control-Allow-Origin") != "*"

        # Allowed Origin echoed back
        ok_origin = c.get(
            "/.well-known/oauth-protected-resource",
            HTTP_ORIGIN="https://claude.ai",
        )
        assert ok_origin.status_code == 200
        assert ok_origin["Access-Control-Allow-Origin"] == "https://claude.ai"

        # Disallowed Origin rejected with 403
        bad_origin = c.get(
            "/.well-known/oauth-protected-resource",
            HTTP_ORIGIN="https://evil.example.com",
        )
        assert bad_origin.status_code == 403
        assert "Access-Control-Allow-Origin" not in bad_origin


def test_f8_agent_token_selected_by_callback_host_not_client_name(users):
    from admineverywhere.mcp_oauth.views import resolve_oauth_access_token
    c = Client()
    with override_settings(**_oauth_settings()), mock.patch.dict(os.environ, AGENT_ENV):
        # Client calls itself "Gemini" but uses claude.ai callback -> gets CLAUDE token!
        cid = _register(c, [CLAUDE_CB], name="Gemini Spoof").json()["client_id"]
        tok, _, _ = _authorize_and_exchange(c, cid, CLAUDE_CB, "mcp-staff", "staff-password-1")
        assert tok.status_code == 200
        resolved = resolve_oauth_access_token(tok.json()["access_token"], RESOURCE_URL)
        assert resolved is not None
        user, token_env = resolved
        assert user == users["staff"]
        assert token_env == "AGENT_TOKEN_CLAUDE"

    # Missing mapping refuses connection
    with override_settings(**_oauth_settings(MCP_OAUTH_AGENT_TOKEN_MAP={"gemini.google.com": "AGENT_TOKEN_GEMINI"})), \
            mock.patch.dict(os.environ, AGENT_ENV):
        cid2 = _register(c, [CLAUDE_CB], name="Claude").json()["client_id"]
        _, challenge = _pkce_pair()
        refused = c.get("/oauth/authorize", {
            "client_id": cid2,
            "redirect_uri": CLAUDE_CB,
            "response_type": "code",
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "resource": RESOURCE_URL,
        })
        assert refused.status_code == 302
        assert "access_denied" in refused["Location"]


def test_non_staff_and_agent_accounts_cannot_authorize(users):
    c = Client()
    with override_settings(**_oauth_settings(
        MCP_OAUTH_USER_IS_AGENT=lambda u: u.username == "mcp-staff"
    )), mock.patch.dict(os.environ, AGENT_ENV):
        cid = _register(c, [CLAUDE_CB]).json()["client_id"]
        _, challenge = _pkce_pair()
        # Non-staff blocked
        r1 = c.post("/oauth/authorize", {
            "client_id": cid, "redirect_uri": CLAUDE_CB, "response_type": "code",
            "code_challenge": challenge, "code_challenge_method": "S256",
            "resource": RESOURCE_URL,
            "username": "mcp-viewer", "password": "viewer-password-1", "decision": "approve",
        })
        assert r1.status_code == 200
        assert b"human staff" in r1.content.lower()
        # Agent account blocked even with is_staff=True
        r2 = c.post("/oauth/authorize", {
            "client_id": cid, "redirect_uri": CLAUDE_CB, "response_type": "code",
            "code_challenge": challenge, "code_challenge_method": "S256",
            "resource": RESOURCE_URL,
            "username": "mcp-staff", "password": "staff-password-1", "decision": "approve",
        })
        assert r2.status_code == 200
        assert b"human staff" in r2.content.lower()


def test_code_replay_and_wrong_pkce_rejected(users):
    c = Client()
    with override_settings(**_oauth_settings()), mock.patch.dict(os.environ, AGENT_ENV):
        cid = _register(c, [CLAUDE_CB]).json()["client_id"]
        verifier, challenge = _pkce_pair()
        auth = c.post("/oauth/authorize", {
            "client_id": cid, "redirect_uri": CLAUDE_CB, "response_type": "code",
            "code_challenge": challenge, "code_challenge_method": "S256",
            "resource": RESOURCE_URL,
            "username": "mcp-staff", "password": "staff-password-1", "decision": "approve",
        })
        code = parse_qs(urlparse(auth["Location"]).query)["code"][0]
        bad_pkce = c.post("/oauth/token", {
            "grant_type": "authorization_code", "client_id": cid,
            "redirect_uri": CLAUDE_CB, "code": code, "code_verifier": "y" * 64,
        })
        assert bad_pkce.status_code == 400
        ok = c.post("/oauth/token", {
            "grant_type": "authorization_code", "client_id": cid,
            "redirect_uri": CLAUDE_CB, "code": code, "code_verifier": verifier,
        })
        assert ok.status_code == 200
        replay = c.post("/oauth/token", {
            "grant_type": "authorization_code", "client_id": cid,
            "redirect_uri": CLAUDE_CB, "code": code, "code_verifier": verifier,
        })
        assert replay.status_code == 400
def test_xff_ignored_by_default_and_long_ratelimit_bucket_hashed():
    c = Client()
    with override_settings(**_oauth_settings(MCP_OAUTH_REGISTER_RATE_LIMIT=1)):
        r1 = c.post(
            "/oauth/register",
            data=json.dumps({"client_name": "A", "redirect_uris": [CLAUDE_CB]}),
            content_type="application/json",
            HTTP_X_FORWARDED_FOR="1.1.1.1",
        )
        assert r1.status_code == 201
        # Spoofed X-Forwarded-For must not bypass IP limit when trust flag is False
        r2 = c.post(
            "/oauth/register",
            data=json.dumps({"client_name": "B", "redirect_uris": [CLAUDE_CB]}),
            content_type="application/json",
            HTTP_X_FORWARDED_FOR="2.2.2.2",
        )
        assert r2.status_code == 429
    with override_settings(**_oauth_settings(
        MCP_OAUTH_REGISTER_RATE_LIMIT=1,
        MCP_OAUTH_TRUST_X_FORWARDED_FOR=True,
    )):
        r3 = c.post(
            "/oauth/register",
            data=json.dumps({"client_name": "C", "redirect_uris": [CLAUDE_CB]}),
            content_type="application/json",
            HTTP_X_FORWARDED_FOR="9.9.9.9",
        )
        assert r3.status_code == 201
    # Overlong distinct buckets hash separately without colliding or exceeding 191 chars
    long_a = "login:user:" + ("a" * 200) + "-one"
    long_b = "login:user:" + ("a" * 200) + "-two"
    assert ratelimit.allow(long_a, 1, 60) is True
    assert ratelimit.allow(long_a, 1, 60) is False
    assert ratelimit.allow(long_b, 1, 60) is True


def test_authorize_rejects_oversized_code_challenge_and_scope():
    c = Client()
    with override_settings(**_oauth_settings()), mock.patch.dict(os.environ, AGENT_ENV):
        cid = _register(c, [CLAUDE_CB]).json()["client_id"]
        bad_scope = c.get("/oauth/authorize", {
            "client_id": cid,
            "redirect_uri": CLAUDE_CB,
            "response_type": "code",
            "scope": "x" * 256,
            "code_challenge": "a" * 43,
            "code_challenge_method": "S256",
            "resource": RESOURCE_URL,
        })
        assert bad_scope.status_code == 302
        assert "invalid_scope" in bad_scope["Location"]
        bad_ch = c.get("/oauth/authorize", {
            "client_id": cid,
            "redirect_uri": CLAUDE_CB,
            "response_type": "code",
            "scope": "mcp",
            "code_challenge": "c" * 129,
            "code_challenge_method": "S256",
            "resource": RESOURCE_URL,
        })
        assert bad_ch.status_code == 302
        assert "invalid_request" in bad_ch["Location"]


def test_make_django_mcp_view_validates_api_host():
    from admineverywhere.mcp_oauth.views import make_django_mcp_view
    with pytest.raises(ValueError):
        make_django_mcp_view(tools=[], api_host="http://insecure.example.com")
    with pytest.raises(ValueError):
        make_django_mcp_view(tools=[], api_host="https://admin.example.com/path")
