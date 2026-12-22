# MCP OAuth & Streamable HTTP Implementation Report

Source reference: `freshorama/website`, branch `ai/mcp-server--gh_gemini`, commit `eb9e03d`, authored by Gemini 4 Hydrogen (credited in commit trailers). Generic code only: no project-specific names, colors, hosts, or secrets were ported.

## A. Reused into optional Django app (`admineverywhere.mcp_oauth`)

| Item | Status | Notes / Reason |
|---|---|---|
| `protected_resource_metadata`, `authorization_server_metadata`, `public_base_url` | **changed** | Moved to `mcp_oauth/views.py` and `config.py`. `MCP_PUBLIC_URL` is now required (HTTPS) when `DEBUG=False`; `resource` has no trailing slash (`https://<host>/mcp`). |
| `register_client`, `authorize`, `token_endpoint`, `revoke_endpoint` (PKCE S256, `select_for_update`, SHA-256 hashes) | **changed** | Moved to `mcp_oauth/views.py` with D1-D8, D10, and F1-F8 hardening. Prefix changed to `aemcp_at_` / `aemcp_rt_`. |
| `_extract_client_creds`, `_verify_client`, env-var Client ID + Secret | **changed** | Moved to `mcp_oauth/views.py`. Env-var option now enforces the same callback allowlist (D3). |
| Active human staff approval rule | **done** | Enforced via `_is_valid_human_staff()` with optional `MCP_OAUTH_USER_IS_AGENT` host hook (decoupled from any host-specific model). |
| `McpOAuthClient`, `McpOAuthCode`, `McpOAuthToken` + fresh migration | **changed** | Fresh `mcp_oauth/migrations/0001_initial.py` (did not copy `0047_mcp_oauth.py`). Extended with `is_verified_name`, `last_used_at`, `callback_host`, `previous_refresh_token_hash`, `rotated_at`, and `McpOAuthRateLimit`. |
| `create_mcp_oauth_client` management command | **changed** | Moved to `mcp_oauth/management/commands/create_mcp_oauth_client.py`; enforces `config.is_allowed_redirect_uri()` (D3) and sets `is_verified_name=True`. |
| `McpOAuthTests` and protocol tests from `RemoteMcpEndpointTests` | **changed** | Adapted to pytest in `plugin/tests/test_mcp_oauth.py` and `plugin/tests/test_mcp_http.py`, extended for D1-D12 and F1-F9. |

## B. Reused into generated server (`build_mcp` / `mcp_gen.py`)

| Item | Status | Notes / Reason |
|---|---|---|
| `_rpc_result`, `_rpc_error`, `_handle_one`, POST handling (`202`, `405`, `1 MB`, parse errors) | **done** | Reused in `_HTTP_TEMPLATE` inside `plugin/src/admineverywhere/mcp_gen.py`. |
| `_www_auth` and `401` answer | **changed** | Publishes `resource_metadata="<public_url>/.well-known/oauth-protected-resource/mcp"` (no trailing slash). |
| `_allowed_tools` allowlist idea | **done** | Configurable via `--allow-tools` / `allowed_tool_names`. |
| `TOOL_SPECS` names/query params as reference only | **skipped as code** | Per section C, tools are generated directly from OpenAPI (`schema_resources.build_tools_from_openapi`). |

## C. Excluded items

- `TOOL_SPECS` as code: **not reused**.
- `_build_subrequest` / `_invoke_tool` (in-process Django calls): **not reused**. Generated server calls the backend API over HTTPS.
- Mapping OAuth user to that user's own DRF token: **not reused**. Uses callback-host-selected agent API token + `X-Acted-By` attribution header.
- Direct `Bearer` use of ordinary staff DRF tokens on `/mcp`: **rejected** (`401`).
- Host Worker/Vite proxy and `agent_accounts.json`: **not reused**.

## D. Fixes implemented and tested

| # | Status | Verification |
|---|---|---|
| D1 | **done** | Consent CSP sets `form-action 'self' <validated-callback-origin>` (`test_d1_f2_consent_csp_allows_self_and_validated_callback_origin`). **Real browser check: UNVERIFIED.** |
| D2 | **done** | Strict callback host/path allowlist in `config.py`; consent page displays callback host and `unverified client name` badge (`test_d2_f1_callback_allowlist_and_loopback_disabled_by_default`, `test_d1_f2_...`). |
| D3 | **done** | `create_mcp_oauth_client` and env-var client both call `config.is_allowed_redirect_uri()` (`test_d3_create_client_command_and_env_option_enforce_allowlist`). |
| D4 | **done** | `/oauth/register` rate-limited via shared atomic counter and prunes unused DCR clients; `cleanup_mcp_oauth` command added (`test_d4_f6_register_rate_limit_and_unused_client_cleanup`). |
| D5 | **changed (per F3)** | Google-only clients do NOT rotate refresh tokens (expiry extended). Claude and other clients rotate with a 60s single-retry grace window (`test_d5_f3_refresh_token_per_client_type_google_vs_claude`). |
| D6 | **done** | `pre_save` signal revokes tokens on password change, deactivation, or loss of `is_staff`; `/oauth/connections/` + revoke endpoint + Django admin action added (`test_d6_tokens_revoked_on_password_change_deactivation_and_staff_loss`). |
| D7 | **done** | DB-backed atomic counter keyed by IP and username, not cleared by successful login, with `MCP_OAUTH_RATE_LIMITER` hook (`test_d7_shared_atomic_login_rate_limiter_not_cleared_by_success_and_hook`). |
| D8 | **done** | `resource` validated at authorize, token exchange, refresh, and token use (`test_d8_resource_validated_at_authorize_and_token_use`). |
| D9 | **done** | HTTP offers `2025-11-25`, `2025-06-18`, `2025-03-26` (never `2024-11-05`); batches allowed only on `2025-03-26` (`test_build_mcp_http_mode_protocol_versions_batches_origin_and_https_forwarding`). |
| D10 | **done** | Origin validated against `MCP_OAUTH_ALLOWED_ORIGINS` (plus canonical public URL); missing Origin stays allowed; no `*` wildcard (`test_d10_cors_validates_origin_and_allows_missing_origin`, HTTP MCP test). |
| D11 | **done** | `build_tools_from_openapi` generates `orders_transition` directly from OpenAPI (`expected_status`, not `expected`) (`test_d11_d12_f9_openapi_typed_tools_annotations_and_vendor_neutral`). Note: `demo-backend` `TransitionRequestSerializer` was left untouched to preserve `test_schema_drift.py` parity with the client fixture. |
| D12 | **done** | Typed JSON-Schema properties resolved from `$ref` + query params + MCP annotations (`readOnlyHint`, `destructiveHint`, `idempotentHint`, `openWorldHint`) (`test_d11_d12_f9_openapi_typed_tools_annotations_and_vendor_neutral`). |

## F. Claude & dual-app requirements

| # | Status | Notes |
|---|---|---|
| F1 | **done** | Exact `https://claude.ai/api/mcp/auth_callback` added; loopback `/callback` gated behind `MCP_OAUTH_ALLOW_LOOPBACK_CALLBACKS` (default `False`). |
| F2 | **done** | Consent CSP allows `https://claude.ai` and Google origins. **Real browser check: UNVERIFIED.** |
| F3 | **done** | Per-client-type refresh handling (rotate + 60s lost-response retry for Claude/other; extend without rotation for Google-only; invalid token returns `invalid_grant`). |
| F4 | **done** | Exact `https://<host>/mcp` with no trailing slash everywhere. |
| F5 | **done** | `401` carries `WWW-Authenticate` with `resource_metadata`; single authorization server listed. |
| F6 | **done** | Public clients (`none`) + PKCE `S256` + form-encoded token endpoint + generous DCR limit (30/300s) + unused client cleanup. |
| F7 | **done (local only)** | Discovery endpoints respond in milliseconds in local tests. **Cold-start after idle on live host: UNVERIFIED.** |
| F8 | **done** | Agent token env var selected strictly from validated `callback_host`; unmapped hosts refused. |
| F9 | **done** | Tool names, schemas, and annotations verified free of Gemini/Claude strings. |
| F10 | **partial / UNVERIFIED** | Setup guides added (`docs/CONNECT-GEMINI.md`, `docs/CONNECT-CLAUDE.md`). Live flows in Gemini and Claude apps are **UNVERIFIED**. |

## UNVERIFIED items
- Real Chromium redirect check for consent page CSP `form-action` back to Gemini and `claude.ai`.
- Full live flow (connect, read, write, refresh, revoke) in the real Gemini app.
- Full live flow (connect, read, write, refresh, revoke) in Claude (web, desktop, mobile).
- Live idle-wake latency check (<10s) against a deployed host.
