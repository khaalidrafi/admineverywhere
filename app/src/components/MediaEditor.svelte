<script lang="ts">
  /** Schema-driven media editor.
   *
   *  Supports:
   *  - mediaUploadActions (POST multipart/form-data <detailPath><action>/)
   *  - gallery (POST multipart/form-data + optional item DELETE)
   *  - publicGalleryField read fallback for preview thumbnails
   *  - Tap-to-zoom MediaLightbox for every thumbnail
   *
   *  Zero hardcoded model, brand, or backend field names.
   */
  import { get } from "svelte/store";
  import { app, effectiveConfig, handleApiError, toast } from "../lib/stores";
  import { extractGalleryItems, type GalleryItem } from "../lib/mediaUrl";
  import MediaLightbox from "./MediaLightbox.svelte";
  import Icon from "./Icon.svelte";
  import type { MediaUploadAction, ModelSpec, RecordRow } from "../lib/types";

  let {
    model,
    record,
    onupdated,
  }: {
    model: ModelSpec;
    record: RecordRow;
    onupdated?: () => void;
  } = $props();

  let busy = $state(false);
  let error = $state("");
  let lightbox = $state<GalleryItem | null>(null);

  const items = $derived<GalleryItem[]>(
    model.publicGalleryField ? extractGalleryItems(record[model.publicGalleryField]) : [],
  );

  function fillId(template: string, id: string | number): string {
    return template.replace("{id}", encodeURIComponent(String(id)));
  }

  function apiUrl(path: string): string {
    return `${effectiveConfig().apiUrl.replace(/\/+$/, "")}${path}`;
  }

  function authHeaders(): Record<string, string> {
    const token = get(app).token;
    return token ? { Authorization: `Token ${token}` } : {};
  }

  async function uploadFiles(pathTemplate: string, fieldName: string, files: FileList | null, multiple: boolean) {
    if (!files || files.length === 0 || record.id === undefined || busy) return;
    busy = true;
    error = "";
    try {
      const form = new FormData();
      if (multiple) {
        for (const f of Array.from(files)) form.append(fieldName, f);
      } else {
        form.append(fieldName, files[0]);
      }
      const resp = await fetch(apiUrl(fillId(pathTemplate, record.id)), {
        method: "POST",
        headers: authHeaders(),
        body: form,
      });
      if (!resp.ok) {
        const body = await resp.json().catch(() => ({}));
        throw new Error(body?.detail || `Upload failed (HTTP ${resp.status})`);
      }
      toast("success", "Media uploaded");
      onupdated?.();
    } catch (err) {
      error = err instanceof Error ? err.message : "Upload failed";
      handleApiError(err);
    } finally {
      busy = false;
    }
  }

  async function deleteGalleryItem(item: GalleryItem) {
    if (!model.gallery?.deletePath || record.id === undefined || item.id === undefined || busy) return;
    busy = true;
    error = "";
    try {
      let path = fillId(model.gallery.deletePath, record.id);
      path = path.replace(/\{[^}]+\}/, encodeURIComponent(String(item.id)));
      const resp = await fetch(apiUrl(path), {
        method: "DELETE",
        headers: authHeaders(),
      });
      if (!resp.ok && resp.status !== 204) {
        throw new Error(`Delete failed (HTTP ${resp.status})`);
      }
      toast("success", "Image removed");
      onupdated?.();
    } catch (err) {
      error = err instanceof Error ? err.message : "Delete failed";
      handleApiError(err);
    } finally {
      busy = false;
    }
  }

  function triggerAction(action: MediaUploadAction, input: HTMLInputElement) {
    void uploadFiles(action.path, action.fileField, input.files, action.multiple);
    input.value = "";
  }
</script>

<div class="space-y-3">
  <div class="flex items-center justify-between">
    <h3 class="text-xs font-semibold uppercase tracking-wider text-text/50">Media</h3>
    {#if busy}<span class="text-xs text-text/50">Uploading…</span>{/if}
  </div>

  {#if error}
    <p class="text-xs text-red-400">{error}</p>
  {/if}

  {#if items.length > 0}
    <div class="flex flex-wrap gap-2">
      {#each items as item, idx (item.id ?? item.url)}
        <div class="group relative overflow-hidden rounded-lg border border-text/15">
          <button
            type="button"
            class="block"
            title={item.alt ?? "Tap to zoom image"}
            onclick={() => (lightbox = item)}
          >
            <img
              src={item.url}
              alt={item.alt ?? `Image ${idx + 1}`}
              class="h-20 w-20 object-cover"
              loading="lazy"
            />
          </button>
          {#if model.gallery?.deletePath && item.id !== undefined}
            <button
              type="button"
              class="absolute right-1 top-1 rounded-full bg-black/70 p-1 text-white opacity-90 hover:bg-black"
              aria-label="Delete image"
              disabled={busy}
              onclick={() => deleteGalleryItem(item)}
            >
              <Icon name="trash" size={12} />
            </button>
          {/if}
        </div>
      {/each}
    </div>
  {/if}

  <div class="flex flex-wrap gap-2">
    {#each model.mediaUploadActions ?? [] as action (action.name)}
      <label class="btn btn-ghost cursor-pointer px-3 py-1.5 text-xs">
        <Icon name="plus" size={14} /> {action.label}
        <input
          type="file"
          accept="image/*"
          multiple={action.multiple}
          class="hidden"
          disabled={busy}
          onchange={(e) => triggerAction(action, e.currentTarget as HTMLInputElement)}
        />
      </label>
    {/each}

    {#if model.gallery}
      <label class="btn btn-ghost cursor-pointer px-3 py-1.5 text-xs">
        <Icon name="plus" size={14} /> Add to gallery
        <input
          type="file"
          accept="image/*"
          multiple={model.gallery.multiple}
          class="hidden"
          disabled={busy}
          onchange={(e) => {
            const el = e.currentTarget as HTMLInputElement;
            void uploadFiles(model.gallery!.uploadPath, model.gallery!.fileField, el.files, model.gallery!.multiple);
            el.value = "";
          }}
        />
      </label>
    {/if}
  </div>
</div>

{#if lightbox}
  <MediaLightbox src={lightbox.url} alt={lightbox.alt ?? "Image preview"} onclose={() => (lightbox = null)} />
{/if}
