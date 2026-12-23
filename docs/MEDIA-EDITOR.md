# Schema-Driven Media Editor

Media editing is discovered automatically from the backend's OpenAPI schema
with zero hardcoded model, brand, or field names.

## Discovery Contract (`app/src/lib/openapi.ts`)

- **`mediaUploadActions`**: auto-discovered from `multipart/form-data`
  `POST <detailPath><action>/` endpoints.
- **`gallery`**: auto-discovered gallery upload endpoint (`POST`) plus optional
  item delete endpoint (`DELETE`).
- **`publicGalleryField`**: response array field used as a read fallback for
  existing image thumbnails.

## UI Components

- **`MediaEditor.svelte`**: renders thumbnails, single/multi-file upload
  buttons, optional item delete controls, and opens `MediaLightbox.svelte` on
  tap. Mounted inside `RecordForm.svelte` for existing records whenever a model
  exposes media capabilities.
- **`MediaLightbox.svelte`**: full-screen tap-to-zoom preview supporting
  Escape key, backdrop tap, and close button.
- **`DataTable.svelte`** & **`RecordForm.svelte`**: display clickable inline
  thumbnails for image URL string fields and gallery arrays.

## Android WebView File Picker

After running `npx tauri android init`, enable single and multi-file picking
in `MainActivity.kt` without adding broad storage permissions:

```bash
python3 scripts/configure_android_brand.py \
  --android-dir app/src-tauri/gen/android \
  --patch-file-chooser
```

This injects `WebChromeClient.onShowFileChooser` using
`Intent.ACTION_GET_CONTENT` and `Intent.EXTRA_ALLOW_MULTIPLE`. It does **not**
request `READ_EXTERNAL_STORAGE`, `WRITE_EXTERNAL_STORAGE`, or
`MANAGE_EXTERNAL_STORAGE`.
