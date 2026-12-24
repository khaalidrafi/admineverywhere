/** larkAuth.ts — direct international Lark OAuth 2.0 + PKCE sign-in.
 *
 *  App-agnostic: any admineverywhere app that holds a Lark app id/secret can
 *  sign a staff member in with their own Lark account (QR, Google or email
 *  on Lark's approval page) and keep the resulting user session in the OS
 *  secure store (desktop keyring, Android Keystore vault) through secrets.ts.
 *
 *  Verified against open.larksuite.com documentation:
 *  - Authorize: GET https://accounts.larksuite.com/open-apis/authen/v1/authorize
 *      params: client_id, redirect_uri, response_type=code, scope, state,
 *              code_challenge, code_challenge_method=S256
 *  - Token exchange: POST https://open.larksuite.com/open-apis/authen/v2/oauth/token
 *      - user_access_token lifetime: ~2 hours (7200 s)
 *      - refresh_token lifetime: ~30 days (with `offline_access`), SINGLE-USE rotating
 *  - Profile: GET https://open.larksuite.com/open-apis/authen/v1/user_info
 *
 *  HTTP rides an injectable transport: the default is fetch(); a packaged
 *  Tauri app can pass its own HTTPS bridge so webview CSP/CORS never block
 *  the token exchange. Nothing secret is ever logged here.
 *
 *  The host app supplies its own Lark app id/secret (from its backend or
 *  runtime config, never hardcoded here) and chooses the scopes: the default
 *  is sign-in only (profile + refresh). Chat features are optional — pass
 *  LARK_CHAT_SCOPES (or your own list) to createLarkOAuthStart / the modal.
 */
import { deleteSecret, loadSecret, saveSecret } from "./secrets";

export const LARK_AUTHORIZE_URL = "https://accounts.larksuite.com/open-apis/authen/v1/authorize";
export const LARK_API_BASE = "https://open.larksuite.com";
export const LARK_TOKEN_URL = `${LARK_API_BASE}/open-apis/authen/v2/oauth/token`;
export const LARK_USER_INFO_URL = `${LARK_API_BASE}/open-apis/authen/v1/user_info`;

/** Sign-in only: read the member's basic profile and keep a refresh token. */
export const LARK_LOGIN_SCOPES = [
  "contact:user.base:readonly",
  "offline_access",
].join(" ");

/** Optional add-on for hosts that also read/send group chat as the member. */
export const LARK_CHAT_SCOPES = [
  "im:message.send_as_user",
  "im:message.group_msg:get_as_user",
].join(" ");

/** Default scopes for sign-in (no chat permissions requested). */
export const LARK_SCOPES = LARK_LOGIN_SCOPES;

/** Secret-store key holding the signed-in Lark user session. */
export const LARK_AUTH_SECRET_KEY = "lark.user_auth";

export interface LarkAppConfig {
  appId: string;
  appSecret: string;
}

export interface LarkUserSession {
  accessToken: string;
  refreshToken: string | null;
  expiresAt: number;
  refreshExpiresAt: number | null;
  openId: string;
  name: string;
}

export interface LarkPkceStart {
  authorizeUrl: string;
  state: string;
  codeVerifier: string;
  redirectUri: string;
}

export interface LarkHttpRequest {
  method?: "GET" | "POST";
  headers?: Record<string, string>;
  body?: string;
}

export interface LarkHttpResponse {
  ok: boolean;
  status: number;
  body: string;
}

/** Pluggable HTTP layer (default: global fetch). */
export type LarkTransport = (url: string, init?: LarkHttpRequest) => Promise<LarkHttpResponse>;

export class LarkAuthError extends Error {
  status: number;
  code: number;
  constructor(message: string, status = 0, code = 0) {
    super(message);
    this.name = "LarkAuthError";
    this.status = status;
    this.code = code;
  }
}

const defaultTransport: LarkTransport = async (url, init) => {
  const resp = await fetch(url, {
    method: init?.method ?? "GET",
    headers: init?.headers,
    body: init?.body,
  });
  return { ok: resp.ok, status: resp.status, body: await resp.text() };
};

function base64Url(bytes: Uint8Array): string {
  let bin = "";
  for (let i = 0; i < bytes.length; i++) bin += String.fromCharCode(bytes[i]);
  return btoa(bin).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
}

function randomBase64Url(byteLen: number): string {
  const bytes = new Uint8Array(byteLen);
  crypto.getRandomValues(bytes);
  return base64Url(bytes);
}

/** Generate a Lark OAuth 2.0 + PKCE (S256) authorization URL. */
export async function createLarkOAuthStart(
  appId: string,
  redirectUri: string,
  scope = LARK_LOGIN_SCOPES,
): Promise<LarkPkceStart> {
  const codeVerifier = randomBase64Url(32);
  const state = randomBase64Url(16);
  const digest = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(codeVerifier));
  const codeChallenge = base64Url(new Uint8Array(digest));
  const params = new URLSearchParams({
    client_id: appId.trim(),
    redirect_uri: redirectUri,
    response_type: "code",
    scope,
    state,
    code_challenge: codeChallenge,
    code_challenge_method: "S256",
  });
  return {
    authorizeUrl: `${LARK_AUTHORIZE_URL}?${params.toString()}`,
    state,
    codeVerifier,
    redirectUri,
  };
}

/** Extract `code` (and check `state`) from either a raw code or callback URL.
 *  When an expected state is given, a callback URL without one is refused
 *  too — a missing state must never pass the CSRF check. */
export function parseLarkCallback(input: string, expectedState: string): string {
  const trimmed = input.trim();
  if (!trimmed) throw new Error("Paste the authorization code or redirect URL from Lark.");
  if (trimmed.includes("://") || trimmed.includes("?")) {
    const url = new URL(
      trimmed.includes("://") ? trimmed : `https://callback.local/${trimmed.replace(/^\?/, "?")}`,
    );
    const err = url.searchParams.get("error");
    if (err) throw new Error(`Lark authorization refused: ${url.searchParams.get("error_description") || err}`);
    const state = url.searchParams.get("state");
    if (expectedState && state !== expectedState) {
      throw new Error("OAuth state did not match — please start Connect Lark again.");
    }
    const code = url.searchParams.get("code");
    if (!code) throw new Error("No authorization code was found in that URL.");
    return code;
  }
  return trimmed;
}

async function fetchLarkProfile(
  accessToken: string,
  transport: LarkTransport,
): Promise<{ openId: string; name: string }> {
  const resp = await transport(LARK_USER_INFO_URL, {
    headers: { Authorization: `Bearer ${accessToken}` },
  });
  const data = JSON.parse(resp.body || "{}") as Record<string, any>;
  if (!resp.ok || data.code !== 0) {
    throw new LarkAuthError(
      `Could not read the Lark profile (code ${data.code ?? resp.status}).`,
      resp.status,
      Number(data.code ?? 0),
    );
  }
  const info = data.data ?? {};
  return {
    openId: String(info.open_id ?? ""),
    name: String(info.name || info.en_name || "Team member"),
  };
}

export interface ExchangeOptions {
  now?: number;
  transport?: LarkTransport;
}

/** Exchange an authorization code + PKCE verifier for a user session and
 *  store it in the secure store (secrets.ts). */
export async function exchangeLarkCode(
  cfg: LarkAppConfig,
  code: string,
  redirectUri: string,
  codeVerifier: string,
  opts: ExchangeOptions = {},
): Promise<LarkUserSession> {
  const transport = opts.transport ?? defaultTransport;
  const now = opts.now ?? Date.now();
  const resp = await transport(LARK_TOKEN_URL, {
    method: "POST",
    headers: { "Content-Type": "application/json; charset=utf-8" },
    body: JSON.stringify({
      grant_type: "authorization_code",
      client_id: cfg.appId,
      client_secret: cfg.appSecret,
      code,
      redirect_uri: redirectUri,
      code_verifier: codeVerifier,
    }),
  });
  const data = JSON.parse(resp.body || "{}") as Record<string, unknown>;
  if (!resp.ok || (data.code !== undefined && data.code !== 0) || !data.access_token) {
    throw new LarkAuthError(
      `Lark sign-in failed (${String(data.error_description ?? data.msg ?? data.code ?? resp.status)}).`,
      resp.status,
      Number(data.code ?? 0),
    );
  }
  const accessToken = String(data.access_token);
  const expiresIn = Number(data.expires_in ?? 7200);
  const refreshExpiresIn = data.refresh_token_expires_in
    ? Number(data.refresh_token_expires_in)
    : 30 * 86_400;
  const profile = await fetchLarkProfile(accessToken, transport);
  const session: LarkUserSession = {
    accessToken,
    refreshToken: data.refresh_token ? String(data.refresh_token) : null,
    expiresAt: now + expiresIn * 1000,
    refreshExpiresAt: data.refresh_token ? now + refreshExpiresIn * 1000 : null,
    openId: profile.openId,
    name: profile.name,
  };
  await saveLarkSession(session);
  return session;
}

export async function saveLarkSession(session: LarkUserSession): Promise<void> {
  await saveSecret(LARK_AUTH_SECRET_KEY, JSON.stringify(session));
}

export async function loadLarkSession(): Promise<LarkUserSession | null> {
  const raw = await loadSecret(LARK_AUTH_SECRET_KEY);
  if (!raw) return null;
  try {
    const s = JSON.parse(raw) as LarkUserSession;
    return s?.accessToken && s?.openId ? s : null;
  } catch {
    return null;
  }
}

export async function clearLarkAuth(): Promise<void> {
  await deleteSecret(LARK_AUTH_SECRET_KEY);
}
