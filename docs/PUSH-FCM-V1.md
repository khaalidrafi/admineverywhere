# Push Notifications (FCM V1 Only)

`admineverywhere.push_fcm` wires Android push alerts using Firebase Cloud
Messaging **HTTP V1 only**.

Do **not** add Firestore, Firebase Auth, Analytics, AI Logic, or App Check.

## Backend Setup

1. Add `"admineverywhere.push_fcm"` to `INSTALLED_APPS`.
2. Mount `path("", include("admineverywhere.push_fcm.urls"))` in your URLconf.
3. Run `python manage.py migrate`.
4. Supply `FCM_SERVICE_ACCOUNT` strictly from your brand's private server
   secrets (either the JSON string itself or a filesystem path to the JSON
   file outside git). Never commit service account keys into this repository.

Endpoints (staff token auth required):

- `POST /push/register/` — `{ "token": "...", "platform": "android" }`
- `POST /push/unregister/` — `{ "token": "..." }`

Invalid or expired device tokens returning HTTP `404` / `UNREGISTERED` are
automatically deactivated.

## Android Build Setup

Keep each brand's `google-services.json` in its own private vault and copy it
at build time after `npx tauri android init`:

```bash
python3 scripts/configure_android_brand.py \
  --android-dir app/src-tauri/gen/android \
  --app-id com.example.admin \
  --enable-fcm-only \
  --google-services /path/to/private-vault/google-services.json
```

`configure_android_brand.py` verifies that `google-services.json` contains the
matching `package_name` and adds only `com.google.firebase:firebase-messaging`.
A secret-free placeholder lives at
`plugin/src/admineverywhere/android_push/google-services.example.json`.

## Per-Brand App ID Configuration

Set `"appId"` in your brand's `brand.json`, or pass `--app-id <reverse.dns.id>`
to `python manage.py build_admin`. That updates `src-tauri/tauri.conf.json`'s
`identifier`. Pass the same ID to `configure_android_brand.py --app-id` to
update `applicationId` in `build.gradle.kts` and keep embedded manifest
references in sync.
