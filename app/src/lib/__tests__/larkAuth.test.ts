/** larkAuth.ts — generic direct Lark OAuth 2.0 + PKCE sign-in helpers. */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  LARK_AUTH_SECRET_KEY,
  LARK_AUTHORIZE_URL,
  LARK_CHAT_SCOPES,
  LARK_LOGIN_SCOPES,
  LARK_SCOPES,
  LARK_TOKEN_URL,
  LARK_USER_INFO_URL,
  LarkAuthError,
  clearLarkAuth,
  createLarkOAuthStart,
  exchangeLarkCode,
  loadLarkSession,
  parseLarkCallback,
  type LarkHttpResponse,
  type LarkTransport,
  type LarkUserSession,
  LARK_MAX_RETRIES,
  LARK_PENDING_KEY,
  LARK_PENDING_TTL_MS,
  LARK_REFRESH_LEAD_MS,
  clearPendingStart,
  completeLarkCallbackFromUrl,
  ensureFreshLarkSession,
  loadPendingStart,
  parseRetryAfterMs,
  refreshLarkSession,
  retryDelayMs,
  saveLarkSession,
  savePendingStart,
  scheduleLarkRefresh,
  toPublicLarkSession,
} from "../larkAuth";

const CFG = { appId: "cli_test", appSecret: "sec_test" };
const REDIRECT = "http://localhost:5173/lark-callback";

function jsonResp(data: unknown, status = 200): LarkHttpResponse {
  return { ok: status >= 200 && status < 300, status, body: JSON.stringify(data) };
}

beforeEach(() => {
  localStorage.clear();
  sessionStorage.clear();
  vi.spyOn(console, "warn").mockImplementation(() => {});
});

afterEach(() => {
  vi.restoreAllMocks();
  localStorage.clear();
  sessionStorage.clear();
});

describe("createLarkOAuthStart", () => {
  it("builds the authorize URL with PKCE S256, state and default scopes", async () => {
    const start = await createLarkOAuthStart(" cli_test ", REDIRECT);
    expect(start.authorizeUrl.startsWith(`${LARK_AUTHORIZE_URL}?`)).toBe(true);
    const params = new URL(start.authorizeUrl).searchParams;
    expect(params.get("client_id")).toBe("cli_test");
    expect(params.get("redirect_uri")).toBe(REDIRECT);
    expect(params.get("response_type")).toBe("code");
    expect(params.get("scope")).toBe(LARK_LOGIN_SCOPES);
    expect(params.get("code_challenge_method")).toBe("S256");
    expect(params.get("state")).toBe(start.state);
    expect(params.get("code_challenge")).toMatch(/^[A-Za-z0-9_-]{43}$/);
    expect(start.codeVerifier).toMatch(/^[A-Za-z0-9_-]{43}$/);
    expect(start.redirectUri).toBe(REDIRECT);
  });

  it("derives the challenge as base64url(SHA-256(verifier))", async () => {
    const start = await createLarkOAuthStart("cli_test", REDIRECT);
    const digest = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(start.codeVerifier));
    const expected = btoa(String.fromCharCode(...new Uint8Array(digest)))
      .replace(/\+/g, "-")
      .replace(/\//g, "_")
      .replace(/=+$/, "");
    expect(new URL(start.authorizeUrl).searchParams.get("code_challenge")).toBe(expected);
  });

  it("asks for sign-in scopes only by default; chat scopes are opt-in", async () => {
    const login = await createLarkOAuthStart("cli_test", REDIRECT);
    const loginScope = new URL(login.authorizeUrl).searchParams.get("scope") ?? "";
    expect(loginScope).toBe(LARK_SCOPES);
    expect(loginScope).not.toMatch(/im:message/);
    expect(loginScope).toContain("offline_access");

    const chat = await createLarkOAuthStart("cli_test", REDIRECT, LARK_CHAT_SCOPES);
    const chatScope = new URL(chat.authorizeUrl).searchParams.get("scope") ?? "";
    expect(chatScope).toContain("im:message.send_as_user");
    expect(chatScope).toContain("im:message.group_msg:get_as_user");
  });

  it("starts a fresh state and verifier each time and accepts a custom scope", async () => {
    const a = await createLarkOAuthStart("cli_test", REDIRECT, "contact:user.base:readonly");
    const b = await createLarkOAuthStart("cli_test", REDIRECT, "contact:user.base:readonly");
    expect(a.state).not.toBe(b.state);
    expect(a.codeVerifier).not.toBe(b.codeVerifier);
    expect(new URL(a.authorizeUrl).searchParams.get("scope")).toBe("contact:user.base:readonly");
  });
});

describe("parseLarkCallback", () => {
  it("accepts a raw authorization code", () => {
    expect(parseLarkCallback("  code-123  ", "st")).toBe("code-123");
  });

  it("extracts the code from a redirect URL when the state matches", () => {
    expect(parseLarkCallback(`${REDIRECT}?code=code-1&state=st`, "st")).toBe("code-1");
    expect(parseLarkCallback("?code=code-2&state=st", "st")).toBe("code-2");
  });

  it("refuses a mismatched state", () => {
    expect(() => parseLarkCallback(`${REDIRECT}?code=code-1&state=other`, "st")).toThrow(/state did not match/);
  });

  it("refuses a redirect URL with no state at all when one is expected", () => {
    expect(() => parseLarkCallback(`${REDIRECT}?code=code-1`, "st")).toThrow(/state did not match/);
  });

  it("surfaces an error returned by Lark", () => {
    expect(() => parseLarkCallback(`${REDIRECT}?error=access_denied&error_description=User%20said%20no`, "st")).toThrow(
      /Lark authorization refused: User said no/,
    );
  });

  it("refuses an empty paste or a URL with no code", () => {
    expect(() => parseLarkCallback("   ", "st")).toThrow(/Paste the authorization code/);
    expect(() => parseLarkCallback(`${REDIRECT}?state=st`, "st")).toThrow(/No authorization code/);
  });
});

describe("exchangeLarkCode", () => {
  it("exchanges the code, reads the profile, and stores the session in the secure store", async () => {
    const calls: Array<{ url: string; init: any }> = [];
    const transport: LarkTransport = async (url, init) => {
      calls.push({ url, init });
      if (url === LARK_TOKEN_URL) {
        return jsonResp({ code: 0, access_token: "u-1", refresh_token: "ur-1", expires_in: 7200 });
      }
      return jsonResp({ code: 0, data: { open_id: "ou_1", name: "Nadia" } });
    };

    const session = await exchangeLarkCode(CFG, "code-1", REDIRECT, "verifier-1", {
      transport,
      now: 1_000_000,
    });

    expect(session).toEqual({
      accessToken: "u-1",
      refreshToken: "ur-1",
      expiresAt: 1_000_000 + 7200 * 1000,
      refreshExpiresAt: 1_000_000 + 30 * 86_400 * 1000,
      openId: "ou_1",
      name: "Nadia",
    });

    expect(calls[0].url).toBe(LARK_TOKEN_URL);
    expect(calls[0].init.method).toBe("POST");
    expect(JSON.parse(calls[0].init.body)).toEqual({
      grant_type: "authorization_code",
      client_id: "cli_test",
      client_secret: "sec_test",
      code: "code-1",
      redirect_uri: REDIRECT,
      code_verifier: "verifier-1",
    });
    expect(calls[1].url).toBe(LARK_USER_INFO_URL);
    expect(calls[1].init.headers.Authorization).toBe("Bearer u-1");

    const stored = await loadLarkSession();
    expect(stored).toEqual(session);
    expect(localStorage.getItem(`dad.secret.${LARK_AUTH_SECRET_KEY}`)).toContain("u-1");
  });

  it("uses the fetch transport by default", async () => {
    const fetchMock = vi.fn(async (url: string) =>
      url === LARK_TOKEN_URL
        ? { ok: true, status: 200, text: async () => JSON.stringify({ code: 0, access_token: "u-f" }) }
        : { ok: true, status: 200, text: async () => JSON.stringify({ code: 0, data: { open_id: "ou_f", name: "F" } }) },
    );
    vi.stubGlobal("fetch", fetchMock);
    const session = await exchangeLarkCode(CFG, "code-f", REDIRECT, "verifier-f");
    expect(session.accessToken).toBe("u-f");
    expect(fetchMock).toHaveBeenCalledTimes(2);
    vi.unstubAllGlobals();
  });

  it("throws LarkAuthError and stores nothing when Lark refuses the code", async () => {
    const transport: LarkTransport = async () =>
      jsonResp({ code: 20003, error_description: "invalid code" }, 400);
    await expect(
      exchangeLarkCode(CFG, "bad", REDIRECT, "verifier-1", { transport }),
    ).rejects.toBeInstanceOf(LarkAuthError);
    expect(await loadLarkSession()).toBeNull();
  });

  it("throws when the profile read fails", async () => {
    const transport: LarkTransport = async (url) =>
      url === LARK_TOKEN_URL
        ? jsonResp({ code: 0, access_token: "u-1" })
        : jsonResp({ code: 99991663, msg: "token expired" });
    await expect(
      exchangeLarkCode(CFG, "code-1", REDIRECT, "verifier-1", { transport }),
    ).rejects.toThrow(/Lark profile/);
    expect(await loadLarkSession()).toBeNull();
  });
});

describe("session storage", () => {
  it("loads null for a missing or malformed session", async () => {
    expect(await loadLarkSession()).toBeNull();
    localStorage.setItem(`dad.secret.${LARK_AUTH_SECRET_KEY}`, "not json");
    expect(await loadLarkSession()).toBeNull();
    localStorage.setItem(`dad.secret.${LARK_AUTH_SECRET_KEY}`, JSON.stringify({ name: "no token" }));
    expect(await loadLarkSession()).toBeNull();
  });

  it("clears the stored session", async () => {
    localStorage.setItem(
      `dad.secret.${LARK_AUTH_SECRET_KEY}`,
      JSON.stringify({ accessToken: "u", openId: "ou", name: "N" }),
    );
    expect(await loadLarkSession()).not.toBeNull();
    await clearLarkAuth();
    expect(await loadLarkSession()).toBeNull();
  });
});


/* ------------------------------------------------------------------ */
/* Token lifecycle: refresh, rotation, pre-expiry scheduling           */
/* ------------------------------------------------------------------ */

const CFG_JSON = { appId: "cli_test", appSecret: "sec_test" };

function storedSession(overrides: Partial<LarkUserSession> = {}): LarkUserSession {
  return {
    accessToken: "u-1",
    refreshToken: "ur-1",
    expiresAt: 1_000_000 + 7200 * 1000,
    refreshExpiresAt: 1_000_000 + 30 * 86_400 * 1000,
    openId: "ou_1",
    name: "Nadia",
    ...overrides,
  };
}

function refreshTransport(
  payload: unknown,
  status = 200,
  seen?: Array<Record<string, any>>,
): LarkTransport {
  return vi.fn<LarkTransport>(async (url, init) => {
    if (url === LARK_TOKEN_URL) {
      seen?.push(JSON.parse(String(init?.body)));
      return jsonResp(payload, status);
    }
    return jsonResp({ code: 0, data: { open_id: "ou_1", name: "Nadia" } });
  });
}

describe("refreshLarkSession", () => {
  it("exchanges the single-use refresh token and stores the rotated session", async () => {
    await saveLarkSession(storedSession());
    const seen: Array<Record<string, any>> = [];
    const transport = refreshTransport(
      {
        code: 0,
        access_token: "u-2",
        refresh_token: "ur-2",
        expires_in: 7200,
        refresh_token_expires_in: 2_592_000,
      },
      200,
      seen,
    );

    const next = await refreshLarkSession(CFG_JSON, { transport, now: 2_000_000 });

    expect(seen).toHaveLength(1);
    expect(seen[0]).toEqual({
      grant_type: "refresh_token",
      client_id: "cli_test",
      client_secret: "sec_test",
      refresh_token: "ur-1",
    });
    expect(next).toEqual({
      accessToken: "u-2",
      refreshToken: "ur-2",
      expiresAt: 2_000_000 + 7200 * 1000,
      refreshExpiresAt: 2_000_000 + 2_592_000 * 1000,
      openId: "ou_1",
      name: "Nadia",
    });
    expect(await loadLarkSession()).toEqual(next);
  });

  it("keeps the old refresh token when Lark does not rotate it", async () => {
    await saveLarkSession(storedSession());
    const transport = refreshTransport({ code: 0, access_token: "u-2", expires_in: 3600 });
    const next = await refreshLarkSession(CFG_JSON, { transport, now: 2_000_000 });
    expect(next.refreshToken).toBe("ur-1");
    expect(next.refreshExpiresAt).toBe(storedSession().refreshExpiresAt);
    expect(next.expiresAt).toBe(2_000_000 + 3600 * 1000);
  });

  it("clears the stored session when Lark refuses the refresh grant", async () => {
    await saveLarkSession(storedSession());
    const transport = refreshTransport(
      { code: 20003, error: "invalid_grant", msg: "invalid refresh token" },
      400,
    );
    await expect(refreshLarkSession(CFG_JSON, { transport, now: 2_000_000 })).rejects.toBeInstanceOf(
      LarkAuthError,
    );
    expect(await loadLarkSession()).toBeNull();
  });

  it("refuses to refresh past the refresh-token expiry and clears it", async () => {
    await saveLarkSession(storedSession({ refreshExpiresAt: 1_500_000 }));
    const transport = vi.fn<LarkTransport>();
    await expect(refreshLarkSession(CFG_JSON, { transport, now: 2_000_000 })).rejects.toThrow(
      /expired/,
    );
    expect(transport).not.toHaveBeenCalled();
    expect(await loadLarkSession()).toBeNull();
  });

  it("throws when there is no session or no refresh token to spend", async () => {
    await expect(refreshLarkSession(CFG_JSON, { now: 1_000 })).rejects.toThrow(/No Lark session/);
    await saveLarkSession(storedSession({ refreshToken: null }));
    await expect(refreshLarkSession(CFG_JSON, { now: 1_000 })).rejects.toThrow(/refresh token/);
  });
});

describe("ensureFreshLarkSession", () => {
  it("returns the stored session untouched when more than 120s remain", async () => {
    const session = storedSession({ expiresAt: 1_000_000 + LARK_REFRESH_LEAD_MS + 1 });
    await saveLarkSession(session);
    const transport = vi.fn<LarkTransport>();
    const fresh = await ensureFreshLarkSession(CFG_JSON, { transport, now: 1_000_000 });
    expect(fresh).toEqual(session);
    expect(transport).not.toHaveBeenCalled();
  });

  it("refreshes inside the 120s pre-expiry window", async () => {
    await saveLarkSession(storedSession({ expiresAt: 1_000_000 + 60_000 }));
    const transport = refreshTransport({
      code: 0,
      access_token: "u-2",
      refresh_token: "ur-2",
      expires_in: 7200,
    });
    const fresh = await ensureFreshLarkSession(CFG_JSON, { transport, now: 1_000_000 });
    expect(fresh?.accessToken).toBe("u-2");
    expect(vi.mocked(transport)).toHaveBeenCalledTimes(1);
  });

  it("shares one refresh between concurrent callers (single-flight)", async () => {
    await saveLarkSession(storedSession({ expiresAt: 1_000_000 + 10_000 }));
    let resolveTransport: ((value: LarkHttpResponse) => void) | null = null;
    const transport = vi.fn<LarkTransport>(
      () =>
        new Promise<LarkHttpResponse>((resolve) => {
          resolveTransport = resolve;
        }),
    );
    const first = ensureFreshLarkSession(CFG_JSON, { transport, now: 1_000_000 });
    const second = ensureFreshLarkSession(CFG_JSON, { transport, now: 1_000_000 });
    await vi.waitFor(() => expect(resolveTransport).not.toBeNull());
    resolveTransport!(jsonResp({ code: 0, access_token: "u-2", refresh_token: "ur-2", expires_in: 7200 }));
    const [a, b] = await Promise.all([first, second]);
    expect(transport).toHaveBeenCalledTimes(1);
    expect(a?.accessToken).toBe("u-2");
    expect(b?.accessToken).toBe("u-2");
  });

  it("returns null and clears a session that has no refresh token left", async () => {
    await saveLarkSession(storedSession({ refreshToken: null, expiresAt: 1_000_000 + 10_000 }));
    const transport = vi.fn<LarkTransport>();
    const fresh = await ensureFreshLarkSession(CFG_JSON, { transport, now: 1_000_000 });
    expect(fresh).toBeNull();
    expect(transport).not.toHaveBeenCalled();
    expect(await loadLarkSession()).toBeNull();
  });

  it("returns null for an empty store", async () => {
    expect(await ensureFreshLarkSession(CFG_JSON, { now: 1_000 })).toBeNull();
  });
});

describe("scheduleLarkRefresh", () => {
  it("arms 120s before expiry, rotates, and re-arms on the new session", async () => {
    const timers: Array<{ fn: () => void; ms: number }> = [];
    const cleared = vi.fn();
    const onSession = vi.fn();
    const transport = refreshTransport({
      code: 0,
      access_token: "u-2",
      refresh_token: "ur-2",
      expires_in: 7200,
    });
    const session = storedSession({ expiresAt: 1_000_000 + 7200 * 1000 });

    const handle = scheduleLarkRefresh(session, CFG_JSON, {
      transport,
      now: 1_000_000,
      onSession,
      setTimer: (fn, ms) => {
        timers.push({ fn, ms });
        return timers.length;
      },
      clearTimer: cleared,
    });

    expect(timers).toHaveLength(1);
    expect(timers[0].ms).toBe(7200 * 1000 - LARK_REFRESH_LEAD_MS);

    timers[0].fn();
    await vi.waitFor(() => expect(onSession).toHaveBeenCalledTimes(1));
    expect(onSession.mock.calls[0][0].accessToken).toBe("u-2");
    expect(timers).toHaveLength(2);
    expect(timers[1].ms).toBe(7200 * 1000 - LARK_REFRESH_LEAD_MS);

    handle.stop();
    expect(cleared).toHaveBeenCalledWith(2);
    timers[1].fn();
    await new Promise((r) => setTimeout(r, 0));
    expect(vi.mocked(transport)).toHaveBeenCalledTimes(1);
  });

  it("floors the delay at 1s so a short TTL cannot spin", () => {
    const timers: Array<{ fn: () => void; ms: number }> = [];
    const session = storedSession({ expiresAt: 1_000_000 + 30_000 });
    const handle = scheduleLarkRefresh(session, CFG_JSON, {
      now: 1_000_000,
      setTimer: (fn, ms) => {
        timers.push({ fn, ms });
        return 1;
      },
      clearTimer: () => {},
    });
    expect(timers[0].ms).toBe(1_000);
    handle.stop();
  });
});

describe("rate-limit backoff", () => {
  it("honours Retry-After seconds and retries the exchange", async () => {
    const sleeps: number[] = [];
    let tokenCalls = 0;
    const transport: LarkTransport = async (url) => {
      if (url !== LARK_TOKEN_URL) {
        return jsonResp({ code: 0, data: { open_id: "ou_1", name: "Nadia" } });
      }
      tokenCalls += 1;
      if (tokenCalls === 1) {
        return {
          ok: false,
          status: 429,
          body: JSON.stringify({ code: 99991400, msg: "too many requests" }),
          headers: { "Retry-After": "1" },
        };
      }
      return jsonResp({ code: 0, access_token: "u-9", refresh_token: "ur-9", expires_in: 7200 });
    };
    const session = await exchangeLarkCode(CFG_JSON, "code-1", REDIRECT, "verifier-1", {
      transport,
      now: 1000,
      sleep: async (ms) => {
        sleeps.push(ms);
      },
    });
    expect(tokenCalls).toBe(2);
    expect(sleeps).toEqual([1000]);
    expect(session.accessToken).toBe("u-9");
  });

  it("treats Lark code 99991400 as a rate limit and backs off exponentially", async () => {
    const sleeps: number[] = [];
    const transport = vi.fn<LarkTransport>(async () =>
      jsonResp({ code: 99991400, msg: "too many requests" }),
    );
    await expect(
      exchangeLarkCode(CFG_JSON, "code-1", REDIRECT, "verifier-1", {
        transport,
        sleep: async (ms) => {
          sleeps.push(ms);
        },
      }),
    ).rejects.toMatchObject({ code: 99991400 });
    expect(transport).toHaveBeenCalledTimes(LARK_MAX_RETRIES + 1);
    expect(sleeps).toEqual([500, 1000, 2000]);
  });

  it("surfaces the Retry-After hint on the error when the retries run out", async () => {
    const transport = vi.fn<LarkTransport>(async () => ({
      ok: false,
      status: 429,
      body: JSON.stringify({ code: 99991400 }),
      headers: { "Retry-After": "2" },
    }));
    await expect(
      exchangeLarkCode(CFG_JSON, "code-1", REDIRECT, "verifier-1", {
        transport,
        sleep: async () => {},
      }),
    ).rejects.toMatchObject({ status: 429, retryAfterMs: 2000 });
    expect(transport).toHaveBeenCalledTimes(LARK_MAX_RETRIES + 1);
  });

  it("parses Retry-After seconds and HTTP-dates", () => {
    expect(parseRetryAfterMs("3")).toBe(3000);
    expect(parseRetryAfterMs("Thu, 01 Jan 1970 00:00:10 GMT", 4000)).toBe(6000);
    expect(parseRetryAfterMs("nonsense")).toBeNull();
    expect(retryDelayMs(0, { baseMs: 500 })).toBe(500);
    expect(retryDelayMs(3, { baseMs: 500 })).toBe(4000);
    expect(retryDelayMs(0, { retryAfterMs: 5000 })).toBe(5000);
    expect(retryDelayMs(0, { retryAfterMs: 999_999 })).toBe(120_000);
  });
});

describe("pending PKCE round-trip", () => {
  it("keeps state + verifier across the redirect and expires them after 10 minutes", async () => {
    const start = await createLarkOAuthStart("cli_test", REDIRECT);
    savePendingStart(start, { now: 1000 });
    const loaded = loadPendingStart({ now: 2000 });
    expect(loaded).toMatchObject({
      state: start.state,
      codeVerifier: start.codeVerifier,
      redirectUri: REDIRECT,
    });
    expect(loaded?.startedAt).toBe(1000);
    expect(loadPendingStart({ now: 1000 + LARK_PENDING_TTL_MS + 1 })).toBeNull();
    expect(sessionStorage.getItem(LARK_PENDING_KEY)).toBeNull();
  });

  it("drops a malformed pending entry instead of trusting it", () => {
    sessionStorage.setItem(LARK_PENDING_KEY, "not json");
    expect(loadPendingStart()).toBeNull();
    expect(sessionStorage.getItem(LARK_PENDING_KEY)).toBeNull();
    sessionStorage.setItem(LARK_PENDING_KEY, JSON.stringify({ state: "s" }));
    expect(loadPendingStart()).toBeNull();
  });

  it("clears the pending start once it has been spent", () => {
    savePendingStart({
      authorizeUrl: "https://a.test",
      state: "s",
      codeVerifier: "v",
      redirectUri: REDIRECT,
    });
    expect(loadPendingStart()).not.toBeNull();
    clearPendingStart();
    expect(loadPendingStart()).toBeNull();
  });
});

describe("completeLarkCallbackFromUrl", () => {
  it("returns null when the URL carries no OAuth callback", async () => {
    expect(await completeLarkCallbackFromUrl(CFG_JSON, `${REDIRECT}?tab=settings`)).toBeNull();
  });

  it("exchanges the callback using the pending verifier and clears it", async () => {
    const start = await createLarkOAuthStart("cli_test", REDIRECT);
    savePendingStart(start);
    const seen: Array<Record<string, any>> = [];
    const transport = refreshTransport(
      { code: 0, access_token: "u-3", refresh_token: "ur-3", expires_in: 7200 },
      200,
      seen,
    );
    const session = await completeLarkCallbackFromUrl(
      CFG_JSON,
      `${REDIRECT}?code=code-7&state=${start.state}`,
      { transport },
    );
    expect(session?.accessToken).toBe("u-3");
    expect(seen[0].code).toBe("code-7");
    expect(seen[0].code_verifier).toBe(start.codeVerifier);
    expect(loadPendingStart()).toBeNull();
  });

  it("refuses a callback with a mismatched or missing pending state", async () => {
    const transport = vi.fn<LarkTransport>();
    await expect(
      completeLarkCallbackFromUrl(CFG_JSON, `${REDIRECT}?code=code-1&state=st`, { transport }),
    ).rejects.toThrow(/No Lark sign-in is pending/);
    const start = await createLarkOAuthStart("cli_test", REDIRECT);
    savePendingStart(start);
    await expect(
      completeLarkCallbackFromUrl(CFG_JSON, `${REDIRECT}?code=code-1&state=other`, { transport }),
    ).rejects.toThrow(/state did not match/);
    expect(transport).not.toHaveBeenCalled();
  });

  it("surfaces an error callback instead of exchanging anything", async () => {
    const start = await createLarkOAuthStart("cli_test", REDIRECT);
    savePendingStart(start);
    const transport = vi.fn<LarkTransport>();
    await expect(
      completeLarkCallbackFromUrl(
        CFG_JSON,
        `${REDIRECT}?error=access_denied&error_description=User%20said%20no&state=${start.state}`,
        { transport },
      ),
    ).rejects.toThrow(/User said no/);
    expect(transport).not.toHaveBeenCalled();
  });
});

describe("toPublicLarkSession", () => {
  it("emits exactly the four public fields", () => {
    expect(toPublicLarkSession(storedSession())).toEqual({
      accessToken: "u-1",
      refreshToken: "ur-1",
      openId: "ou_1",
      name: "Nadia",
    });
    expect(Object.keys(toPublicLarkSession(storedSession())).sort()).toEqual([
      "accessToken",
      "name",
      "openId",
      "refreshToken",
    ]);
  });

  it("maps a missing refresh token to an empty string, never null", () => {
    expect(toPublicLarkSession(storedSession({ refreshToken: null })).refreshToken).toBe("");
  });
});

describe("proxy exchange (no secret on the client)", () => {
  it("omits client_secret when none is supplied and honours a host proxy URL", async () => {
    const seen: Array<{ url: string; body: Record<string, any> }> = [];
    const transport: LarkTransport = async (url, init) => {
      if (url.startsWith("https://backend.test")) {
        const body = init?.body ? JSON.parse(String(init.body)) : null;
        if (body) seen.push({ url, body });
        if (url.endsWith("/exchange/")) {
          return jsonResp({ code: 0, access_token: "u-p", refresh_token: "ur-p", expires_in: 7200 });
        }
        return jsonResp({ code: 0, data: { open_id: "ou_p", name: "Proxy" } });
      }
      throw new Error(`unexpected url ${url}`);
    };
    const session = await exchangeLarkCode(
      {
        appId: "cli_test",
        tokenUrl: "https://backend.test/api/auth/lark/exchange/",
        userInfoUrl: "https://backend.test/api/auth/lark/profile/",
      },
      "code-p",
      REDIRECT,
      "verifier-p",
      { transport },
    );
    expect(seen[0].body).toEqual({
      grant_type: "authorization_code",
      client_id: "cli_test",
      code: "code-p",
      redirect_uri: REDIRECT,
      code_verifier: "verifier-p",
    });
    expect(seen[0].body.client_secret).toBeUndefined();
    expect(session.name).toBe("Proxy");
  });
});

describe("security hardening regressions", () => {
  it("rejects dangerous redirectUri schemes", async () => {
    await expect(createLarkOAuthStart("cli_test", "javascript:alert(1)")).rejects.toThrow(/Disallowed OAuth redirect URI/);
    await expect(createLarkOAuthStart("cli_test", "data:text/html,hi")).rejects.toThrow(/Disallowed OAuth redirect URI/);
  });

  it("requires https:// for tokenUrl and userInfoUrl overrides (allowing localhost)", async () => {
    const transport: LarkTransport = async () =>
      jsonResp({ code: 0, access_token: "u", expires_in: 7200 });
    await expect(
      exchangeLarkCode(
        { appId: "cli_test", tokenUrl: "http://evil.example/token" },
        "code-1",
        REDIRECT,
        "ver",
        { transport },
      ),
    ).rejects.toThrow(/https:\/\//);

    const localTransport: LarkTransport = async (url) =>
      url.includes("/profile")
        ? jsonResp({ code: 0, data: { open_id: "ou_local", name: "Local" } })
        : jsonResp({ code: 0, access_token: "u-local", expires_in: 7200 });
    const session = await exchangeLarkCode(
      {
        appId: "cli_test",
        tokenUrl: "http://localhost:8000/token",
        userInfoUrl: "http://127.0.0.1:8000/profile",
      },
      "code-1",
      REDIRECT,
      "ver",
      { transport: localTransport },
    );
    expect(session.openId).toBe("ou_local");
  });

  it("rejects a profile response missing open_id and persists nothing", async () => {
    await clearLarkAuth();
    const transport: LarkTransport = async (url) =>
      url.endsWith("/user_info")
        ? jsonResp({ code: 0, data: { name: "Ghost" } })
        : jsonResp({ code: 0, access_token: "u-ghost", expires_in: 7200 });
    await expect(
      exchangeLarkCode({ appId: "cli_test" }, "code-1", REDIRECT, "ver", { transport }),
    ).rejects.toThrow(/missing open_id/);
    expect(await loadLarkSession()).toBeNull();
  });

  it("guards non-positive or invalid expires_in values", async () => {
    const transport: LarkTransport = async (url) =>
      url.endsWith("/user_info")
        ? jsonResp({ code: 0, data: { open_id: "ou_exp", name: "Exp" } })
        : jsonResp({ code: 0, access_token: "u-exp", expires_in: "not-a-number" });
    const session = await exchangeLarkCode(
      { appId: "cli_test" },
      "code-1",
      REDIRECT,
      "ver",
      { transport, now: 1_000_000 },
    );
    expect(session.expiresAt).toBe(1_000_000 + 7200 * 1000);
  });

  it("clears pending PKCE on error callback with matching state, keeps it on mismatch", async () => {
    savePendingStart({
      authorizeUrl: "https://accounts.larksuite.com/open-apis/authen/v1/authorize",
      state: "st-keep",
      codeVerifier: "ver-keep",
      redirectUri: REDIRECT,
    });
    await expect(
      completeLarkCallbackFromUrl(CFG_JSON, `${REDIRECT}?error=access_denied&state=wrong`),
    ).rejects.toThrow(/state did not match/);
    expect(loadPendingStart()?.state).toBe("st-keep");

    await expect(
      completeLarkCallbackFromUrl(CFG_JSON, `${REDIRECT}?error=access_denied&state=st-keep`),
    ).rejects.toThrow(/access_denied/);
    expect(loadPendingStart()).toBeNull();
  });

  it("clears pending PKCE even when token exchange fails after state match", async () => {
    savePendingStart({
      authorizeUrl: "https://accounts.larksuite.com/open-apis/authen/v1/authorize",
      state: "st-fail",
      codeVerifier: "ver-fail",
      redirectUri: REDIRECT,
    });
    const transport: LarkTransport = async () => jsonResp({ code: 20003, msg: "code invalid" }, 400);
    await expect(
      completeLarkCallbackFromUrl(CFG_JSON, `${REDIRECT}?code=bad&state=st-fail`, { transport }),
    ).rejects.toThrow(/sign-in failed/);
    expect(loadPendingStart()).toBeNull();
  });

  it("clears stored session on HTTP 200 terminal invalid_grant refresh response", async () => {
    await saveLarkSession(storedSession());
    const transport: LarkTransport = async () => jsonResp({ error: "invalid_grant", error_description: "expired" }, 200);
    await expect(refreshLarkSession(CFG_JSON, { transport })).rejects.toThrow(/Could not refresh/);
    expect(await loadLarkSession()).toBeNull();
  });
});
