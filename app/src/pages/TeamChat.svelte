<script module>
  export const meta = { title: "Team Chat", path: "/chat", nav: "main", icon: "chat", order: 25 };
</script>

<script lang="ts">
  /** Team Chat — shared group bridge backed by the optional team_chat module.
   *
   *  Polls GET /chat/messages/?sync=1 every 10 seconds while visible (no
   *  Event URL or Encrypt Key required for v1) and sends messages via
   *  POST /chat/messages/. Direct deep-link route: #/chat.
   */
  import { onMount, tick } from "svelte";
  import { get } from "svelte/store";
  import { app, effectiveConfig, handleApiError, toast } from "../lib/stores";
  import Icon from "../components/Icon.svelte";

  interface ChatMessage {
    id: number;
    chat_id: string;
    lark_message_id: string | null;
    sender_user_id: number | null;
    sender_open_id: string;
    sender_name: string;
    direction: "in" | "out";
    text: string;
    created_at: string;
  }

  const POLL_MS = 10_000;

  let messages = $state<ChatMessage[]>([]);
  let draft = $state("");
  let loading = $state(true);
  let syncing = $state(false);
  let sending = $state(false);
  let error = $state("");
  let scroller: HTMLDivElement | undefined = $state();

  function chatUrl(path: string): string {
    const base = effectiveConfig().apiUrl.replace(/\/+$/, "");
    return `${base}${path}`;
  }

  function authHeaders(withJson = false): Record<string, string> {
    const token = get(app).token;
    return {
      Accept: "application/json",
      ...(withJson ? { "Content-Type": "application/json" } : {}),
      ...(token ? { Authorization: `Token ${token}` } : {}),
    };
  }

  function formatTime(iso: string): string {
    try {
      return new Date(iso).toLocaleString(undefined, {
        month: "short",
        day: "numeric",
        hour: "2-digit",
        minute: "2-digit",
      });
    } catch {
      return iso;
    }
  }

  async function scrollToBottom() {
    await tick();
    if (scroller) scroller.scrollTop = scroller.scrollHeight;
  }

  async function loadMessages(sync = true, quiet = false) {
    if (!quiet) {
      if (messages.length === 0) loading = true;
      else syncing = true;
    }
    try {
      const qs = sync ? "?sync=1" : "";
      const resp = await fetch(chatUrl(`/chat/messages/${qs}`), {
        headers: authHeaders(),
      });
      const body = await resp.json().catch(() => ({}));
      if (!resp.ok) {
        const msg = Array.isArray(body?.errors)
          ? body.errors.join("; ")
          : body?.detail || `HTTP ${resp.status}`;
        error = msg;
        if (!quiet) handleApiError(new Error(msg));
        return;
      }
      const prevLen = messages.length;
      messages = Array.isArray(body?.results) ? body.results : [];
      error = "";
      if (messages.length > prevLen) await scrollToBottom();
    } catch (err) {
      const msg = err instanceof Error ? err.message : "Could not load chat messages";
      error = msg;
      if (!quiet) toast("error", msg);
    } finally {
      loading = false;
      syncing = false;
    }
  }

  async function sendMessage(e: SubmitEvent) {
    e.preventDefault();
    const text = draft.trim();
    if (!text || sending) return;
    sending = true;
    error = "";
    try {
      const resp = await fetch(chatUrl("/chat/messages/"), {
        method: "POST",
        headers: authHeaders(true),
        body: JSON.stringify({ text }),
      });
      const body = await resp.json().catch(() => ({}));
      if (!resp.ok) {
        const msg = Array.isArray(body?.errors)
          ? body.errors.join("; ")
          : body?.detail || `HTTP ${resp.status}`;
        error = msg;
        toast("error", msg);
        return;
      }
      draft = "";
      messages = [...messages, body as ChatMessage];
      await scrollToBottom();
    } catch (err) {
      const msg = err instanceof Error ? err.message : "Failed to send message";
      error = msg;
      toast("error", msg);
    } finally {
      sending = false;
    }
  }

  onMount(() => {
    void loadMessages(true, false);
    const timer = setInterval(() => {
      if (document.visibilityState === "visible") {
        void loadMessages(true, true);
      }
    }, POLL_MS);
    return () => clearInterval(timer);
  });
</script>

<div class="mx-auto flex h-[calc(100vh-8rem)] max-w-4xl flex-col">
  <div class="mb-4 flex items-center justify-between gap-3">
    <div>
      <h1 class="text-2xl font-semibold">Team Chat</h1>
      <p class="text-sm text-text/50">Shared team group messages</p>
    </div>
    <button
      type="button"
      class="btn btn-ghost px-3 py-1.5 text-xs"
      disabled={syncing || loading}
      onclick={() => loadMessages(true, false)}
    >
      <Icon name="refresh" size={14} /> Refresh
    </button>
  </div>

  {#if error}
    <div class="mb-3 flex items-center gap-2 rounded-lg border border-error-line bg-error/10 px-3 py-2 text-sm text-error">
      <Icon name="alert" size={15} />
      <span>{error}</span>
    </div>
  {/if}

  <div class="card flex min-h-0 flex-1 flex-col overflow-hidden p-0">
    <div bind:this={scroller} class="flex-1 space-y-3 overflow-y-auto p-4">
      {#if loading}
        <p class="py-10 text-center text-sm text-text/50">Loading messages…</p>
      {:else if messages.length === 0}
        <p class="py-10 text-center text-sm text-text/40">No messages yet. Start the conversation below.</p>
      {:else}
        {#each messages as msg (msg.id)}
          <div class="flex flex-col {msg.direction === 'out' ? 'items-end' : 'items-start'}">
            <div class="mb-1 flex items-baseline gap-2 text-xs text-text/50">
              <span class="font-medium text-text/80">{msg.sender_name || "Unknown"}</span>
              <span>{formatTime(msg.created_at)}</span>
            </div>
            <div
              class="max-w-[80%] whitespace-pre-wrap break-words rounded-2xl px-3.5 py-2 text-sm {msg.direction === 'out'
                ? 'bg-primary text-white'
                : 'border border-text/10 bg-text/5 text-text'}"
            >
              {msg.text}
            </div>
          </div>
        {/each}
      {/if}
    </div>

    <form class="flex items-center gap-2 border-t border-text/10 p-3" onsubmit={sendMessage}>
      <input
        type="text"
        class="input flex-1"
        placeholder="Write a message…"
        bind:value={draft}
        disabled={sending}
        aria-label="Message text"
      />
      <button type="submit" class="btn btn-primary" disabled={sending || !draft.trim()}>
        <Icon name="send" size={15} /> Send
      </button>
    </form>
  </div>
</div>
