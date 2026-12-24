/** LarkLoginModal — the QR / Google / Email sign-in panel.
 *
 *  Pins: the three methods exist, the QR is a real code for the PKCE
 *  authorize URL, the approval page opens through the injected opener (or
 *  window.open by default), a pasted code is exchanged and the session lands
 *  in the secure store, a wrong state is refused without calling Lark, and
 *  Escape / Cancel close the dialog.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { flushSync, mount, unmount } from "svelte";
import LarkLoginModal from "../../components/LarkLoginModal.svelte";
import {
  LARK_CHAT_SCOPES,
  loadLarkSession,
  type LarkHttpResponse,
  type LarkTransport,
} from "../larkAuth";

const CFG = { appId: "cli_test", appSecret: "sec_test" };
const REDIRECT = "http://localhost:5173/lark-callback";

let mounted: Record<string, any> | null = null;
let onsuccess: ReturnType<typeof vi.fn>;
let onclose: ReturnType<typeof vi.fn>;

function jsonResp(data: unknown, status = 200): LarkHttpResponse {
  return { ok: status >= 200 && status < 300, status, body: JSON.stringify(data) };
}

const settle = async () => {
  for (let i = 0; i < 6; i++) {
    await new Promise((r) => setTimeout(r, 0));
    flushSync();
  }
};

async function open(props: Record<string, any> = {}) {
  const host = document.createElement("div");
  document.body.append(host);
  flushSync(() => {
    mounted = mount(LarkLoginModal, {
      target: host,
      props: { ...CFG, redirectUri: REDIRECT, onsuccess, onclose, ...props },
    });
  });
  await settle();
  return host;
}

function tab(host: HTMLElement, label: string): HTMLButtonElement {
  return [...host.querySelectorAll<HTMLButtonElement>('[role="tab"]')].find((b) =>
    (b.textContent ?? "").includes(label),
  )!;
}

function button(host: HTMLElement, label: string): HTMLButtonElement {
  return [...host.querySelectorAll<HTMLButtonElement>("button")].find((b) =>
    (b.textContent ?? "").includes(label),
  )!;
}

async function paste(host: HTMLElement, value: string) {
  const input = host.querySelector<HTMLInputElement>('input[aria-label="Lark authorization code"]')!;
  input.value = value;
  input.dispatchEvent(new Event("input", { bubbles: true }));
  flushSync();
}

beforeEach(() => {
  localStorage.clear();
  vi.spyOn(console, "warn").mockImplementation(() => {});
  onsuccess = vi.fn();
  onclose = vi.fn();
  vi.stubGlobal("open", vi.fn());
});

afterEach(() => {
  if (mounted) unmount(mounted);
  mounted = null;
  document.body.innerHTML = "";
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  localStorage.clear();
});

describe("LarkLoginModal", () => {
  it("offers QR, Google and Email and draws a real QR for the PKCE authorize URL", async () => {
    const host = await open();
    expect(host.querySelector('[role="dialog"]')?.getAttribute("aria-label")).toBe("Connect Lark");
    const tabs = [...host.querySelectorAll('[role="tab"]')].map((b) => b.textContent?.trim());
    expect(tabs).toEqual(["Scan QR code", "Google", "Email"]);

    const svg = host.querySelector('svg[aria-label="Lark sign-in QR code"]');
    expect(svg).toBeTruthy();
    const d = svg!.querySelector("path")?.getAttribute("d") ?? "";
    expect(d.startsWith("M")).toBe(true);
    expect((d.match(/M/g) ?? []).length).toBeGreaterThan(100);
    expect(host.textContent).toContain("Scan this code");
  });

  it("switches the guidance and the primary action for Google and Email", async () => {
    const host = await open();
    tab(host, "Google").click();
    flushSync();
    expect(host.textContent).toContain("Continue with Google");
    expect(host.querySelector('svg[aria-label="Lark sign-in QR code"]')).toBeNull();
    expect(button(host, "Continue with Google")).toBeTruthy();

    tab(host, "Email").click();
    flushSync();
    expect(host.textContent).toContain("work email");
    expect(button(host, "Continue with email")).toBeTruthy();
  });

  it("opens the Lark approval page with PKCE in the system browser by default", async () => {
    const host = await open();
    button(host, "Open Lark approval page").click();
    await settle();
    const opened = (window.open as any).mock.calls[0][0] as string;
    expect(opened.startsWith("https://accounts.larksuite.com/open-apis/authen/v1/authorize?")).toBe(true);
    expect(opened).toContain("client_id=cli_test");
    expect(opened).toContain("code_challenge_method=S256");
    expect(opened).toContain("response_type=code");
  });

  it("requests sign-in scopes by default and chat scopes only when the host asks", async () => {
    const host = await open();
    button(host, "Open Lark approval page").click();
    await settle();
    const defaultUrl = new URL((window.open as any).mock.calls[0][0] as string);
    expect(defaultUrl.searchParams.get("scope")).not.toMatch(/im:message/);

    unmount(mounted!);
    mounted = null;
    document.body.innerHTML = "";
    (window.open as any).mockClear();

    const chatHost = await open({ scope: LARK_CHAT_SCOPES });
    button(chatHost, "Open Lark approval page").click();
    await settle();
    const chatUrl = new URL((window.open as any).mock.calls[0][0] as string);
    expect(chatUrl.searchParams.get("scope")).toContain("im:message.send_as_user");
  });

  it("uses an injected opener when the host app provides one", async () => {
    const openUrl = vi.fn();
    const host = await open({ openUrl });
    button(host, "Open Lark approval page").click();
    await settle();
    expect(openUrl).toHaveBeenCalledTimes(1);
    expect(String(openUrl.mock.calls[0][0])).toContain("accounts.larksuite.com");
    expect(window.open).not.toHaveBeenCalled();
  });

  it("exchanges the pasted code and saves the session through the secure store", async () => {
    const transport = vi.fn<LarkTransport>(async (url) =>
      url.endsWith("/authen/v2/oauth/token")
        ? jsonResp({ code: 0, access_token: "u-1", refresh_token: "ur-1", expires_in: 7200 })
        : jsonResp({ code: 0, data: { open_id: "ou_1", name: "Nadia" } }),
    );
    const host = await open({ transport });
    button(host, "Open Lark approval page").click();
    await settle();
    const opened = (window.open as any).mock.calls[0][0] as string;
    const state = new URL(opened).searchParams.get("state")!;

    await paste(host, `${REDIRECT}?code=code-1&state=${state}`);
    button(host, "Finish connecting Lark").click();
    await settle();

    expect(onsuccess).toHaveBeenCalledTimes(1);
    const session = onsuccess.mock.calls[0][0];
    expect(session).toMatchObject({ accessToken: "u-1", refreshToken: "ur-1", openId: "ou_1", name: "Nadia" });
    // token exchange carries the PKCE verifier, never the app secret in the URL
    const [tokenUrl, tokenInit] = transport.mock.calls[0];
    expect(String(tokenUrl)).toBe("https://open.larksuite.com/open-apis/authen/v2/oauth/token");
    const body = JSON.parse(String(tokenInit?.body));
    expect(body).toMatchObject({
      grant_type: "authorization_code",
      code: "code-1",
      client_id: "cli_test",
      client_secret: "sec_test",
    });
    expect(typeof body.code_verifier).toBe("string");
    expect((await loadLarkSession())?.name).toBe("Nadia");
  });

  it("refuses a callback whose state does not match and calls nothing", async () => {
    const transport = vi.fn<LarkTransport>();
    const host = await open({ transport });
    await paste(host, `${REDIRECT}?code=code-1&state=wrong-state`);
    button(host, "Finish connecting Lark").click();
    await settle();
    expect(host.querySelector('[role="alert"]')?.textContent).toContain("state");
    expect(transport).not.toHaveBeenCalled();
    expect(onsuccess).not.toHaveBeenCalled();
  });

  it("shows the Lark error when the code is refused", async () => {
    const transport = vi.fn<LarkTransport>(async () => jsonResp({ code: 20003, msg: "invalid code" }, 400));
    const host = await open({ transport });
    await paste(host, "bad-code");
    button(host, "Finish connecting Lark").click();
    await settle();
    expect(host.querySelector('[role="alert"]')?.textContent).toContain("Lark sign-in failed");
    expect(onsuccess).not.toHaveBeenCalled();
  });

  it("cancel closes the dialog", async () => {
    const host = await open();
    button(host, "Cancel").click();
    expect(onclose).toHaveBeenCalledTimes(1);
  });

  it("Escape closes the dialog", async () => {
    await open();
    window.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape" }));
    flushSync();
    expect(onclose).toHaveBeenCalledTimes(1);
  });
});


describe("LarkLoginModal — accessibility and brand law", () => {
  it("labels the dialog with its title and wires tablist/tabpanel semantics", async () => {
    const host = await open();
    const dialog = host.querySelector('[role="dialog"]')!;
    expect(dialog.getAttribute("aria-modal")).toBe("true");
    expect(dialog.getAttribute("aria-labelledby")).toBe("lark-login-title");
    expect(host.querySelector("#lark-login-title")?.textContent).toBe("Connect Lark");

    const tabs = [...host.querySelectorAll<HTMLButtonElement>('[role="tab"]')];
    expect(tabs.map((t) => t.getAttribute("aria-controls"))).toEqual([
      "lark-panel-qr",
      "lark-panel-google",
      "lark-panel-email",
    ]);
    expect(tabs[0].getAttribute("aria-selected")).toBe("true");
    expect(tabs[0].getAttribute("tabindex")).toBe("0");
    expect(tabs[1].getAttribute("tabindex")).toBe("-1");

    const panel = host.querySelector("#lark-panel-qr")!;
    expect(panel.getAttribute("role")).toBe("tabpanel");
    expect(panel.getAttribute("aria-labelledby")).toBe("lark-tab-qr");
  });

  it("moves between tabs with Arrow/Home/End and keeps one tab stop", async () => {
    const host = await open();
    const qrTab = host.querySelector<HTMLButtonElement>("#lark-tab-qr")!;
    qrTab.focus();
    qrTab.dispatchEvent(new KeyboardEvent("keydown", { key: "ArrowRight", bubbles: true }));
    flushSync();
    const google = host.querySelector<HTMLButtonElement>("#lark-tab-google")!;
    expect(google.getAttribute("aria-selected")).toBe("true");
    expect(google.getAttribute("tabindex")).toBe("0");
    expect(qrTab.getAttribute("tabindex")).toBe("-1");
    expect(document.activeElement).toBe(google);

    google.dispatchEvent(new KeyboardEvent("keydown", { key: "End", bubbles: true }));
    flushSync();
    const email = host.querySelector<HTMLButtonElement>("#lark-tab-email")!;
    expect(email.getAttribute("aria-selected")).toBe("true");
    expect(document.activeElement).toBe(email);

    email.dispatchEvent(new KeyboardEvent("keydown", { key: "ArrowRight", bubbles: true }));
    flushSync();
    expect(host.querySelector("#lark-tab-qr")?.getAttribute("aria-selected")).toBe("true");

    email.dispatchEvent(new KeyboardEvent("keydown", { key: "Home", bubbles: true }));
    flushSync();
    expect(host.querySelector("#lark-tab-qr")?.getAttribute("aria-selected")).toBe("true");
  });

  it("traps Tab inside the dialog and restores focus to the opener on unmount", async () => {
    const opener = document.createElement("button");
    document.body.append(opener);
    opener.focus();
    const host = await open();

    const focusable = [
      ...host.querySelectorAll<HTMLButtonElement>('[role="dialog"] button:not([disabled])'),
    ];
    const last = focusable[focusable.length - 1];
    last.focus();
    window.dispatchEvent(new KeyboardEvent("keydown", { key: "Tab", bubbles: true }));
    expect(document.activeElement).toBe(focusable[0]);

    unmount(mounted!);
    mounted = null;
    expect(document.activeElement).toBe(opener);
  });

  it("emits exactly the four public fields and closes on success", async () => {
    const transport = vi.fn<LarkTransport>(async (url) =>
      url.endsWith("/authen/v2/oauth/token")
        ? jsonResp({ code: 0, access_token: "u-1", refresh_token: "ur-1", expires_in: 7200 })
        : jsonResp({ code: 0, data: { open_id: "ou_1", name: "Nadia" } }),
    );
    const host = await open({ transport });
    await paste(host, "code-1");
    button(host, "Finish connecting Lark").click();
    await settle();

    expect(onsuccess).toHaveBeenCalledTimes(1);
    expect(onsuccess.mock.calls[0][0]).toEqual({
      accessToken: "u-1",
      refreshToken: "ur-1",
      openId: "ou_1",
      name: "Nadia",
    });
    expect(Object.keys(onsuccess.mock.calls[0][0]).sort()).toEqual([
      "accessToken",
      "name",
      "openId",
      "refreshToken",
    ]);
    expect(onclose).toHaveBeenCalledTimes(1);
  });

  it("draws the QR in brand ink on the brand surface — no palette literals", async () => {
    const host = await open();
    const svg = host.querySelector('svg[aria-label="Lark sign-in QR code"]')!;
    expect(svg.querySelector("path")?.getAttribute("fill")).toBe("currentColor");
    expect(svg.getAttribute("class")).toContain("bg-surface");
    expect(svg.getAttribute("class")).toContain("text-text");
    expect(svg.outerHTML).not.toMatch(/#[0-9a-fA-F]{3,6}\b/);
    expect(host.innerHTML).not.toContain("bg-black");
  });

  it("offers a plain link to the approval page for blocked popups", async () => {
    const host = await open();
    const link = host.querySelector<HTMLAnchorElement>('a[href*="accounts.larksuite.com"]')!;
    expect(link).toBeTruthy();
    expect(link.getAttribute("target")).toBe("_blank");
    expect(link.getAttribute("rel")).toContain("noreferrer");
    expect(new URL(link.href).searchParams.get("code_challenge_method")).toBe("S256");
  });

  it("shows a text-only busy state while the exchange is in flight", async () => {
    let release!: (value: LarkHttpResponse) => void;
    const transport = vi.fn<LarkTransport>((url) =>
      url.endsWith("/authen/v2/oauth/token")
        ? new Promise<LarkHttpResponse>((resolve) => {
            release = resolve;
          })
        : Promise.resolve(jsonResp({ code: 0, data: { open_id: "ou_1", name: "Nadia" } })),
    );
    const host = await open({ transport });
    await paste(host, "code-1");
    button(host, "Finish connecting Lark").click();
    await settle();

    const busyButton = button(host, "Connecting…");
    expect(busyButton.disabled).toBe(true);
    expect(host.querySelector(".animate-spin")).toBeNull();

    release(jsonResp({ code: 0, access_token: "u-1", refresh_token: "ur-1", expires_in: 7200 }));
    await settle();
    expect(onsuccess).toHaveBeenCalledTimes(1);
  });
});

describe("LarkLoginModal — security audit regressions", () => {
  it("forwards tokenUrl and userInfoUrl proxy props without appSecret", async () => {
    const seen: string[] = [];
    const transport = vi.fn<LarkTransport>(async (url) => {
      seen.push(String(url));
      if (String(url).endsWith("/exchange/")) {
        return jsonResp({ code: 0, access_token: "u-proxy", refresh_token: "ur-proxy", expires_in: 7200 });
      }
      return jsonResp({ code: 0, data: { open_id: "ou_proxy", name: "Proxy User" } });
    });
    const host = await open({
      appSecret: "",
      tokenUrl: "https://backend.test/api/auth/lark/exchange/",
      userInfoUrl: "https://backend.test/api/auth/lark/profile/",
      transport,
    });
    await paste(host, "code-proxy");
    button(host, "Finish connecting Lark").click();
    await settle();
    expect(seen).toEqual([
      "https://backend.test/api/auth/lark/exchange/",
      "https://backend.test/api/auth/lark/profile/",
    ]);
    expect(onsuccess).toHaveBeenCalledTimes(1);
    expect(onsuccess.mock.calls[0][0].openId).toBe("ou_proxy");
  });

  it("completes a redirect callback in location.search before overwriting pending PKCE state", async () => {
    sessionStorage.setItem(
      "lark.oauth.pending",
      JSON.stringify({
        authorizeUrl: "https://accounts.larksuite.com/open-apis/authen/v1/authorize",
        state: "st-redirect-1",
        codeVerifier: "ver-redirect-1",
        redirectUri: REDIRECT,
        startedAt: Date.now(),
      }),
    );
    const prevHref = window.location.href;
    window.history.replaceState({}, "", "/?code=code-redirect&state=st-redirect-1");
    try {
      const transport = vi.fn<LarkTransport>(async (url) => {
        if (String(url).endsWith("/authen/v2/oauth/token")) {
          return jsonResp({ code: 0, access_token: "u-redir", refresh_token: "ur-redir", expires_in: 7200 });
        }
        return jsonResp({ code: 0, data: { open_id: "ou_redir", name: "Redirect User" } });
      });
      await open({ transport });
      expect(onsuccess).toHaveBeenCalledTimes(1);
      expect(onsuccess.mock.calls[0][0].openId).toBe("ou_redir");
      expect(window.location.search).toBe("");
      expect(sessionStorage.getItem("lark.oauth.pending")).toBeNull();
    } finally {
      window.history.replaceState({}, "", prevHref);
    }
  });
});
