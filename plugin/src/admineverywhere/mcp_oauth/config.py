"""Configuration helpers for admineverywhere.mcp_oauth.

All settings can be supplied via Django ``settings`` (preferred in
production) or environment variables where noted. Every callback rule,
agent-token mapping, and Origin allowlist lives in one place so DCR,
``create_mcp_oauth_client``, the env-var client, and ``authorize`` share
identical validation (fixes D2, D3, D8, D10, F1, F4, F8).
"""
from __future__ import annotations

import os
from urllib.parse import urlparse

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured

# Default exact/path-shaped callback rules.
# Google hosts support Gemini App / Enterprise connectors; claude.ai uses the
# exact callback path required by Claude web, desktop, and mobile (F1).
DEFAULT_GOOGLE_HOSTS = (
    "gemini.google.com",
    "oauth.googleapis.com",
    "oauth-redirect.googleusercontent.com",
    "vertexaisearch.cloud.google.com",
    "cloud.google.com",
)

# Each entry is (host, allowed_paths, match_prefix).
# match_prefix=False requires an exact path match; True allows prefix match.
DEFAULT_CALLBACK_RULES = (
    ("claude.ai", ("/api/mcp/auth_callback",), False),
    ("gemini.google.com", ("/oauth/callback", "/callback"), False),
    ("oauth.googleapis.com", ("/callback",), False),
    ("vertexaisearch.cloud.google.com", ("/oauth-redirect",), False),
    ("cloud.google.com", ("/oauth/callback",), False),
    ("oauth-redirect.googleusercontent.com", ("/r/",), True),
)

DEFAULT_AGENT_TOKEN_MAP = {
    "gemini.google.com": "AGENT_TOKEN_GEMINI",
    "oauth.googleapis.com": "AGENT_TOKEN_GEMINI",
    "oauth-redirect.googleusercontent.com": "AGENT_TOKEN_GEMINI",
    "vertexaisearch.cloud.google.com": "AGENT_TOKEN_GEMINI",
    "cloud.google.com": "AGENT_TOKEN_GEMINI",
    "claude.ai": "AGENT_TOKEN_CLAUDE",
}


def public_base_url(request=None) -> str:
    """Return the canonical origin for OAuth and protected-resource metadata.

    In production (``DEBUG=False``) ``MCP_PUBLIC_URL`` is required and must
    use HTTPS so metadata never reflects an untrusted ``Host`` header.
    """
    configured = getattr(settings, "MCP_PUBLIC_URL", None)
    if configured is None:
        configured = os.environ.get("MCP_PUBLIC_URL", "")
    configured = str(configured or "").strip().rstrip("/")
    if configured:
        parsed = urlparse(configured)
        if not parsed.scheme or not parsed.netloc:
            raise ImproperlyConfigured(f"Invalid MCP_PUBLIC_URL: {configured!r}")
        if not settings.DEBUG and parsed.scheme != "https":
            raise ImproperlyConfigured(
                "MCP_PUBLIC_URL must use https:// when DEBUG is False."
            )
        return configured
    if not settings.DEBUG:
        raise ImproperlyConfigured(
            "MCP_PUBLIC_URL must be configured when DEBUG is False."
        )
    if request is None:
        raise ImproperlyConfigured("MCP_PUBLIC_URL is required without a request.")
    return request.build_absolute_uri("/").rstrip("/")


def resource_url(request=None) -> str:
    """Canonical MCP resource URL — NO trailing slash (F4)."""
    override = getattr(settings, "MCP_RESOURCE_URL", None)
    if override is None:
        override = os.environ.get("MCP_RESOURCE_URL", "")
    override = str(override or "").strip().rstrip("/")
    if override:
        return override
    return f"{public_base_url(request)}/mcp"


def server_title() -> str:
    return str(getattr(settings, "MCP_SERVER_TITLE", "Admin MCP Server"))


def google_hosts() -> frozenset[str]:
    hosts = getattr(settings, "MCP_OAUTH_GOOGLE_HOSTS", DEFAULT_GOOGLE_HOSTS)
    return frozenset(str(h).lower().strip() for h in hosts if str(h).strip())


def allow_loopback_callbacks() -> bool:
    return bool(getattr(settings, "MCP_OAUTH_ALLOW_LOOPBACK_CALLBACKS", False))


def callback_rules() -> tuple:
    return tuple(getattr(settings, "MCP_OAUTH_CALLBACK_ALLOWLIST", DEFAULT_CALLBACK_RULES))


def is_allowed_redirect_uri(uri) -> bool:
    """Strict allowlist check for callback host and path shape (D2, D3, F1)."""
    if not isinstance(uri, str) or not uri or len(uri) > 512:
        return False
    parsed = urlparse(uri)
    if parsed.fragment or parsed.username or parsed.password:
        return False
    host = (parsed.hostname or "").lower()
    path = parsed.path or ""

    # Optional Claude Code loopback callbacks: off by default (F1).
    if parsed.scheme == "http" and host in ("localhost", "127.0.0.1"):
        return allow_loopback_callbacks() and path == "/callback"

    if parsed.scheme != "https" or not host:
        return False

    for rule_host, paths, is_prefix in callback_rules():
        if host != str(rule_host).lower():
            continue
        for allowed_path in paths:
            if is_prefix and path.startswith(allowed_path) and len(path) > len(allowed_path):
                return True
            if not is_prefix and path == allowed_path:
                return True
    return False


def callback_origin(uri: str) -> str:
    """Return ``scheme://netloc`` for a validated redirect URI (for CSP form-action)."""
    parsed = urlparse(uri)
    if parsed.scheme in ("https", "http") and parsed.netloc:
        return f"{parsed.scheme}://{parsed.netloc}"
    return ""


def all_google_callbacks(redirect_uris) -> bool:
    """True iff every redirect URI for a client belongs to a Google host (F3)."""
    if not redirect_uris:
        return False
    g_hosts = google_hosts()
    for uri in redirect_uris:
        parsed = urlparse(str(uri))
        if parsed.scheme != "https" or (parsed.hostname or "").lower() not in g_hosts:
            return False
    return True


def allowed_origins(request=None) -> frozenset[str]:
    configured = getattr(settings, "MCP_OAUTH_ALLOWED_ORIGINS", None)
    if configured is None:
        raw = os.environ.get("MCP_OAUTH_ALLOWED_ORIGINS", "")
        origins = [o.strip().rstrip("/") for o in raw.split(",") if o.strip()]
    else:
        origins = [str(o).strip().rstrip("/") for o in configured if str(o).strip()]
    result = set(origins)
    try:
        result.add(public_base_url(request))
    except ImproperlyConfigured:
        pass
    return frozenset(result)


def agent_token_env_for_host(host: str) -> str | None:
    """Map a validated callback host to the env var holding its agent token (F8).

    Never inspects ``client_name`` — only the validated callback hostname.
    """
    mapping = getattr(settings, "MCP_OAUTH_AGENT_TOKEN_MAP", DEFAULT_AGENT_TOKEN_MAP)
    if not host:
        return None
    normalized = host.lower().strip()
    env_name = mapping.get(normalized)
    if not env_name:
        return None
    return str(env_name).strip() or None


def login_rate_limit() -> tuple[int, int]:
    limit = int(getattr(settings, "MCP_OAUTH_LOGIN_RATE_LIMIT", 15))
    window = int(getattr(settings, "MCP_OAUTH_LOGIN_RATE_WINDOW_SECONDS", 300))
    return limit, window


def register_rate_limit() -> tuple[int, int]:
    limit = int(getattr(settings, "MCP_OAUTH_REGISTER_RATE_LIMIT", 30))
    window = int(getattr(settings, "MCP_OAUTH_REGISTER_RATE_WINDOW_SECONDS", 300))
    return limit, window


def client_cleanup_days() -> int:
    return int(getattr(settings, "MCP_OAUTH_CLIENT_CLEANUP_DAYS", 7))


def is_agent_user(user) -> bool:
    """Host hook to flag non-human service/agent accounts."""
    hook = getattr(settings, "MCP_OAUTH_USER_IS_AGENT", None)
    if callable(hook):
        return bool(hook(user))
    return getattr(user, "agent_account", None) is not None
