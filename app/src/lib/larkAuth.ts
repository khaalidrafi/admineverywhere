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
 *
 *  Token lifecycle (the part a Lark session dies without):
 *    - a session is stored with an absolute `expiresAt`;
 *    - a refresh is armed 120 s before expiry (`LARK_REFRESH_LEAD_MS`), with a
 *      1 s floor so a short TTL cannot schedule a tight loop;
 *    - refresh is single-flight per refresh token and rotates it, because
 *      Lark refresh tokens are single-use (`offline_access`);
 *    - a refused refresh (400/401/403) clears the stored session instead of
 *      leaving a dead token behind;
 *    - HTTP 429 or Lark code 99991400 backs off (Retry-After when present,
 *      otherwise exponential) and retries at most LARK_MAX_RETRIES times.
 *
 *  The engine is UI-free and dependency-injectable (`transport`, `now`,
 *  `sleep`, `setTimer`/`clearTimer`, pending-PKCE storage) so tests run
 *  deterministically with no real waiting.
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

/** Refresh this long before the access token expires. */
export const LARK_REFRESH_LEAD_MS = 120_000;
/** Floor for the refresh timer — a TTL shorter than the lead window would
 *  otherwise arm a refresh loop that never idles. */
export const LARK_MIN_REFRESH_DELAY_MS = 1_000;
/** Rate-limit retries per request (HTTP 429 or Lark code 99991400). */
export const LARK_MAX_RETRIES = 3;
export const LARK_RETRY_BASE_MS = 500;
export const LARK_RETRY_MAX_MS = 120_000;
/** Lark's "too many requests" code on open-apis responses. */
export const LARK_RATE_LIMIT_CODE = 99991400;
/** Pending PKCE round-trip entry (sessionStorage, short TTL). */
export const LARK_PENDING_KEY = "lark.oauth.pending";
export const LARK_PENDING_TTL_MS = 10 * 60_000;

export interface LarkAppConfig {
  appId: string;
  /** App secret, when the host exchanges codes directly. Leave empty when a
   *  host backend proxies the token endpoint (point `tokenUrl` at it) so the
   *  secret never ships inside the client. */
  appSecret?: string;
  /** Override the token endpoint (e.g. a host backend proxy that holds the
   *  app secret and forwards the exchange). */
  tokenUrl?: string;
  /** Override the profile endpoint. */
  userInfoUrl?: string;
}

export interface LarkUserSession {
  accessToken: string;
  refreshToken: string | null;
  expiresAt: number;
  refreshExpiresAt: number | null;
  openId: string;
  name: string;
}

/** Public session payload emitted by the login UI — exactly four fields. */
export interface LarkPublicSession {
  accessToken: string;
  refreshToken: string;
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
  /** Response headers when the transport can provide them (Retry-After). */
  headers?: Record<string, string>;
}

/** Pluggable HTTP layer (default: global fetch). */
export type LarkTransport = (url: string, init?: LarkHttpRequest) => Promise<LarkHttpResponse>;

export class LarkAuthError extends Error {
  status: number;
  code: number;
  /** Server backoff hint on a rate limit, when one was given. */
  retryAfterMs?: number;
  constructor(message: string, status = 0, code = 0, retryAfterMs?: number) {
    super(message);
    this.name = "LarkAuthError";
    this.status = status;
    this.code = code;
    this.retryAfterMs = retryAfterMs;
  }
}

const defaultTransport: LarkTransport = async (url, init) => {
  let resp: Response;
  try {
    resp = await fetch(url, {
      method: init?.method ?? "GET",
      headers: init?.headers,
      body: init?.body,
    });
  } catch (err) {
    throw new LarkAuthError(
      `Could not reach Lark (${err instanceof Error ? err.message : "network error"}).`,
      0,
      0,
    );
  }
  const headers: Record<string, string> = {};
  resp.headers?.forEach?.((value, key) => {
    headers[key.toLowerCase()] = value;
  });
  return { ok: resp.ok, status: resp.status, body: await resp.text(), headers };
};


const DISALLOWED_REDIRECT_SCHEMES = new Set(["javascript:", "data:", "vbscript:", "file:"]);
const LOOPBACK_HOSTS = new Set(["localhost", "127.0.0.1", "[::1]"]);
const TERMINAL_OAUTH_ERRORS = new Set(["invalid_grant", "invalid_token", "unauthorized_client"]);

/** Constant-time string comparison for OAuth CSRF state tokens. */
function safeEqual(a: string, b: string): boolean {
  const len = Math.max(a.length, b.length);
  let diff = a.length ^ b.length;
  for (let i = 0; i < len; i++) {
    diff |= (a.charCodeAt(i) || 0) ^ (b.charCodeAt(i) || 0);
  }
  return diff === 0;
}

function assertSafeRedirectUri(redirectUri: string): string {
  const trimmed = redirectUri.trim();
  if (!trimmed || /[\s\u0000-\u001f\u007f]/.test(trimmed)) {
    throw new LarkAuthError("Invalid OAuth redirect URI.");
  }
  let parsed: URL;
  try {
    parsed = new URL(trimmed);
  } catch {
    throw new LarkAuthError("Invalid OAuth redirect URI.");
  }
  if (DISALLOWED_REDIRECT_SCHEMES.has(parsed.protocol.toLowerCase())) {
    throw new LarkAuthError(`Disallowed OAuth redirect URI scheme (${parsed.protocol}).`);
  }
  return trimmed;
}

function assertSafeEndpointUrl(rawUrl: string, label: string): string {
  const trimmed = rawUrl.trim();
  let parsed: URL;
  try {
    parsed = new URL(trimmed);
  } catch {
    throw new LarkAuthError(`Invalid ${label} URL.`);
  }
  const proto = parsed.protocol.toLowerCase();
  const host = parsed.hostname.toLowerCase();
  if (proto !== "https:" && !(proto === "http:" && LOOPBACK_HOSTS.has(host))) {
    throw new LarkAuthError(`${label} URL must use https:// (got ${parsed.protocol}).`);
  }
  return trimmed;
}

function positiveSeconds(raw: unknown, fallback: number): number {
  const n = Number(raw);
  return Number.isFinite(n) && n > 0 ? n : fallback;
}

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

/* ------------------------------------------------------------------ */
/* Rate limiting (HTTP 429 / Lark 99991400)                            */
/* ------------------------------------------------------------------ */

function headerValue(resp: LarkHttpResponse, name: string): string | null {
  const headers = resp.headers;
  if (!headers) return null;
  const want = name.toLowerCase();
  for (const [key, value] of Object.entries(headers)) {
    if (key.toLowerCase() === want) return value;
  }
  return null;
}

/** Parse a Retry-After value: delay-seconds or an HTTP-date. */
export function parseRetryAfterMs(value: string | null | undefined, now = Date.now()): number | null {
  if (!value) return null;
  const trimmed = value.trim();
  if (!trimmed) return null;
  if (/^\d+$/.test(trimmed)) return Math.max(0, Number(trimmed) * 1000);
  const at = Date.parse(trimmed);
  if (Number.isNaN(at)) return null;
  return Math.max(0, at - now);
}

/** Delay before retry `attempt` (0-based): the server's hint when given,
 *  otherwise exponential backoff, always capped at `maxMs`. */
export function retryDelayMs(
  attempt: number,
  opts: { retryAfterMs?: number | null; baseMs?: number; maxMs?: number } = {},
): number {
  const cap = opts.maxMs ?? LARK_RETRY_MAX_MS;
  if (opts.retryAfterMs !== null && opts.retryAfterMs !== undefined) {
    return Math.min(cap, Math.max(0, opts.retryAfterMs));
  }
  const base = opts.baseMs ?? LARK_RETRY_BASE_MS;
  return Math.min(cap, base * 2 ** attempt);
}

interface RetryOptions {
  maxRetries?: number;
  baseMs?: number;
  maxMs?: number;
  sleep?: (ms: number) => Promise<void>;
  now?: number;
}

const defaultSleep = (ms: number): Promise<void> =>
  new Promise((resolve) => setTimeout(resolve, ms));

/** Send one request, retrying 429 / 99991400 with backoff. A non-retryable
 *  response is returned as-is (with its parsed JSON) for the caller to grade;
 *  exhausting the retry budget surfaces `rate_limited` with the hint. */
async function sendWithRetry(
  transport: LarkTransport,
  url: string,
  init: LarkHttpRequest | undefined,
  opts: RetryOptions = {},
): Promise<{ resp: LarkHttpResponse; data: Record<string, any> }> {
  const maxRetries = opts.maxRetries ?? LARK_MAX_RETRIES;
  const sleep = opts.sleep ?? defaultSleep;
  let attempt = 0;

  for (;;) {
    const resp = await transport(url, init);
    let data: Record<string, any> = {};
    try {
      data = JSON.parse(resp.body || "{}") as Record<string, any>;
    } catch {
      data = {};
    }
    const rateLimited = resp.status === 429 || Number(data?.code) === LARK_RATE_LIMIT_CODE;
    if (!rateLimited) return { resp, data };

    const retryAfterMs = parseRetryAfterMs(headerValue(resp, "retry-after"), opts.now ?? Date.now());
    if (attempt >= maxRetries) {
      throw new LarkAuthError(
        "Lark is rate-limiting sign-in requests — try again in a moment.",
        resp.status,
        LARK_RATE_LIMIT_CODE,
        retryAfterMs ?? undefined,
      );
    }
    await sleep(retryDelayMs(attempt, { retryAfterMs, baseMs: opts.baseMs, maxMs: opts.maxMs }));
    attempt += 1;
  }
}

function retryOptions(opts: RetryOptions): RetryOptions {
  return {
    maxRetries: opts.maxRetries,
    baseMs: opts.baseMs,
    maxMs: opts.maxMs,
    sleep: opts.sleep,
    now: opts.now,
  };
}

/* ------------------------------------------------------------------ */
/* PKCE start + callback parsing                                       */
/* ------------------------------------------------------------------ */

/** Generate a Lark OAuth 2.0 + PKCE (S256) authorization URL. */
export async function createLarkOAuthStart(
  appId: string,
  redirectUri: string,
  scope = LARK_LOGIN_SCOPES,
): Promise<LarkPkceStart> {
  const safeRedirect = assertSafeRedirectUri(redirectUri);
  const codeVerifier = randomBase64Url(32);
  const state = randomBase64Url(16);
  const digest = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(codeVerifier));
  const codeChallenge = base64Url(new Uint8Array(digest));
  const params = new URLSearchParams({
    client_id: appId.trim(),
    redirect_uri: safeRedirect,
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
    redirectUri: safeRedirect,
  };
}

/** Extract `code` (and check `state`) from either a raw code or callback URL.
 *  When an expected state is given, a callback URL without one is refused
 *  too — a missing state must never pass the CSRF check. */
export function parseLarkCallback(input: string, expectedState: string): string {
  const trimmed = input.trim();
  if (!trimmed) throw new Error("Paste the authorization code or redirect URL from Lark.");
  if (trimmed.includes("://") || trimmed.includes("?")) {
    let url: URL;
    try {
      url = new URL(
        trimmed.includes("://") ? trimmed : `https://callback.local/${trimmed.replace(/^\?/, "?")}`,
      );
    } catch {
      throw new Error("Could not parse the pasted callback URL.");
    }
    const err = url.searchParams.get("error");
    if (err) throw new Error(`Lark authorization refused: ${url.searchParams.get("error_description") || err}`);
    const state = url.searchParams.get("state");
    if (expectedState && (!state || !safeEqual(state, expectedState))) {
      throw new Error("OAuth state did not match — please start Connect Lark again.");
    }
    const code = url.searchParams.get("code");
    if (!code) throw new Error("No authorization code was found in that URL.");
    return code;
  }
  return trimmed;
}

/* ------------------------------------------------------------------ */
/* Pending PKCE round-trip (survives the redirect reload)              */
/* ------------------------------------------------------------------ */

export interface StorageLike {
  getItem(key: string): string | null;
  setItem(key: string, value: string): void;
  removeItem(key: string): void;
}

export interface PendingStart extends LarkPkceStart {
  startedAt: number;
}

export interface PendingStorageOptions {
  /** `null` disables persistence (e.g. a host that keeps its own state). */
  storage?: StorageLike | null;
  now?: number;
}

function defaultStorage(): StorageLike | null {
  try {
    return typeof sessionStorage !== "undefined" ? sessionStorage : null;
  } catch {
    return null;
  }
}

/** Keep the in-flight PKCE state + verifier for the redirect round-trip.
 *  The verifier never leaves this device and is deleted as soon as it is
 *  spent (or after LARK_PENDING_TTL_MS). */
export function savePendingStart(start: LarkPkceStart, opts: PendingStorageOptions = {}): void {
  const storage = opts.storage === undefined ? defaultStorage() : opts.storage;
  if (!storage) return;
  try {
    storage.setItem(
      LARK_PENDING_KEY,
      JSON.stringify({ ...start, startedAt: opts.now ?? Date.now() }),
    );
  } catch {
    /* private mode / quota — the in-memory start still works */
  }
}

export function loadPendingStart(opts: PendingStorageOptions = {}): PendingStart | null {
  const storage = opts.storage === undefined ? defaultStorage() : opts.storage;
  if (!storage) return null;
  const raw = storage.getItem(LARK_PENDING_KEY);
  if (!raw) return null;
  try {
    const parsed = JSON.parse(raw) as Partial<PendingStart>;
    const complete =
      typeof parsed.state === "string" &&
      typeof parsed.codeVerifier === "string" &&
      typeof parsed.redirectUri === "string" &&
      typeof parsed.authorizeUrl === "string";
    if (!complete) {
      storage.removeItem(LARK_PENDING_KEY);
      return null;
    }
    const now = opts.now ?? Date.now();
    if (typeof parsed.startedAt === "number" && now - parsed.startedAt > LARK_PENDING_TTL_MS) {
      storage.removeItem(LARK_PENDING_KEY);
      return null;
    }
    return parsed as PendingStart;
  } catch {
    storage.removeItem(LARK_PENDING_KEY);
    return null;
  }
}

export function clearPendingStart(opts: PendingStorageOptions = {}): void {
  const storage = opts.storage === undefined ? defaultStorage() : opts.storage;
  if (!storage) return;
  storage.removeItem(LARK_PENDING_KEY);
}

/* ------------------------------------------------------------------ */
/* Profile + code exchange                                             */
/* ------------------------------------------------------------------ */

async function fetchLarkProfile(
  accessToken: string,
  transport: LarkTransport,
  cfg: LarkAppConfig,
  opts: ExchangeOptions = {},
): Promise<{ openId: string; name: string }> {
  const url = assertSafeEndpointUrl(cfg.userInfoUrl ?? LARK_USER_INFO_URL, "Lark profile");
  const { resp, data } = await sendWithRetry(
    transport,
    url,
    { headers: { Authorization: `Bearer ${accessToken}` } },
    retryOptions({ ...opts, now: opts.now }),
  );
  if (!resp.ok || data.code !== 0) {
    throw new LarkAuthError(
      `Could not read the Lark profile (code ${data.code ?? resp.status}).`,
      resp.status,
      Number(data.code ?? 0),
    );
  }
  const info = data.data ?? {};
  const openId = String(info.open_id ?? "").trim();
  if (!openId) {
    throw new LarkAuthError("Could not read the Lark profile (missing open_id).", resp.status, Number(data.code ?? 0));
  }
  return {
    openId,
    name: String(info.name || info.en_name || "Team member"),
  };
}

export interface ExchangeOptions {
  now?: number;
  transport?: LarkTransport;
  sleep?: (ms: number) => Promise<void>;
  maxRetries?: number;
  baseMs?: number;
  maxMs?: number;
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
  const tokenUrl = assertSafeEndpointUrl(cfg.tokenUrl ?? LARK_TOKEN_URL, "Lark token");
  const body: Record<string, string> = {
    grant_type: "authorization_code",
    client_id: cfg.appId,
    code,
    redirect_uri: redirectUri,
    code_verifier: codeVerifier,
  };
  if (cfg.appSecret) body.client_secret = cfg.appSecret;

  const { resp, data } = await sendWithRetry(
    transport,
    tokenUrl,
    {
      method: "POST",
      headers: { "Content-Type": "application/json; charset=utf-8" },
      body: JSON.stringify(body),
    },
    retryOptions({ ...opts, now }),
  );
  if (!resp.ok || (data.code !== undefined && data.code !== 0) || !data.access_token) {
    throw new LarkAuthError(
      `Lark sign-in failed (${String(data.error_description ?? data.msg ?? data.code ?? resp.status)}).`,
      resp.status,
      Number(data.code ?? 0),
    );
  }
  const accessToken = String(data.access_token);
  const expiresIn = positiveSeconds(data.expires_in, 7200);
  const refreshExpiresIn = positiveSeconds(data.refresh_token_expires_in, 30 * 86_400);
  const profile = await fetchLarkProfile(accessToken, transport, cfg, { ...opts, now });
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

/** Finish a sign-in from a callback URL already in the page location (the
 *  redirect round-trip a web host gets). Returns null when the URL carries
 *  no OAuth callback at all; refuses a missing/mismatched pending state. */
export async function completeLarkCallbackFromUrl(
  cfg: LarkAppConfig,
  href: string,
  opts: ExchangeOptions & { pending?: LarkPkceStart | null } = {},
): Promise<LarkUserSession | null> {
  let url: URL;
  try {
    url = new URL(href);
  } catch {
    return null;
  }
  const error = url.searchParams.get("error");
  const code = url.searchParams.get("code");
  if (!error && !code) return null;

  const pending = opts.pending ?? loadPendingStart();
  if (!pending) {
    throw new LarkAuthError("No Lark sign-in is pending here — start Connect Lark again.");
  }
  const state = url.searchParams.get("state");
  if (!state || !safeEqual(state, pending.state)) {
    throw new LarkAuthError("OAuth state did not match — please start Connect Lark again.");
  }
  if (error) {
    clearPendingStart();
    throw new LarkAuthError(
      `Lark authorization refused: ${url.searchParams.get("error_description") || error}`,
    );
  }
  try {
    return await exchangeLarkCode(
      cfg,
      code as string,
      pending.redirectUri,
      pending.codeVerifier,
      opts,
    );
  } finally {
    clearPendingStart();
  }
}

/* ------------------------------------------------------------------ */
/* Session store                                                       */
/* ------------------------------------------------------------------ */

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

/** Exactly the four public fields the login UI hands to its host. */
export function toPublicLarkSession(session: LarkUserSession): LarkPublicSession {
  return {
    accessToken: session.accessToken,
    refreshToken: session.refreshToken ?? "",
    openId: session.openId,
    name: session.name,
  };
}

/* ------------------------------------------------------------------ */
/* Token lifecycle: refresh, rotation, pre-expiry scheduling           */
/* ------------------------------------------------------------------ */

export interface RefreshOptions extends ExchangeOptions {
  /** Session to refresh; defaults to the one in the secure store. */
  session?: LarkUserSession | null;
  /** Persist the rotated session to the secure store (default true). */
  persist?: boolean;
}

/** Single-flight registry: concurrent callers for the same refresh token
 *  share one request (a second POST would burn the single-use token). */
const refreshInFlight = new Map<string, Promise<LarkUserSession>>();

/** Exchange the stored single-use refresh token for a fresh session.
 *  Lark rotates the refresh token on every use; the new one is stored and
 *  the old one is only kept when Lark omits a replacement. */
export async function refreshLarkSession(
  cfg: LarkAppConfig,
  opts: RefreshOptions = {},
): Promise<LarkUserSession> {
  const current = opts.session ?? (await loadLarkSession());
  if (!current) throw new LarkAuthError("No Lark session is stored — sign in again.");
  if (!current.refreshToken) throw new LarkAuthError("Lark did not issue a refresh token — sign in again.");

  const now = opts.now ?? Date.now();
  if (current.refreshExpiresAt !== null && now >= current.refreshExpiresAt) {
    if (opts.persist !== false) await clearLarkAuth();
    throw new LarkAuthError("Your Lark session has expired — sign in again.");
  }

  const key = `${cfg.appId}:${current.refreshToken}`;
  const inflight = refreshInFlight.get(key);
  if (inflight) return inflight;

  const run = (async (): Promise<LarkUserSession> => {
    const transport = opts.transport ?? defaultTransport;
    const tokenUrl = assertSafeEndpointUrl(cfg.tokenUrl ?? LARK_TOKEN_URL, "Lark token");
    const body: Record<string, string> = {
      grant_type: "refresh_token",
      client_id: cfg.appId,
      refresh_token: current.refreshToken as string,
    };
    if (cfg.appSecret) body.client_secret = cfg.appSecret;

    const { resp, data } = await sendWithRetry(
      transport,
      tokenUrl,
      {
        method: "POST",
        headers: { "Content-Type": "application/json; charset=utf-8" },
        body: JSON.stringify(body),
      },
      retryOptions({ ...opts, now }),
    );

    if (!resp.ok || (data.code !== undefined && data.code !== 0) || !data.access_token) {
      // A refused refresh (invalid_grant, revoked grant, expired token) means
      // the stored session can never work again — drop it rather than let the
      // app keep presenting a dead token.
      const errKey = String(data.error ?? "").toLowerCase();
      if (opts.persist !== false && ([400, 401, 403].includes(resp.status) || TERMINAL_OAUTH_ERRORS.has(errKey))) {
        await clearLarkAuth();
      }
      throw new LarkAuthError(
        `Could not refresh the Lark session (${String(data.error_description ?? data.msg ?? data.code ?? resp.status)}).`,
        resp.status,
        Number(data.code ?? 0),
      );
    }

    const expiresIn = positiveSeconds(data.expires_in, 7200);
    const refreshExpiresIn = data.refresh_token_expires_in
      ? positiveSeconds(data.refresh_token_expires_in, 30 * 86_400)
      : null;
    const next: LarkUserSession = {
      accessToken: String(data.access_token),
      refreshToken: data.refresh_token ? String(data.refresh_token) : current.refreshToken,
      expiresAt: now + expiresIn * 1000,
      refreshExpiresAt: data.refresh_token
        ? now + (refreshExpiresIn ?? 30 * 86_400) * 1000
        : current.refreshExpiresAt,
      openId: current.openId,
      name: current.name,
    };
    if (opts.persist !== false) await saveLarkSession(next);
    return next;
  })();

  refreshInFlight.set(key, run);
  try {
    return await run;
  } finally {
    refreshInFlight.delete(key);
  }
}

export interface EnsureOptions extends RefreshOptions {
  /** Refresh when less than this much lifetime remains (default 120 s). */
  leadMs?: number;
}

/** Read-side guard: hand back a usable session, refreshing it when it is
 *  inside the pre-expiry window. Returns null when there is nothing to
 *  refresh (no session, no refresh token, or the refresh grant expired). */
export async function ensureFreshLarkSession(
  cfg: LarkAppConfig,
  opts: EnsureOptions = {},
): Promise<LarkUserSession | null> {
  const now = opts.now ?? Date.now();
  const lead = opts.leadMs ?? LARK_REFRESH_LEAD_MS;
  const session = opts.session ?? (await loadLarkSession());
  if (!session) return null;
  if (session.expiresAt - now > lead) return session;
  if (!session.refreshToken) {
    if (opts.persist !== false) await clearLarkAuth();
    return null;
  }
  if (session.refreshExpiresAt !== null && now >= session.refreshExpiresAt) {
    if (opts.persist !== false) await clearLarkAuth();
    return null;
  }
  return refreshLarkSession(cfg, { ...opts, session });
}

export interface RefreshScheduleOptions extends RefreshOptions {
  leadMs?: number;
  minDelayMs?: number;
  onSession?: (session: LarkUserSession) => void;
  onError?: (err: unknown) => void;
  setTimer?: (fn: () => void, ms: number) => unknown;
  clearTimer?: (id: unknown) => void;
}

/** Arm a refresh 120 s before expiry and re-arm after every rotation.
 *  `stop()` cancels the pending timer and ignores any in-flight result. */
export function scheduleLarkRefresh(
  session: LarkUserSession,
  cfg: LarkAppConfig,
  opts: RefreshScheduleOptions = {},
): { stop: () => void } {
  const setTimer = opts.setTimer ?? ((fn: () => void, ms: number) => setTimeout(fn, ms));
  const clearTimer =
    opts.clearTimer ?? ((id: unknown) => clearTimeout(id as ReturnType<typeof setTimeout>));
  const lead = opts.leadMs ?? LARK_REFRESH_LEAD_MS;
  const floor = opts.minDelayMs ?? LARK_MIN_REFRESH_DELAY_MS;

  let stopped = false;
  let timer: unknown = null;
  let current = session;

  const arm = (): void => {
    if (stopped) return;
    const now = opts.now ?? Date.now();
    const delay = Math.max(floor, current.expiresAt - lead - now);
    timer = setTimer(() => {
      void fire();
    }, delay);
  };

  const fire = async (): Promise<void> => {
    if (stopped) return;
    try {
      const next = await refreshLarkSession(cfg, { ...opts, session: current });
      if (stopped) return;
      current = next;
      opts.onSession?.(next);
      arm();
    } catch (err) {
      if (stopped) return;
      opts.onError?.(err);
    }
  };

  arm();
  return {
    stop: () => {
      stopped = true;
      if (timer !== null) clearTimer(timer);
      timer = null;
    },
  };
}
