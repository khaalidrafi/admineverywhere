/** Safe deep-link routing helper for push notification taps.
 *
 *  Validates incoming notification payloads so external data can only navigate
 *  to relative in-app hash routes (e.g. "/chat" to the Team Chat page).
 */
import { hashHref, navigate } from "./router";

export interface PushDeepLinkPayload {
  route?: unknown;
  type?: unknown;
}

const DEFAULT_CHAT_ROUTE = "/chat";
const CONTROL_CHAR_RE = /[\u0000-\u001f\u007f]/;

/** Return a safe relative route beginning with "/", or null if rejected. */
export function sanitizePushRoute(raw: unknown): string | null {
  if (typeof raw !== "string") return null;
  let route = raw.trim();
  if (!route) return null;
  if (route.startsWith("#")) route = route.slice(1);
  if (!route.startsWith("/") || route.startsWith("//")) return null;
  if (route.includes("\\") || CONTROL_CHAR_RE.test(route)) return null;
  if (/^[a-z][a-z0-9+.-]*:/i.test(route)) return null;
  return route;
}

/** Resolve a push payload to a safe target route, defaulting chat alerts to /chat. */
export function resolvePushRoute(payload: PushDeepLinkPayload | null | undefined): string | null {
  if (!payload || typeof payload !== "object") return null;
  const direct = sanitizePushRoute(payload.route);
  if (direct) return direct;
  if (payload.type === "chat") return DEFAULT_CHAT_ROUTE;
  return null;
}

/** Navigate to the validated route from a push notification tap. */
export function openPushDeepLink(payload: PushDeepLinkPayload | null | undefined): string | null {
  const target = resolvePushRoute(payload);
  if (!target) return null;
  navigate(hashHref(target));
  return target;
}
