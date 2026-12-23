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

No Event URL or Encrypt Key is required for v1. The admin UI (`#/chat`) polls
`GET /chat/messages/?sync=1` every 10 seconds while visible. A WebSocket
long-connection worker can be added later without changing the database models
or HTTP API.

## Server Setup

1. Add `"admineverywhere.team_chat"` to `INSTALLED_APPS`.
2. Mount `path("", include("admineverywhere.team_chat.urls"))` in your URLconf.
3. Run `python manage.py migrate`.
4. Configure environment variables (or Django settings) from your brand's
   private secrets store:
   - `LARK_APP_ID`
   - `LARK_APP_SECRET`
   - `LARK_CHAT_ID`
   - Optional: `LARK_BASE_URL` (defaults to `https://open.larksuite.com`)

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
