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
   */
  import { onMount } from "svelte";
  import qrcode from "qrcode-generator";
  import {
    createLarkOAuthStart,
    exchangeLarkCode,
    parseLarkCallback,
    type LarkPkceStart,
    type LarkTransport,
    type LarkUserSession,
  } from "../lib/larkAuth";
  import Icon from "./Icon.svelte";

  let {
    appId,
    appSecret,
    redirectUri,
    scope,
    transport,
    openUrl,
    onsuccess,
    onclose,
  }: {
    appId: string;
    appSecret: string;
    redirectUri: string;
    /** Optional OAuth scopes; defaults to sign-in only (no chat access). */
    scope?: string;
    transport?: LarkTransport;
    openUrl?: (url: string) => void | Promise<void>;
    onsuccess: (session: LarkUserSession) => void;
    onclose: () => void;
  } = $props();

  type Method = "qr" | "google" | "email";
  let method = $state<Method>("qr");
  let pkce = $state<LarkPkceStart | null>(null);
  let callbackInput = $state("");
  let error = $state("");
  let busy = $state(false);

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

  /** QR code of the approval URL, as one SVG path (no image request). */
  const qr = $derived.by(() => {
    if (!pkce) return null;
    try {
      const code = qrcode(0, "M");
      code.addData(pkce.authorizeUrl);
      code.make();
      const count = code.getModuleCount();
      let d = "";
      for (let r = 0; r < count; r++) {
        for (let c = 0; c < count; c++) {
          if (code.isDark(r, c)) d += `M${c} ${r}h1v1h-1z`;
        }
      }
      return { count, d };
    } catch {
      return null;
    }
  });

  function problem(err: unknown): string {
    return err instanceof Error && err.message ? err.message : "Lark sign-in failed. Please try again.";
  }

  async function start() {
    error = "";
    try {
      pkce = await createLarkOAuthStart(appId, redirectUri, scope);
    } catch (err) {
      error = problem(err);
    }
  }

  async function openApproval() {
    if (!pkce) return;
    error = "";
    try {
      if (openUrl) await openUrl(pkce.authorizeUrl);
      else window.open(pkce.authorizeUrl, "_blank", "noopener");
    } catch {
      /* staff can still copy the link shown in the card */
    }
  }

  async function finish() {
    if (!pkce || busy) return;
    error = "";
    busy = true;
    try {
      const code = parseLarkCallback(callbackInput, pkce.state);
      const session = await exchangeLarkCode(
        { appId, appSecret },
        code,
        pkce.redirectUri,
        pkce.codeVerifier,
        { transport },
      );
      callbackInput = "";
      onsuccess(session);
    } catch (err) {
      error = problem(err);
    } finally {
      busy = false;
    }
  }

  onMount(() => {
    void start();
  });
</script>

<svelte:window onkeydown={(e) => e.key === "Escape" && onclose()} />

<div class="fixed inset-0 z-50 flex items-center justify-center p-4">
  <button
    type="button"
    class="fixed inset-0 bg-black/55"
    aria-label="Close Lark sign-in"
    onclick={onclose}
  ></button>
  <div
    class="card relative z-10 max-h-[88vh] w-full max-w-md overflow-y-auto p-6"
    role="dialog"
    aria-modal="true"
    tabindex="-1"
    aria-label="Connect Lark"
  >
    <div class="mb-4 flex items-start justify-between gap-3 border-b border-text/10 pb-3">
      <div>
        <h2 class="text-lg font-semibold">Connect Lark</h2>
        <p class="text-xs text-text/60">Sign in with your own Lark account so messages appear under your real name.</p>
      </div>
      <button type="button" class="btn btn-ghost p-2" aria-label="Close Lark sign-in" onclick={onclose}>
        <Icon name="x" size={18} />
      </button>
    </div>

    <div class="mb-4 grid grid-cols-3 gap-2" role="tablist" aria-label="Lark sign-in method">
      {#each METHODS as m (m.id)}
        <button
          type="button"
          role="tab"
          aria-selected={method === m.id}
          class="btn text-xs {method === m.id ? 'btn-primary' : 'btn-ghost'}"
          onclick={() => { method = m.id; error = ""; }}
        >
          {m.label}
        </button>
      {/each}
    </div>

    {#if error}
      <p class="mb-3 rounded-lg bg-error/10 px-3 py-2 text-sm text-error" role="alert">{error}</p>
    {/if}

    {#if method === "qr"}
      <div class="mb-4 flex flex-col items-center gap-3 rounded-lg border border-text/15 p-4">
        {#if qr}
          <svg
            class="h-44 w-44 rounded bg-white p-1"
            viewBox="{-2} {-2} {qr.count + 4} {qr.count + 4}"
            role="img"
            aria-label="Lark sign-in QR code"
          >
            <rect x={-2} y={-2} width={qr.count + 4} height={qr.count + 4} fill="#ffffff"></rect>
            <path d={qr.d} fill="#000000"></path>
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

    <button type="button" class="btn btn-ghost w-full text-xs" onclick={onclose}>Cancel</button>
  </div>
</div>
