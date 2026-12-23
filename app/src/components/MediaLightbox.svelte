<script lang="ts">
  /** Tap-to-zoom full-screen image preview lightbox. */
  import Icon from "./Icon.svelte";

  let {
    src,
    alt = "Image preview",
    onclose,
  }: {
    src: string;
    alt?: string;
    onclose: () => void;
  } = $props();

  function onKeydown(e: KeyboardEvent) {
    if (e.key === "Escape") onclose();
  }
</script>

<svelte:window onkeydown={onKeydown} />

<!-- svelte-ignore a11y_click_events_have_key_events a11y_no_static_element_interactions -->
<div
  class="fixed inset-0 z-50 flex items-center justify-center bg-black/85 p-4 backdrop-blur-sm"
  role="dialog"
  aria-modal="true"
  aria-label={alt}
  onclick={onclose}
>
  <button
    type="button"
    class="absolute right-4 top-4 rounded-full bg-white/15 p-2 text-white hover:bg-white/25"
    aria-label="Close image preview"
    onclick={onclose}
  >
    <Icon name="x" size={20} />
  </button>
  <!-- svelte-ignore a11y_click_events_have_key_events a11y_no_noninteractive_element_interactions -->
  <img
    src={src}
    alt={alt}
    class="max-h-[90vh] max-w-[92vw] rounded-lg object-contain shadow-2xl"
    onclick={(e) => e.stopPropagation()}
  />
</div>
