# Team Chat (Optional Lark Group Bridge)

`admineverywhere.team_chat` is an optional Django app that bridges one shared
team group inside the admin app to an international Lark Custom App
(`https://open.larksuite.com`) using `tenant_access_token`.

## Required Lark Scopes (7 Base Scopes Only)

Enable only these scopes on the Lark Custom App:

- `im:message:send_as_bot`
- `im:message:readonly`
- `im:message.group_msg`
- `im:chat:read`
- `im:chat.members:read`
- `contact:contact.base:readonly`
- `contact:user.base:readonly`

No Event URL or Encrypt Key is required for v1. A WebSocket long-connection
worker can be added later without changing the database models or HTTP API.

## Starter-Plan Quota Optimizations

To stay well within Lark Starter plan OpenAPI request limits:

- **Shared `tenant_access_token` cache**: cached in Django's `cache` (refreshed
  5 minutes before expiry) so requests do not mint a new auth token per call.
- **Shared sync cooldown**: `LARK_SYNC_MIN_INTERVAL_SECONDS` (default `60`s)
  ensures multiple open admin tabs share one upstream `list_messages` poll and
  serve stored DB messages during the cooldown window.
- **Incremental `start_time` cursor & smaller pages**: subsequent polls pass
  `start_time` (newest stored timestamp minus 5s overlap) with
  `LARK_SYNC_PAGE_SIZE` (default `20`).
- **Rate-limit backoff**: HTTP `429` or Lark error code `99991400` triggers a
  temporary backoff (`LARK_BACKOFF_SECONDS`, default `120`s) instead of
  retrying aggressively.
- **Adaptive client polling**: `#/chat` polls every 60s by default (honoring
  `next_poll_after_seconds`), pauses while the tab is hidden, and sends
  `after_id` for compact incremental responses.

## Server Setup

1. Add `"admineverywhere.team_chat"` to `INSTALLED_APPS`.
2. Mount `path("", include("admineverywhere.team_chat.urls"))` in your URLconf.
3. Run `python manage.py migrate`.
4. Configure environment variables (or Django settings) from your brand's
   private secrets store:
   - `LARK_APP_ID`
   - `LARK_APP_SECRET`
   - `LARK_CHAT_ID` (optional fallback if set in the app UI / DB)
   - Optional: `LARK_BASE_URL` (defaults to `https://open.larksuite.com`)
   - Optional: `LARK_SYNC_MIN_INTERVAL_SECONDS` (default `60`)
   - Optional: `LARK_SYNC_PAGE_SIZE` (default `20`, max `50`)
   - Optional: `LARK_BACKOFF_SECONDS` (default `120`)

## Choosing the Lark Chat Group

Superusers can set or change the active Lark group (`oc_...`) directly inside
the admin app (`#/chat` → **Group** button), in Django admin
(`TeamChatSettings`), or via the HTTP API:

- `GET /chat/settings/` (staff): returns `lark_chat_id`, `source`
  (`"database"`, `"env"`, or `""`), `can_edit`, and `updated_at`. Pass
  `?list_chats=1` (superuser only) to fetch groups the bot belongs to using the
  existing `im:chat:read` scope.
- `PUT /chat/settings/` (superuser only): saves `{"lark_chat_id": "oc_..."}` to
  the singleton `TeamChatSettings` row (`pk=1`). Send `{"lark_chat_id": ""}` to
  clear the database override and fall back to `LARK_CHAT_ID`.

Precedence: `TeamChatSettings` (database) overrides `LARK_CHAT_ID` (Django
settings / environment variable).

## Staff User Mapping (`ou_...`)

Map each Django staff user to their Lark `open_id` (`ou_...`) via Django admin
or `PUT /chat/mapping/`:

- **Inbound (Lark -> Admin)**: `sync_incoming_messages` resolves the sender's
  `open_id` to the matching DB staff user when mapped.
- **Outbound (Admin -> Lark)**: Because `POST /open-apis/im/v1/messages`
  accepts `tenant_access_token` only, the bridge sends via the bot and attaches
  the staff sender's display name (`<name>: <text>`).

## CLI Sync

```bash
python manage.py sync_lark_chat
```

## Deep-Link Route

Push notifications for new chat messages set `data.route = "/chat"`. The
frontend helper `app/src/lib/pushDeepLink.ts` validates the relative route and
navigates directly to `#/chat`.
