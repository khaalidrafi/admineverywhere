"""OAuth 2.1 + PKCE S256 views for admineverywhere.mcp_oauth.

Reuses and hardens the OAuth 2.1 flow originally written by Gemini 4 Hydrogen:
- RFC 9728 Protected Resource Metadata (exact /mcp resource, single AS — F4/F5)
- RFC 8414 Authorization Server Metadata (offline_access + PKCE S256)
- RFC 7591 Dynamic Client Registration (strict callback allowlist, rate limit,
  unused client cleanup, unverified client names — D2/D4/F1/F6)
- OAuth 2.1 Authorization Code + PKCE S256 with active human staff consent,
  callback-host CSP form-action (D1/F2), shared atomic rate limiting (D7),
  resource validation (D8), and callback-host agent token binding (F8)
- Token endpoint with form-encoded + JSON bodies (F6), per-client-type
  refresh tokens (Google: extend without rotation; Claude/other: rotate
  with lost-response retry grace — D5/F3), single-use codes under
  select_for_update, and SHA-256 hashed storage
- RFC 7009 token revocation
- Staff connections list & revoke views (D6)
- Strict Origin validation (D10)
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
from datetime import timedelta
from urllib.parse import urlencode, urlparse

from django.conf import settings
from django.contrib.auth import authenticate
from django.db import transaction
from django.http import HttpResponse, HttpResponseRedirect, JsonResponse
from django.middleware.csrf import get_token
from django.shortcuts import get_object_or_404
from django.utils import timezone
from django.utils.html import escape
from django.views.decorators.csrf import csrf_exempt, csrf_protect

from . import config, ratelimit
from .models import McpOAuthClient, McpOAuthCode, McpOAuthToken

ACCESS_TOKEN_PREFIX = "aemcp_at_"
REFRESH_TOKEN_PREFIX = "aemcp_rt_"
AUTH_CODE_TTL = timedelta(minutes=5)
ACCESS_TOKEN_TTL = timedelta(hours=1)
REFRESH_TOKEN_TTL = timedelta(days=30)
ROTATION_RETRY_WINDOW = timedelta(seconds=60)
SUPPORTED_SCOPES = ("mcp", "offline_access")


def _sha256_hex(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _b64url_sha256(value: str) -> str:
    digest = hashlib.sha256(value.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def _client_ip(request) -> str:
    if bool(getattr(settings, "MCP_OAUTH_TRUST_X_FORWARDED_FOR", False)):
        xff = (request.META.get("HTTP_X_FORWARDED_FOR") or "").strip()
        if xff:
            return xff.split(",")[0].strip()
    return (request.META.get("REMOTE_ADDR") or "unknown").strip()


def _check_origin(request):
    """Validate Origin against configured allowlist (D10).

    Requests without an Origin header stay allowed (non-browser clients).
    Returns ``(allowed_origin_or_None, error_response_or_None)``.
    """
    origin = (request.META.get("HTTP_ORIGIN") or "").strip().rstrip("/")
    if not origin:
        return None, None
    if origin in config.allowed_origins(request):
        return origin, None
    return None, JsonResponse(
        {"error": "invalid_origin", "error_description": "Origin is not allowed."},
        status=403,
    )


def _apply_cors(resp, origin: str | None, methods: str = "GET, POST, OPTIONS"):
    if origin:
        resp["Access-Control-Allow-Origin"] = origin
        resp["Vary"] = "Origin"
    resp["Access-Control-Allow-Methods"] = methods
    resp["Access-Control-Allow-Headers"] = (
        "Authorization, Content-Type, Accept, Mcp-Session-Id, MCP-Protocol-Version"
    )
    resp["Access-Control-Expose-Headers"] = "WWW-Authenticate, Mcp-Session-Id"
    return resp


def _cors_json(payload, request=None, status=200, methods="GET, POST, OPTIONS", origin=None):
    resp = JsonResponse(payload, status=status)
    resp["Cache-Control"] = "no-store"
    resp["Pragma"] = "no-cache"
    return _apply_cors(resp, origin, methods=methods)


def _cors_preflight(request, methods="GET, POST, OPTIONS"):
    origin, err = _check_origin(request)
    if err is not None:
        return err
    resp = HttpResponse(status=204)
    resp["Allow"] = methods
    return _apply_cors(resp, origin, methods=methods)


def _parse_token_params(request) -> dict:
    ctype = (request.content_type or "").lower()
    if "application/json" in ctype:
        try:
            data = json.loads(request.body.decode("utf-8"))
            return data if isinstance(data, dict) else {}
        except (UnicodeDecodeError, ValueError):
            return {}
    return {k: request.POST.get(k, "") for k in request.POST}


def _extract_client_creds(request, params: dict) -> tuple[str, str]:
    """Read client_id / client_secret from HTTP Basic or POST body."""
    client_id = (params.get("client_id") or "").strip()
    client_secret = (params.get("client_secret") or "").strip()
    header = request.META.get("HTTP_AUTHORIZATION", "").strip()
    if header.lower().startswith("basic "):
        try:
            raw = base64.b64decode(header[6:].strip()).decode("utf-8")
            if ":" in raw:
                basic_id, basic_secret = raw.split(":", 1)
                client_id = client_id or basic_id
                client_secret = client_secret or basic_secret
        except Exception:
            return "", ""
    return client_id, client_secret


def _resolve_client(client_id: str) -> McpOAuthClient | None:
    """Look up an OAuth client in the DB, or materialize from env vars (D3)."""
    if not client_id:
        return None
    client = McpOAuthClient.objects.filter(client_id=client_id).first()
    if client is not None:
        return client

    env_id = os.environ.get("MCP_OAUTH_CLIENT_ID", "").strip()
    env_secret = os.environ.get("MCP_OAUTH_CLIENT_SECRET", "").strip()
    env_uris = [
        u.strip()
        for u in os.environ.get("MCP_OAUTH_REDIRECT_URIS", "").split(",")
        if u.strip()
    ]
    if env_id and env_secret and env_uris and hmac.compare_digest(client_id, env_id):
        if not all(config.is_allowed_redirect_uri(u) for u in env_uris):
            return None
        client, _ = McpOAuthClient.objects.update_or_create(
            client_id=env_id,
            defaults={
                "client_name": "Configured MCP OAuth Client",
                "is_verified_name": True,
                "redirect_uris": list(dict.fromkeys(env_uris)),
                "token_endpoint_auth_method": "client_secret_post",
                "client_secret_hash": _sha256_hex(env_secret),
            },
        )
        return client
    return None


def _verify_client(client: McpOAuthClient, client_secret: str) -> bool:
    if client.token_endpoint_auth_method == "none":
        return True
    if not client.client_secret_hash or not client_secret:
        return False
    return hmac.compare_digest(client.client_secret_hash, _sha256_hex(client_secret))


def _is_valid_human_staff(user) -> bool:
    return bool(
        user is not None
        and user.is_active
        and user.is_staff
        and not config.is_agent_user(user)
    )


def _issue_token_pair(client: McpOAuthClient, user, scope: str, resource: str, callback_host: str):
    now = timezone.now()
    access_raw = ACCESS_TOKEN_PREFIX + secrets.token_urlsafe(32)
    refresh_raw = REFRESH_TOKEN_PREFIX + secrets.token_urlsafe(32)
    McpOAuthToken.objects.create(
        access_token_hash=_sha256_hex(access_raw),
        refresh_token_hash=_sha256_hex(refresh_raw),
        client=client,
        user=user,
        scope=scope or "mcp",
        resource=resource or "",
        callback_host=callback_host,
        expires_at=now + ACCESS_TOKEN_TTL,
        refresh_expires_at=now + REFRESH_TOKEN_TTL,
        last_used_at=now,
    )
    client.last_used_at = now
    client.save(update_fields=["last_used_at"])
    return {
        "access_token": access_raw,
        "token_type": "Bearer",
        "expires_in": int(ACCESS_TOKEN_TTL.total_seconds()),
        "refresh_token": refresh_raw,
        "scope": scope or "mcp",
    }


def _check_login_rate(request, username: str) -> bool:
    """Check shared atomic login counters by IP and by username (D7).

    Not cleared by a successful login.
    """
    limit, window = config.login_rate_limit()
    ip_ok = ratelimit.allow(f"login:ip:{_client_ip(request)}", limit, window)
    user_ok = True
    if username:
        user_ok = ratelimit.allow(f"login:user:{username.lower()}", limit, window)
    return ip_ok and user_ok


def _error_redirect(redirect_uri: str, error: str, description: str, state: str = ""):
    query = {"error": error, "error_description": description}
    if state:
        query["state"] = state
    sep = "&" if "?" in redirect_uri else "?"
    return HttpResponseRedirect(f"{redirect_uri}{sep}{urlencode(query)}")


def _render_consent_page(
    request, *, client_name, is_verified_name, redirect_uri, redirect_host,
    scope, fields, error="",
):
    csrf_token = escape(get_token(request))
    hidden_inputs = "\n".join(
        f'<input type="hidden" name="{escape(k)}" value="{escape(v)}">'
        for k, v in fields.items()
    )
    verified_badge = (
        ""
        if is_verified_name
        else ' <span class="badge">unverified client name</span>'
    )
    err_html = (
        f'<p class="error">{escape(error)}</p>'
        if error else ""
    )
    title = escape(config.server_title())
    html = f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width,initial-scale=1">
  <title>Authorize Access — {title}</title>
  <style>
    body {{
      margin: 0; font-family: system-ui, -apple-system, sans-serif;
      background: #f8fafc; color: #0f172a; display: grid; place-items: center;
      min-height: 100vh; padding: 16px; box-sizing: border-box;
    }}
    .card {{
      width: 100%; max-width: 440px; background: #fff; border: 1px solid #cbd5e1;
      border-radius: 12px; padding: 28px; box-shadow: 0 8px 24px rgba(15,23,42,.06);
    }}
    .brand {{ color: #1d4ed8; font-weight: 700; font-size: 16px; margin: 0 0 6px; }}
    h1 {{ font-size: 18px; margin: 0 0 10px; }}
    .badge {{
      display: inline-block; font-size: 11px; font-weight: 600;
      color: #92400e; background: #fef3c7; border: 1px solid #fcd34d;
      border-radius: 4px; padding: 2px 6px; vertical-align: middle;
    }}
    p.meta {{ font-size: 14px; color: #334155; margin: 0 0 16px; line-height: 1.5; }}
    p.error {{
      color: #991b1b; background: #fef2f2; border: 1px solid #fecaca;
      padding: 10px 12px; border-radius: 8px; font-size: 14px; margin: 0 0 16px;
    }}
    code {{ background: #f1f5f9; padding: 1px 5px; border-radius: 4px; font-size: 13px; }}
    label {{ display: block; font-size: 13px; font-weight: 600; margin: 0 0 6px; }}
    input[type=text], input[type=password] {{
      width: 100%; box-sizing: border-box; padding: 10px 12px; font-size: 15px;
      border: 1px solid #94a3b8; border-radius: 8px; margin: 0 0 14px;
    }}
    .actions {{ display: flex; gap: 10px; margin-top: 8px; }}
    button {{
      flex: 1; padding: 11px 14px; font-size: 14px; font-weight: 600;
      border-radius: 8px; border: 1px solid transparent; cursor: pointer;
    }}
    button.approve {{ background: #1d4ed8; color: #fff; }}
    button.deny {{ background: #fff; color: #0f172a; border-color: #94a3b8; }}
  </style>
</head>
<body>
  <main class="card">
    <p class="brand">{title}</p>
    <h1>Connect {escape(client_name)}{verified_badge}</h1>
    <p class="meta">
      Sign in with your <strong>staff</strong> account to grant access.
      After approval you will be redirected to callback host
      <code>{escape(redirect_host)}</code> (scope: <code>{escape(scope)}</code>).
    </p>
    {err_html}
    <form method="post" autocomplete="off">
      <input type="hidden" name="csrfmiddlewaretoken" value="{csrf_token}">
      {hidden_inputs}
      <label for="username">Staff username</label>
      <input id="username" name="username" type="text" required autofocus>
      <label for="password">Password</label>
      <input id="password" name="password" type="password" required>
      <div class="actions">
        <button class="deny" type="submit" name="decision" value="deny" formnovalidate>Deny</button>
        <button class="approve" type="submit" name="decision" value="approve">Authorize</button>
      </div>
    </form>
  </main>
</body>
</html>"""
    resp = HttpResponse(html, content_type="text/html; charset=utf-8")
    resp["Cache-Control"] = "no-store"
    resp["X-Frame-Options"] = "DENY"
    # D1, F2: Chromium enforces form-action on the 302 redirect target after
    # POST, so allow the validated callback origin alongside 'self'.
    cb_origin = config.callback_origin(redirect_uri)
    form_action = f"'self' {cb_origin}" if cb_origin else "'self'"
    resp["Content-Security-Policy"] = (
        f"default-src 'none'; style-src 'unsafe-inline'; "
        f"form-action {form_action}; frame-ancestors 'none'"
    )
    return resp


def protected_resource_metadata(request):
    """RFC 9728 Protected Resource Metadata (F4, F5, D10)."""
    if request.method == "OPTIONS":
        return _cors_preflight(request, "GET, OPTIONS")
    origin, err = _check_origin(request)
    if err is not None:
        return err
    base = config.public_base_url(request)
    return _cors_json({
        "resource": config.resource_url(request),
        "authorization_servers": [base],
        "bearer_methods_supported": ["header"],
        "scopes_supported": list(SUPPORTED_SCOPES),
    }, request=request, methods="GET, OPTIONS", origin=origin)


def authorization_server_metadata(request):
    """RFC 8414 Authorization Server Metadata (D10, F5)."""
    if request.method == "OPTIONS":
        return _cors_preflight(request, "GET, OPTIONS")
    origin, err = _check_origin(request)
    if err is not None:
        return err
    base = config.public_base_url(request)
    return _cors_json({
        "issuer": base,
        "authorization_endpoint": f"{base}/oauth/authorize",
        "token_endpoint": f"{base}/oauth/token",
        "registration_endpoint": f"{base}/oauth/register",
        "revocation_endpoint": f"{base}/oauth/revoke",
        "response_types_supported": ["code"],
        "grant_types_supported": ["authorization_code", "refresh_token"],
        "code_challenge_methods_supported": ["S256"],
        "token_endpoint_auth_methods_supported": [
            "none", "client_secret_post", "client_secret_basic",
        ],
        "scopes_supported": list(SUPPORTED_SCOPES),
    }, request=request, methods="GET, OPTIONS", origin=origin)


@csrf_exempt
def register_client(request):
    """RFC 7591 Dynamic Client Registration (D2, D4, D10, F1, F6)."""
    if request.method == "OPTIONS":
        return _cors_preflight(request, "POST, OPTIONS")
    origin, err = _check_origin(request)
    if err is not None:
        return err
    if request.method != "POST":
        resp = _cors_json({"error": "method_not_allowed"}, request=request, status=405,
                          methods="POST, OPTIONS", origin=origin)
        resp["Allow"] = "POST, OPTIONS"
        return resp

    # D4, F6: prune unused DCR clients and enforce per-IP registration limit.
    ratelimit.cleanup_unused()
    limit, window = config.register_rate_limit()
    if not ratelimit.allow(f"register:{_client_ip(request)}", limit, window):
        return _cors_json(
            {"error": "rate_limit_exceeded", "error_description": "Too many client registrations."},
            request=request, status=429, methods="POST, OPTIONS", origin=origin,
        )

    try:
        data = json.loads(request.body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return _cors_json(
            {"error": "invalid_client_metadata", "error_description": "Invalid JSON body."},
            request=request, status=400, methods="POST, OPTIONS", origin=origin,
        )
    if not isinstance(data, dict):
        return _cors_json({"error": "invalid_client_metadata"}, request=request, status=400,
                          methods="POST, OPTIONS", origin=origin)

    redirect_uris = data.get("redirect_uris")
    if not isinstance(redirect_uris, list) or not redirect_uris or len(redirect_uris) > 20:
        return _cors_json(
            {"error": "invalid_redirect_uri", "error_description": "Provide 1 to 20 redirect_uris."},
            request=request, status=400, methods="POST, OPTIONS", origin=origin,
        )
    if not all(config.is_allowed_redirect_uri(u) for u in redirect_uris):
        return _cors_json(
            {"error": "invalid_redirect_uri", "error_description": "Callback URI is not in the configured allowlist."},
            request=request, status=400, methods="POST, OPTIONS", origin=origin,
        )

    auth_method = data.get("token_endpoint_auth_method") or "none"
    if auth_method not in ("none", "client_secret_post", "client_secret_basic"):
        return _cors_json(
            {"error": "invalid_client_metadata", "error_description": "Unsupported token_endpoint_auth_method."},
            request=request, status=400, methods="POST, OPTIONS", origin=origin,
        )

    client_name = str(data.get("client_name") or "MCP Client").strip()[:160]
    client_id = "aemcp_" + secrets.token_urlsafe(18)
    secret_raw = ""
    secret_hash = ""
    if auth_method in ("client_secret_post", "client_secret_basic"):
        secret_raw = secrets.token_urlsafe(32)
        secret_hash = _sha256_hex(secret_raw)

    client = McpOAuthClient.objects.create(
        client_id=client_id,
        client_name=client_name,
        is_verified_name=False,
        redirect_uris=list(dict.fromkeys(redirect_uris)),
        token_endpoint_auth_method=auth_method,
        client_secret_hash=secret_hash,
    )
    payload = {
        "client_id": client.client_id,
        "client_name": client.client_name,
        "redirect_uris": client.redirect_uris,
        "token_endpoint_auth_method": client.token_endpoint_auth_method,
        "grant_types": ["authorization_code", "refresh_token"],
        "response_types": ["code"],
    }
    if secret_raw:
        payload["client_secret"] = secret_raw
        payload["client_secret_expires_at"] = 0
    return _cors_json(payload, request=request, status=201, methods="POST, OPTIONS", origin=origin)


@csrf_protect
def authorize(request):
    """OAuth 2.1 Authorization Code + PKCE S256 endpoint (D1, D2, D7, D8, F1, F2, F8)."""
    src = request.POST if request.method == "POST" else request.GET
    if request.method not in ("GET", "POST"):
        resp = HttpResponse("Method not allowed", status=405)
        resp["Allow"] = "GET, POST"
        return resp

    client_id = (src.get("client_id") or "").strip()
    redirect_uri = (src.get("redirect_uri") or "").strip()
    response_type = (src.get("response_type") or "").strip()
    code_challenge = (src.get("code_challenge") or "").strip()
    code_challenge_method = (src.get("code_challenge_method") or "").strip()
    state = src.get("state") or ""
    scope = (src.get("scope") or "mcp").strip() or "mcp"
    resource = (src.get("resource") or "").strip()

    client = _resolve_client(client_id)
    if client is None:
        return HttpResponse("Unknown client_id.", status=400)
    if (
        redirect_uri not in (client.redirect_uris or [])
        or not config.is_allowed_redirect_uri(redirect_uri)
    ):
        return HttpResponse("redirect_uri is not allowed for this client.", status=400)
    if response_type != "code":
        return _error_redirect(redirect_uri, "unsupported_response_type", "Only response_type=code is supported.", state)
    if len(scope) > 255:
        return _error_redirect(redirect_uri, "invalid_scope", "scope exceeds maximum length.", state)
    if len(code_challenge) > 128:
        return _error_redirect(redirect_uri, "invalid_request", "code_challenge exceeds maximum length.", state)

    canonical_resource = config.resource_url(request)
    # D8: reject resource values that do not exactly match this MCP server.
    if resource and resource != canonical_resource:
        return _error_redirect(redirect_uri, "invalid_target", "resource does not match this MCP server.", state)
    resource = canonical_resource

    callback_host = (urlparse(redirect_uri).hostname or "").lower()
    # F8: refuse connection if the callback host has no configured agent token mapping.
    token_env = config.agent_token_env_for_host(callback_host)
    if not token_env or not os.environ.get(token_env, "").strip():
        return _error_redirect(
            redirect_uri,
            "access_denied",
            "No agent API token mapping is configured for this callback host.",
            state,
        )

    is_public = client.token_endpoint_auth_method == "none"
    if is_public and (not code_challenge or code_challenge_method != "S256"):
        return _error_redirect(redirect_uri, "invalid_request", "PKCE code_challenge with S256 is required.", state)
    if code_challenge and code_challenge_method != "S256":
        return _error_redirect(redirect_uri, "invalid_request", "Only PKCE S256 is supported.", state)

    fields = {
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "response_type": response_type,
        "code_challenge": code_challenge,
        "code_challenge_method": code_challenge_method,
        "state": state,
        "scope": scope,
        "resource": resource,
    }
    redirect_host = urlparse(redirect_uri).netloc or redirect_uri
    consent_kwargs = {
        "client_name": client.client_name or client.client_id,
        "is_verified_name": client.is_verified_name,
        "redirect_uri": redirect_uri,
        "redirect_host": redirect_host,
        "scope": scope,
        "fields": fields,
    }

    if request.method == "GET":
        return _render_consent_page(request, **consent_kwargs)

    decision = request.POST.get("decision", "")
    if decision == "deny":
        return _error_redirect(redirect_uri, "access_denied", "User denied the request.", state)

    username = (request.POST.get("username") or "").strip()
    if not _check_login_rate(request, username):
        return _render_consent_page(
            request,
            **consent_kwargs,
            error="Too many login attempts. Please wait a few minutes and try again.",
        )

    password = request.POST.get("password") or ""
    user = authenticate(request, username=username, password=password)
    if user is None or not user.is_active:
        return _render_consent_page(
            request, **consent_kwargs, error="Invalid username or password.",
        )
    if not _is_valid_human_staff(user):
        return _render_consent_page(
            request, **consent_kwargs,
            error="Only active human staff accounts can authorize MCP OAuth access.",
        )

    raw_code = secrets.token_urlsafe(32)
    McpOAuthCode.objects.create(
        code_hash=_sha256_hex(raw_code),
        client=client,
        user=user,
        redirect_uri=redirect_uri,
        code_challenge=code_challenge,
        scope=scope,
        resource=resource,
        callback_host=callback_host,
        expires_at=timezone.now() + AUTH_CODE_TTL,
    )
    query = {"code": raw_code}
    if state:
        query["state"] = state
    sep = "&" if "?" in redirect_uri else "?"
    return HttpResponseRedirect(f"{redirect_uri}{sep}{urlencode(query)}")


@csrf_exempt
def token_endpoint(request):
    """OAuth 2.1 token endpoint (authorization_code + refresh_token)."""
    if request.method == "OPTIONS":
        return _cors_preflight(request, "POST, OPTIONS")
    origin, err = _check_origin(request)
    if err is not None:
        return err
    if request.method != "POST":
        resp = _cors_json({"error": "method_not_allowed"}, request=request, status=405,
                          methods="POST, OPTIONS", origin=origin)
        resp["Allow"] = "POST, OPTIONS"
        return resp

    params = _parse_token_params(request)
    grant_type = (params.get("grant_type") or "").strip()
    requested_resource = (params.get("resource") or "").strip()
    canonical_resource = config.resource_url(request)
    if requested_resource and requested_resource != canonical_resource:
        return _cors_json(
            {"error": "invalid_target", "error_description": "resource does not match this MCP server."},
            request=request, status=400, methods="POST, OPTIONS", origin=origin,
        )

    client_id, client_secret = _extract_client_creds(request, params)
    client = _resolve_client(client_id)
    if client is None or not _verify_client(client, client_secret):
        return _cors_json({"error": "invalid_client"}, request=request, status=401,
                          methods="POST, OPTIONS", origin=origin)

    now = timezone.now()

    if grant_type == "authorization_code":
        raw_code = (params.get("code") or "").strip()
        redirect_uri = (params.get("redirect_uri") or "").strip()
        code_verifier = (params.get("code_verifier") or "").strip()
        if not raw_code or not redirect_uri:
            return _cors_json({"error": "invalid_request"}, request=request, status=400,
                              methods="POST, OPTIONS", origin=origin)

        with transaction.atomic():
            code_row = (
                McpOAuthCode.objects
                .select_for_update()
                .select_related("user", "client")
                .filter(code_hash=_sha256_hex(raw_code))
                .first()
            )
            if (
                code_row is None
                or code_row.used_at is not None
                or code_row.expires_at <= now
                or code_row.client_id != client.pk
                or code_row.redirect_uri != redirect_uri
                or code_row.resource != canonical_resource
            ):
                return _cors_json({"error": "invalid_grant"}, request=request, status=400,
                                  methods="POST, OPTIONS", origin=origin)

            if code_row.code_challenge or client.token_endpoint_auth_method == "none":
                if not (43 <= len(code_verifier) <= 128):
                    return _cors_json(
                        {"error": "invalid_grant", "error_description": "Invalid code_verifier length."},
                        request=request, status=400, methods="POST, OPTIONS", origin=origin,
                    )
                expected_challenge = _b64url_sha256(code_verifier)
                if not hmac.compare_digest(expected_challenge, code_row.code_challenge):
                    return _cors_json(
                        {"error": "invalid_grant", "error_description": "PKCE verification failed."},
                        request=request, status=400, methods="POST, OPTIONS", origin=origin,
                    )

            user = code_row.user
            if not _is_valid_human_staff(user):
                return _cors_json({"error": "invalid_grant"}, request=request, status=400,
                                  methods="POST, OPTIONS", origin=origin)
            code_row.used_at = now
            code_row.save(update_fields=["used_at"])
            tokens = _issue_token_pair(
                client, user, code_row.scope, code_row.resource, code_row.callback_host,
            )
        return _cors_json(tokens, request=request, methods="POST, OPTIONS", origin=origin)

    if grant_type == "refresh_token":
        raw_refresh = (params.get("refresh_token") or "").strip()
        if not raw_refresh:
            return _cors_json({"error": "invalid_request"}, request=request, status=400,
                              methods="POST, OPTIONS", origin=origin)
        refresh_hash = _sha256_hex(raw_refresh)
        with transaction.atomic():
            row = (
                McpOAuthToken.objects
                .select_for_update()
                .select_related("user", "client")
                .filter(refresh_token_hash=refresh_hash)
                .first()
            )
            used_grace_retry = False
            if row is None:
                # F3: allow a single retry if the previous rotation response was lost.
                row = (
                    McpOAuthToken.objects
                    .select_for_update()
                    .select_related("user", "client")
                    .filter(
                        previous_refresh_token_hash=refresh_hash,
                        rotated_at__gte=now - ROTATION_RETRY_WINDOW,
                    )
                    .first()
                )
                used_grace_retry = row is not None

            if (
                row is None
                or row.revoked_at is not None
                or row.client_id != client.pk
                or row.refresh_expires_at is None
                or row.refresh_expires_at <= now
                or (row.resource and row.resource != canonical_resource)
            ):
                return _cors_json({"error": "invalid_grant"}, request=request, status=400,
                                  methods="POST, OPTIONS", origin=origin)

            user = row.user
            if not _is_valid_human_staff(user):
                return _cors_json({"error": "invalid_grant"}, request=request, status=400,
                                  methods="POST, OPTIONS", origin=origin)

            new_access = ACCESS_TOKEN_PREFIX + secrets.token_urlsafe(32)
            row.access_token_hash = _sha256_hex(new_access)
            row.expires_at = now + ACCESS_TOKEN_TTL
            row.refresh_expires_at = now + REFRESH_TOKEN_TTL
            row.last_used_at = now

            if config.all_google_callbacks(client.redirect_uris or []):
                # D5, F3: Google-only clients do NOT rotate; extend expiry.
                row.save(update_fields=[
                    "access_token_hash", "expires_at", "refresh_expires_at", "last_used_at",
                ])
                return_refresh = raw_refresh
            else:
                # F3: Claude and other clients rotate on every refresh.
                new_refresh = REFRESH_TOKEN_PREFIX + secrets.token_urlsafe(32)
                row.previous_refresh_token_hash = None if used_grace_retry else refresh_hash
                row.refresh_token_hash = _sha256_hex(new_refresh)
                row.rotated_at = now
                row.save(update_fields=[
                    "access_token_hash", "refresh_token_hash",
                    "previous_refresh_token_hash", "rotated_at",
                    "expires_at", "refresh_expires_at", "last_used_at",
                ])
                return_refresh = new_refresh

        return _cors_json({
            "access_token": new_access,
            "token_type": "Bearer",
            "expires_in": int(ACCESS_TOKEN_TTL.total_seconds()),
            "refresh_token": return_refresh,
            "scope": row.scope or "mcp",
        }, request=request, methods="POST, OPTIONS", origin=origin)

    return _cors_json({"error": "unsupported_grant_type"}, request=request, status=400,
                      methods="POST, OPTIONS", origin=origin)


@csrf_exempt
def revoke_endpoint(request):
    """RFC 7009 token revocation endpoint."""
    if request.method == "OPTIONS":
        return _cors_preflight(request, "POST, OPTIONS")
    origin, err = _check_origin(request)
    if err is not None:
        return err
    if request.method != "POST":
        resp = _cors_json({"error": "method_not_allowed"}, request=request, status=405,
                          methods="POST, OPTIONS", origin=origin)
        resp["Allow"] = "POST, OPTIONS"
        return resp
    params = _parse_token_params(request)
    raw = (params.get("token") or "").strip()
    if raw:
        digest = _sha256_hex(raw)
        now = timezone.now()
        McpOAuthToken.objects.filter(
            access_token_hash=digest, revoked_at__isnull=True,
        ).update(revoked_at=now)
        McpOAuthToken.objects.filter(
            refresh_token_hash=digest, revoked_at__isnull=True,
        ).update(revoked_at=now)
        McpOAuthToken.objects.filter(
            previous_refresh_token_hash=digest, revoked_at__isnull=True,
        ).update(revoked_at=now)
    return _cors_json({"revoked": True}, request=request, status=200,
                      methods="POST, OPTIONS", origin=origin)


def resolve_oauth_access_token(raw_token: str, expected_resource: str) -> tuple | None:
    """Validate an ``aemcp_at_...`` token against resource and agent-token map.

    Returns ``(user, agent_token_env)`` or ``None`` (D8, F8). Ordinary staff
    DRF tokens never carry the ``aemcp_at_`` prefix and are always rejected.
    """
    if not raw_token or not raw_token.startswith(ACCESS_TOKEN_PREFIX):
        return None
    if not expected_resource or expected_resource.endswith("/"):
        return None
    now = timezone.now()
    row = (
        McpOAuthToken.objects
        .select_related("user")
        .filter(
            access_token_hash=_sha256_hex(raw_token),
            revoked_at__isnull=True,
            expires_at__gt=now,
        )
        .first()
    )
    if row is None:
        return None
    if row.resource != expected_resource:
        return None
    user = row.user
    if not _is_valid_human_staff(user):
        return None
    token_env = config.agent_token_env_for_host(row.callback_host)
    if not token_env:
        return None
    McpOAuthToken.objects.filter(pk=row.pk).update(last_used_at=now)
    return user, token_env


def connections_view(request):
    """Staff page listing active MCP OAuth connections with revoke controls (D6)."""
    if not request.user.is_authenticated or not request.user.is_staff:
        return HttpResponse("Staff authentication required.", status=403)
    qs = (
        McpOAuthToken.objects
        .select_related("client", "user")
        .filter(revoked_at__isnull=True, expires_at__gt=timezone.now())
        .order_by("-created_at")
    )
    if not request.user.is_superuser:
        qs = qs.filter(user=request.user)
    csrf_token = escape(get_token(request))
    rows_html = []
    for tok in qs:
        label = escape(tok.client.client_name or tok.client.client_id)
        verified = "" if tok.client.is_verified_name else " (unverified)"
        rows_html.append(
            f"<tr><td>{label}{verified}</td>"
            f"<td><code>{escape(tok.callback_host)}</code></td>"
            f"<td>{escape(tok.user.username)}</td>"
            f"<td>{escape(tok.scope)}</td>"
            f"<td><form method=\"post\" action=\"/oauth/connections/{tok.pk}/revoke/\">"
            f"<input type=\"hidden\" name=\"csrfmiddlewaretoken\" value=\"{csrf_token}\">"
            f"<button type=\"submit\">Revoke</button></form></td></tr>"
        )
    table_body = "\n".join(rows_html) or "<tr><td colspan=\"5\">No active connections.</td></tr>"
    html = (
        "<!doctype html><html lang=\"en\"><head><meta charset=\"utf-8\">"
        "<title>MCP Connections</title></head><body><h1>Active MCP Connections</h1>"
        "<table><thead><tr><th>Client</th><th>Callback Host</th><th>User</th>"
        "<th>Scope</th><th>Action</th></tr></thead>"
        f"<tbody>{table_body}</tbody></table></body></html>"
    )
    resp = HttpResponse(html, content_type="text/html; charset=utf-8")
    resp["Cache-Control"] = "no-store"
    return resp


@csrf_protect
def revoke_connection_view(request, pk: int):
    """Revoke a single active MCP OAuth connection (D6)."""
    if request.method != "POST":
        return HttpResponse("Method not allowed", status=405)
    if not request.user.is_authenticated or not request.user.is_staff:
        return HttpResponse("Staff authentication required.", status=403)
    qs = McpOAuthToken.objects.all()
    if not request.user.is_superuser:
        qs = qs.filter(user=request.user)
    tok = get_object_or_404(qs, pk=pk)
    tok.revoked_at = timezone.now()
    tok.save(update_fields=["revoked_at"])
    return HttpResponseRedirect("/oauth/connections/")


def make_django_mcp_view(
    *,
    tools: list,
    api_host: str,
    server_name: str = "admineverywhere-mcp",
    server_version: str = "0.1.7",
    allowed_tool_names: list[str] | None = None,
    attribution_header: str = "X-Acted-By",
    api_caller=None,
):
    """Build a Django view for the Streamable HTTP ``/mcp`` endpoint.

    Uses ``resolve_oauth_access_token`` (rejecting raw staff DRF tokens — C),
    forwards tool calls over HTTPS using the callback-host agent token (F8)
    with attribution filled from the signed-in user, and delegates protocol
    handling to the generated Streamable HTTP handler (B, D9, D10).
    """
    from admineverywhere import mcp_gen
    from admineverywhere.branding import normalize_api_host

    normalized_api_host = normalize_api_host(api_host)
    rendered = mcp_gen.render_http_server(
        tools=tools,
        api_host=normalized_api_host,
        server_name=server_name,
        version=server_version,
        allowed_tool_names=allowed_tool_names,
        attribution_header=attribution_header,
    )
    ns: dict = {}
    exec(compile(rendered, "<admineverywhere-mcp-http>", "exec"), ns)

    def _validator(raw_token: str, expected_resource: str):
        resolved = resolve_oauth_access_token(raw_token, expected_resource)
        if resolved is None:
            return None
        user, token_env = resolved
        return user.username, token_env

    @csrf_exempt
    def view(request):
        public_url = config.public_base_url(request)
        res_url = config.resource_url(request)
        handler = ns["make_http_handler"](
            resource_url=res_url,
            public_url=public_url,
            allowed_origins=list(config.allowed_origins(request)),
            token_validator=_validator,
            api_caller=api_caller,
        )
        hdrs = {}
        for k, v in request.META.items():
            if k.startswith("HTTP_"):
                hdrs[k[5:].replace("_", "-")] = v
        if request.META.get("CONTENT_TYPE"):
            hdrs["Content-Type"] = request.META["CONTENT_TYPE"]
        if request.META.get("CONTENT_LENGTH"):
            hdrs["Content-Length"] = request.META["CONTENT_LENGTH"]
        status_code, resp_hdrs, resp_body = handler(
            request.method, request.path, hdrs, request.body or b""
        )
        content_type = resp_hdrs.pop("Content-Type", "application/json")
        resp = HttpResponse(resp_body, status=status_code, content_type=content_type)
        for k, v in resp_hdrs.items():
            resp[k] = v
        return resp

    return view
