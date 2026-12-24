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
} from "../larkAuth";

const CFG = { appId: "cli_test", appSecret: "sec_test" };
const REDIRECT = "http://localhost:5173/lark-callback";

function jsonResp(data: unknown, status = 200): LarkHttpResponse {
  return { ok: status >= 200 && status < 300, status, body: JSON.stringify(data) };
}

beforeEach(() => {
  localStorage.clear();
  vi.spyOn(console, "warn").mockImplementation(() => {});
});

afterEach(() => {
  vi.restoreAllMocks();
  localStorage.clear();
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
