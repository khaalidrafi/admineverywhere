/** Generic helpers for detecting image URLs and extracting gallery entries
 *  without hardcoding model, brand, or backend field names.
 */

export interface GalleryItem {
  id?: string | number;
  url: string;
  alt?: string;
}

const IMAGE_EXT_RE = /\.(png|jpe?g|webp|gif|svg|avif)(\?.*|#.*)?$/i;
const URL_KEYS = ["url", "image", "src", "file", "thumbnail", "photo"];

export function isImageUrl(value: unknown): value is string {
  if (typeof value !== "string") return false;
  const s = value.trim();
  if (!s) return false;
  if (/^data:image\/(png|jpe?g|webp|gif|svg\+xml);base64,/i.test(s)) return true;
  if (/^https?:\/\//i.test(s) || s.startsWith("/")) {
    return IMAGE_EXT_RE.test(s);
  }
  return false;
}

export function extractGalleryItems(value: unknown): GalleryItem[] {
  if (!Array.isArray(value)) return [];
  const out: GalleryItem[] = [];
  for (const entry of value) {
    if (typeof entry === "string" && entry.trim()) {
      out.push({ url: entry.trim() });
      continue;
    }
    if (entry && typeof entry === "object") {
      const obj = entry as Record<string, any>;
      let url = "";
      for (const k of URL_KEYS) {
        if (typeof obj[k] === "string" && obj[k].trim()) {
          url = obj[k].trim();
          break;
        }
      }
      if (!url) continue;
      out.push({
        ...(obj.id !== undefined ? { id: obj.id } : {}),
        url,
        ...(typeof obj.alt === "string" ? { alt: obj.alt } : {}),
      });
    }
  }
  return out;
}
