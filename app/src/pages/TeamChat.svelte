<script module>
  export const meta = { title: "Team Chat", path: "/chat", nav: "main", icon: "chat", order: 25 };
</script>

<script lang="ts">
  /** Team Chat — shared group bridge backed by the optional team_chat module.
   *
   *  Optimized for Lark Starter plan API quotas:
   *  - Polls every 60s by default (and adapts to server next_poll_after_seconds).
   *  - Pauses polling while the tab is hidden; resumes only when cooldown elapsed.
   *  - Uses incremental after_id fetching so payloads stay small.
   *  Direct deep-link route: #/chat.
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

  const DEFAULT_POLL_MS = 60_000;
  const MIN_POLL_MS = 30_000;

  let messages = $state<ChatMessage[]>([]);
  let draft = $state("");
  let loading = $state(true);
  let syncing = $state(false);
  let sending = $state(false);
  let error = $state("");
  let scroller: HTMLDivElement | undefined = $state();
  let pollTimer: ReturnType<typeof setTimeout> | undefined;
  let lastFetchAt = 0;
  let pollDelayMs = DEFAULT_POLL_MS;
  let destroyed = false;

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

  function scheduleNextPoll(delayMs = pollDelayMs) {
    if (pollTimer) clearTimeout(pollTimer);
    if (destroyed) return;
    pollTimer = setTimeout(() => {
      if (document.visibilityState === "visible") {
        void loadMessages(true, true);
      } else {
        scheduleNextPoll(pollDelayMs);
      }
    }, Math.max(MIN_POLL_MS, delayMs));
  }

  async function loadMessages(sync = true, quiet = false) {
    if (!quiet) {
      if (messages.length === 0) loading = true;
      else syncing = true;
    }
    try {
      const params = new URLSearchParams();
      if (sync) params.set("sync", "1");
      const lastId = messages.length > 0 ? messages[messages.length - 1].id : null;
      if (lastId !== null) params.set("after_id", String(lastId));
      const qs = params.toString() ? `?${params.toString()}` : "";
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
      lastFetchAt = Date.now();
      if (typeof body?.next_poll_after_seconds === "number" && body.next_poll_after_seconds > 0) {
        pollDelayMs = Math.max(MIN_POLL_MS, body.next_poll_after_seconds * 1000);
      }
      const incoming: ChatMessage[] = Array.isArray(body?.results) ? body.results : [];
      if (lastId !== null && incoming.length > 0) {
        const existingIds = new Set(messages.map((m) => m.id));
        const merged = [...messages, ...incoming.filter((m) => !existingIds.has(m.id))];
        const grew = merged.length > messages.length;
        messages = merged;
        if (grew) await scrollToBottom();
      } else if (lastId === null) {
        messages = incoming;
        if (incoming.length > 0) await scrollToBottom();
      }
      error = "";
    } catch (err) {
      const msg = err instanceof Error ? err.message : "Could not load chat messages";
      error = msg;
      if (!quiet) toast("error", msg);
    } finally {
      loading = false;
      syncing = false;
      scheduleNextPoll(pollDelayMs);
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

  function onVisibilityChange() {
    if (document.visibilityState === "visible" && Date.now() - lastFetchAt >= pollDelayMs) {
      void loadMessages(true, true);
    }
  }

  onMount(() => {
    void loadMessages(true, false);
    document.addEventListener("visibilitychange", onVisibilityChange);
    return () => {
      destroyed = true;
      if (pollTimer) clearTimeout(pollTimer);
      document.removeEventListener("visibilitychange", onVisibilityChange);
    };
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
