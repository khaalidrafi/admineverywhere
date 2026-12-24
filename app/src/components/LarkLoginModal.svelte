<script lang="ts">
  /** LarkLoginModal — the three ways a staff member signs in to their own
   *  Lark account: QR (scan with the Lark app), Google and Email. All three
   *  start the same direct Lark OAuth 2.0 + PKCE flow (lib/larkAuth.ts); the
   *  tab only changes the guidance shown next to the Lark approval page.
   *  After approval Lark sends the member back with a code (or redirect URL),
   *  which is exchanged for a user session saved into the secure store
   *  (secrets.ts — desktop keyring / Android Keystore vault). Nothing secret
   *  is logged or kept in this component.
   *
   *  Standalone and optional: a host that only needs sign-in passes nothing
   *  else; a host that also wires chat passes `scope={LARK_CHAT_SCOPES}` (or
   *  its own list) and decides what to do with the session in `onsuccess`.
   *
   *  Brand-agnostic: every color comes from the app's `--brand-*` utilities
   *  (`card`, `input`, `btn`, `bg-surface`, `text-text`, `text-primary`, …).
   *  The QR is a local SVG path drawn in the brand's ink on the brand's
   *  surface — no remote image request and no palette literal.
   *
   *  Accessibility: role="dialog" + aria-modal, labelled title, tablist with
   *  roving tabindex (Arrow/Home/End), a focus trap, Escape/backdrop close
   *  and focus restored to the opener on unmount.
   */
  import { onMount, tick } from "svelte";
  import qrcode from "qrcode-generator";
  import {
    completeLarkCallbackFromUrl,
    createLarkOAuthStart,
    exchangeLarkCode,
    clearPendingStart,
    parseLarkCallback,
    savePendingStart,
    toPublicLarkSession,
    type LarkPkceStart,
    type LarkPublicSession,
    type LarkTransport,
    type LarkUserSession,
  } from "../lib/larkAuth";
  import Icon from "./Icon.svelte";

  let {
    appId,
    appSecret = "",
    tokenUrl,
    userInfoUrl,
    redirectUri,
    scope,
    transport,
    openUrl,
    initialTab = "qr",
    title = "Connect Lark",
    onsuccess,
    onclose,
    closeOnSuccess = true,
  }: {
    appId: string;
    /** App secret when this client exchanges codes directly. Omit it and
     *  point `transport`/`tokenUrl` at a host backend proxy to keep the
     *  secret off the client. */
    appSecret?: string;
    /** Optional host backend proxy URLs so appSecret never ships client-side. */
    tokenUrl?: string;
    userInfoUrl?: string;
    redirectUri: string;
    /** Optional OAuth scopes; defaults to sign-in only (no chat access). */
    scope?: string;
    transport?: LarkTransport;
    openUrl?: (url: string) => void | Promise<void>;
    initialTab?: Method;
    title?: string;
    /** Emits the public session: `{ accessToken, refreshToken, openId, name }`. */
    onsuccess: (session: LarkPublicSession) => void;
    onclose: () => void;
    /** Close the dialog through `onclose` right after `onsuccess`. */
    closeOnSuccess?: boolean;
  } = $props();

  type Method = "qr" | "google" | "email";

  let method = $state<Method>(initialTab);
  let pkce = $state<LarkPkceStart | null>(null);
  let callbackInput = $state("");
  let error = $state("");
  let busy = $state(false);
  let dialogEl: HTMLDivElement | undefined = $state();
  let previousFocus: HTMLElement | null = null;

  const METHODS: { id: Method; label: string; action: string; hint: string }[] = [
    {
      id: "qr",
      label: "Scan QR code",
      action: "Open Lark approval page",
      hint: "Scan this code with your phone camera or the Lark app, approve access, then paste the code or the link you were sent back here.",
    },
    {
      id: "google",
      label: "Google",
      action: "Continue with Google",
      hint: 'On the Lark page that opens, choose "Continue with Google", approve access, then paste the code or the link you were sent back here.',
    },
    {
      id: "email",
      label: "Email",
      action: "Continue with email",
      hint: "On the Lark page that opens, sign in with your work email, approve access, then paste the code or the link you were sent back here.",
    },
  ];

  const current = $derived(METHODS.find((m) => m.id === method) ?? METHODS[0]);

  /** QR code of the approval URL, as one SVG path (no image request, no
   *  palette literal: the path draws in `currentColor`, the tile is the
   *  brand surface). */
  const qr = $derived.by(() => {
    if (!pkce) return null;
    try {
      const code = qrcode(0, "M");
      code.addData(pkce.authorizeUrl);
      code.make();
      const count = code.getModuleCount();
      const margin = 4;
      let d = "";
      for (let r = 0; r < count; r++) {
        for (let c = 0; c < count; c++) {
          if (code.isDark(r, c)) d += `M${c + margin} ${r + margin}h1v1h-1z`;
        }
      }
      return { count, d, viewBox: `0 0 ${count + margin * 2} ${count + margin * 2}` };
    } catch {
      return null;
    }
  });

  function problem(err: unknown): string {
    return err instanceof Error && err.message ? err.message : "Lark sign-in failed. Please try again.";
  }

  function succeed(session: LarkUserSession): void {
    onsuccess(toPublicLarkSession(session));
    if (closeOnSuccess) onclose();
  }

  async function start() {
    error = "";
    try {
      pkce = await createLarkOAuthStart(appId, redirectUri, scope);
      // Keep state + verifier for the redirect round-trip; deleted once spent.
      savePendingStart(pkce);
    } catch (err) {
      error = problem(err);
    }
  }

  async function openApproval() {
    if (!pkce) return;
    error = "";
    try {
      if (openUrl) {
        await openUrl(pkce.authorizeUrl);
        return;
      }
      // noopener would make window.open return null even when the popup
      // opened, which would also navigate this window; open normally, sever
      // the opener, and let the visible link below cover a blocked popup.
      const opened = window.open(pkce.authorizeUrl, "_blank");
      if (opened) {
        try {
          opened.opener = null;
        } catch {
          /* cross-origin window may reject the assignment */
        }
      }
    } catch {
      /* staff can still use the link shown in the card */
    }
  }

  async function finish() {
    if (!pkce || busy) return;
    error = "";
    busy = true;
    try {
      const code = parseLarkCallback(callbackInput, pkce.state);
      const session = await exchangeLarkCode(
        { appId, appSecret, tokenUrl, userInfoUrl },
        code,
        pkce.redirectUri,
        pkce.codeVerifier,
        { transport },
      );
      clearPendingStart();
      callbackInput = "";
      succeed(session);
    } catch (err) {
      error = problem(err);
    } finally {
      busy = false;
    }
  }

  /** A web host that redirects back lands here with ?code=&state= already in
   *  the URL: complete the exchange without asking for a paste. */
  function stripOAuthParamsFromLocation(): void {
    if (typeof window === "undefined" || typeof history === "undefined") return;
    try {
      const cleaned = new URL(window.location.href);
      cleaned.searchParams.delete("code");
      cleaned.searchParams.delete("state");
      cleaned.searchParams.delete("error");
      cleaned.searchParams.delete("error_description");
      history.replaceState(history.state, "", cleaned.pathname + cleaned.search + cleaned.hash);
    } catch {
      /* non-standard URL schemes (tests/desktop) can ignore */
    }
  }

  async function finishFromUrl(href: string): Promise<boolean> {
    error = "";
    busy = true;
    try {
      const session = await completeLarkCallbackFromUrl(
        { appId, appSecret, tokenUrl, userInfoUrl },
        href,
        { transport },
      );
      if (session) {
        stripOAuthParamsFromLocation();
        succeed(session);
        return true;
      }
      return false;
    } catch (err) {
      stripOAuthParamsFromLocation();
      error = problem(err);
      return false;
    } finally {
      busy = false;
    }
  }

  /* ---- tabs + dialog accessibility ---- */

  function focusTab(id: Method): void {
    if (typeof document === "undefined") return;
    document.getElementById(`lark-tab-${id}`)?.focus();
  }

  function selectTab(id: Method): void {
    if (id === method) return;
    method = id;
    error = "";
  }

  function onTabKeydown(e: KeyboardEvent, index: number): void {
    if (!["ArrowRight", "ArrowLeft", "Home", "End"].includes(e.key)) return;
    e.preventDefault();
    let next = index;
    if (e.key === "ArrowRight") next = (index + 1) % METHODS.length;
    else if (e.key === "ArrowLeft") next = (index - 1 + METHODS.length) % METHODS.length;
    else if (e.key === "Home") next = 0;
    else if (e.key === "End") next = METHODS.length - 1;
    const id = METHODS[next].id;
    selectTab(id);
    focusTab(id);
  }

  function trapFocus(e: KeyboardEvent): void {
    const root = dialogEl;
    if (!root) return;
    const nodes = Array.from(
      root.querySelectorAll<HTMLElement>(
        'button:not([disabled]), [href], input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])',
      ),
    );
    if (!nodes.length) return;
    const first = nodes[0];
    const last = nodes[nodes.length - 1];
    const active = document.activeElement;
    if (e.shiftKey) {
      if (active === first || !root.contains(active)) {
        e.preventDefault();
        last.focus();
      }
    } else if (active === last || !root.contains(active)) {
      e.preventDefault();
      first.focus();
    }
  }

  function onWindowKeydown(e: KeyboardEvent): void {
    if (e.key === "Escape") {
      e.preventDefault();
      onclose();
      return;
    }
    if (e.key === "Tab") trapFocus(e);
  }

  onMount(() => {
    previousFocus = typeof document !== "undefined" ? (document.activeElement as HTMLElement | null) : null;
    void (async () => {
      const hasCallback = typeof location !== "undefined" && /[?&](code|error)=/.test(location.search || "");
      let completed = false;
      if (hasCallback) {
        completed = await finishFromUrl(location.href);
      }
      if (!completed) {
        const prevErr = error;
        await start();
        if (prevErr && !error) error = prevErr;
      }
      await tick();
      focusTab(method);
    })();
    return () => {
      previousFocus?.focus?.();
    };
  });
</script>

<svelte:window onkeydown={onWindowKeydown} />

<div class="fixed inset-0 z-50 flex items-center justify-center p-4">
  <button
    type="button"
    class="fixed inset-0 bg-text/50"
    aria-label="Close Lark sign-in"
    onclick={onclose}
  ></button>
  <div
    bind:this={dialogEl}
    class="card relative z-10 max-h-[88dvh] w-full max-w-md overflow-y-auto p-6"
    role="dialog"
    aria-modal="true"
    aria-labelledby="lark-login-title"
    tabindex="-1"
  >
    <div class="mb-4 flex items-start justify-between gap-3 border-b border-text/10 pb-3">
      <div>
        <h2 id="lark-login-title" class="text-lg font-semibold">{title}</h2>
        <p class="text-xs text-text/60">Sign in with your own Lark account so messages appear under your real name.</p>
      </div>
      <button type="button" class="btn btn-ghost p-2" aria-label="Close Lark sign-in" onclick={onclose}>
        <Icon name="x" size={18} />
      </button>
    </div>

    <div class="mb-4 grid grid-cols-3 gap-2" role="tablist" aria-label="Lark sign-in method">
      {#each METHODS as m, i (m.id)}
        <button
          type="button"
          id={`lark-tab-${m.id}`}
          role="tab"
          aria-selected={method === m.id}
          aria-controls={`lark-panel-${m.id}`}
          tabindex={method === m.id ? 0 : -1}
          class="btn text-xs {method === m.id ? 'btn-primary' : 'btn-ghost'}"
          onclick={() => selectTab(m.id)}
          onkeydown={(e) => onTabKeydown(e, i)}
        >
          {m.label}
        </button>
      {/each}
    </div>

    {#if error}
      <p class="mb-3 rounded-lg bg-error/10 px-3 py-2 text-sm text-error" role="alert">{error}</p>
    {/if}

    <div
      id={`lark-panel-${method}`}
      role="tabpanel"
      aria-labelledby={`lark-tab-${method}`}
    >
      {#if method === "qr"}
        <div class="mb-4 flex flex-col items-center gap-3 rounded-lg border border-text/15 p-4">
          {#if qr}
            <svg
              class="h-44 w-44 rounded bg-surface p-1 text-text"
              viewBox={qr.viewBox}
              role="img"
              aria-label="Lark sign-in QR code"
            >
              <path d={qr.d} fill="currentColor"></path>
            </svg>
          {:else}
            <div class="skeleton h-44 w-44"></div>
          {/if}
          <p class="text-center text-xs text-text/70">{current.hint}</p>
        </div>
      {:else}
        <p class="mb-4 rounded-lg border border-text/15 p-3 text-xs text-text/70">{current.hint}</p>
      {/if}

      {#if pkce}
        <div class="mb-4 space-y-3 text-sm">
          <button type="button" class="btn btn-primary w-full" onclick={() => void openApproval()}>
            {current.action}
          </button>
          <a
            class="block text-center text-xs text-primary underline"
            href={pkce.authorizeUrl}
            target="_blank"
            rel="noopener noreferrer"
          >
            Open the approval page in a new tab
          </a>
          <input
            class="input w-full"
            type="text"
            placeholder="Paste authorization code or redirect URL"
            aria-label="Lark authorization code"
            bind:value={callbackInput}
          />
          <button
            type="button"
            class="btn btn-primary w-full"
            disabled={busy || !callbackInput.trim()}
            onclick={() => void finish()}
          >
            {busy ? "Connecting…" : "Finish connecting Lark"}
          </button>
        </div>
      {:else if !error}
        <p class="text-sm text-text/60">Preparing Lark sign-in…</p>
      {/if}
    </div>

    <button type="button" class="btn btn-ghost w-full text-xs" onclick={onclose}>Cancel</button>
  </div>
</div>
