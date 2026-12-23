#!/usr/bin/env python3
"""Configure a generated Tauri Android project for a specific brand build.

Runs AFTER `npx tauri android init` (before `tauri android build`). Supports:
  1. --app-id <reverse.dns.id>     Update applicationId in app/build.gradle.kts
                                   and sync hardcoded references in AndroidManifest.xml.
  2. --patch-file-chooser          Inject WebChromeClient.onShowFileChooser into
                                   MainActivity.kt (single + multi-file
                                   Intent.ACTION_GET_CONTENT; NO broad storage perms).
  3. --google-services <path>      Copy per-brand google-services.json from an
                                   external secret path and verify package_name matches.
  4. --enable-fcm-only             Add ONLY firebase-messaging (FCM V1) and the
                                   google-services Gradle plugin (no Firestore,
                                   Auth, Analytics, AI Logic, or App Check).

Zero hardcoded brand names, tenant IDs, or secrets.
"""
from __future__ import annotations

import argparse
import json
import re
import shutil
import sys
from pathlib import Path

APP_ID_RE = re.compile(r"^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)+$")
GRADLE_APP_ID_RE = re.compile(r'(applicationId\s*=\s*")([^"]+)(")')
FORBIDDEN_STORAGE_PERMS = (
    "android.permission.READ_EXTERNAL_STORAGE",
    "android.permission.WRITE_EXTERNAL_STORAGE",
    "android.permission.MANAGE_EXTERNAL_STORAGE",
)
FORBIDDEN_FIREBASE_ARTIFACTS = (
    "firebase-firestore",
    "firebase-auth",
    "firebase-analytics",
    "firebase-appcheck",
    "firebase-ai",
    "firebase-vertexai",
)

FILE_CHOOSER_MARKER = "// admineverywhere:onShowFileChooser"
FILE_CHOOSER_SNIPPET = f"""
  {FILE_CHOOSER_MARKER}
  private var fileChooserCallback: android.webkit.ValueCallback<Array<android.net.Uri>>? = null
  private val fileChooserRequestCode = 4102

  override fun onWebViewCreate(webView: android.webkit.WebView) {{
    super.onWebViewCreate(webView)
    webView.webChromeClient = object : android.webkit.WebChromeClient() {{
      override fun onShowFileChooser(
        view: android.webkit.WebView?,
        filePathCallback: android.webkit.ValueCallback<Array<android.net.Uri>>?,
        fileChooserParams: FileChooserParams?,
      ): Boolean {{
        fileChooserCallback?.onReceiveValue(null)
        fileChooserCallback = filePathCallback
        val intent = android.content.Intent(android.content.Intent.ACTION_GET_CONTENT).apply {{
          addCategory(android.content.Intent.CATEGORY_OPENABLE)
          val accepts = fileChooserParams?.acceptTypes?.filter {{ it.isNotBlank() }} ?: emptyList()
          type = if (accepts.size == 1) accepts[0] else "*/*"
          if (accepts.size > 1) {{
            putExtra(android.content.Intent.EXTRA_MIME_TYPES, accepts.toTypedArray())
          }}
          if (fileChooserParams?.mode == FileChooserParams.MODE_OPEN_MULTIPLE) {{
            putExtra(android.content.Intent.EXTRA_ALLOW_MULTIPLE, true)
          }}
        }}
        return try {{
          @Suppress("DEPRECATION")
          startActivityForResult(
            android.content.Intent.createChooser(intent, "Select file"),
            fileChooserRequestCode,
          )
          true
        }} catch (_: Exception) {{
          fileChooserCallback?.onReceiveValue(null)
          fileChooserCallback = null
          false
        }}
      }}
    }}
  }}

  @Suppress("DEPRECATION")
  override fun onActivityResult(requestCode: Int, resultCode: Int, data: android.content.Intent?) {{
    super.onActivityResult(requestCode, resultCode, data)
    if (requestCode != fileChooserRequestCode) return
    val callback = fileChooserCallback ?: return
    fileChooserCallback = null
    if (resultCode != android.app.Activity.RESULT_OK || data == null) {{
      callback.onReceiveValue(null)
      return
    }}
    val uris = mutableListOf<android.net.Uri>()
    data.clipData?.let {{ clip ->
      for (i in 0 until clip.itemCount) {{
        clip.getItemAt(i)?.uri?.let {{ uris.add(it) }}
      }}
    }} ?: data.data?.let {{ uris.add(it) }}
    callback.onReceiveValue(if (uris.isEmpty()) null else uris.toTypedArray())
  }}
"""


def validate_app_id(app_id: str) -> str:
    cleaned = (app_id or "").strip()
    if not APP_ID_RE.match(cleaned):
        raise ValueError(
            f"Invalid Android applicationId {app_id!r}: expected lowercase reverse-DNS like 'com.example.admin'"
        )
    return cleaned


def read_gradle_app_id(gradle_path: Path) -> str | None:
    m = GRADLE_APP_ID_RE.search(gradle_path.read_text())
    return m.group(2) if m else None


def check_no_forbidden_perms(manifest_path: Path) -> None:
    if not manifest_path.is_file():
        return
    text = manifest_path.read_text()
    found = [p for p in FORBIDDEN_STORAGE_PERMS if p in text]
    if found:
        raise ValueError("AndroidManifest.xml contains forbidden broad storage permissions: " + ", ".join(found))


def check_no_forbidden_firebase(gradle_path: Path) -> None:
    if not gradle_path.is_file():
        return
    text = gradle_path.read_text()
    found = [a for a in FORBIDDEN_FIREBASE_ARTIFACTS if a in text]
    if found:
        raise ValueError("build.gradle.kts contains disallowed Firebase artifacts (FCM V1 only): " + ", ".join(found))


def update_app_id(android_dir: Path, new_app_id: str) -> str | None:
    new_app_id = validate_app_id(new_app_id)
    gradle_path = android_dir / "app" / "build.gradle.kts"
    if not gradle_path.is_file():
        raise FileNotFoundError(f"Gradle file not found: {gradle_path}")
    text = gradle_path.read_text()
    m = GRADLE_APP_ID_RE.search(text)
    if not m:
        raise ValueError(f'Could not locate applicationId = "..." in {gradle_path}')
    old_app_id = m.group(2)
    gradle_path.write_text(GRADLE_APP_ID_RE.sub(rf"\g<1>{new_app_id}\g<3>", text, count=1))
    manifest_path = android_dir / "app" / "src" / "main" / "AndroidManifest.xml"
    if manifest_path.is_file() and old_app_id and old_app_id != new_app_id:
        manifest_path.write_text(manifest_path.read_text().replace(old_app_id, new_app_id))
    check_no_forbidden_perms(manifest_path)
    return old_app_id


def patch_file_chooser(android_dir: Path) -> Path:
    java_root = android_dir / "app" / "src" / "main" / "java"
    matches = sorted(java_root.rglob("MainActivity.kt")) if java_root.is_dir() else []
    if not matches:
        raise FileNotFoundError(f"MainActivity.kt not found under {java_root}")
    target = matches[0]
    src = target.read_text()
    if FILE_CHOOSER_MARKER in src:
        return target
    close_idx = src.rfind("}")
    if close_idx == -1:
        raise ValueError(f"Unexpected MainActivity.kt shape (no closing brace): {target}")
    target.write_text(src[:close_idx].rstrip() + "\n" + FILE_CHOOSER_SNIPPET + "}\n")
    return target


def install_google_services(android_dir: Path, source_path: Path, expected_app_id: str | None = None) -> Path:
    if not source_path.is_file():
        raise FileNotFoundError(f"google-services.json not found: {source_path}")
    data = json.loads(source_path.read_text())
    clients = data.get("client")
    if not isinstance(clients, list) or not clients:
        raise ValueError("google-services.json must contain a non-empty 'client' list")
    packages = [
        pkg for entry in clients
        if (pkg := (entry or {}).get("client_info", {}).get("android_client_info", {}).get("package_name"))
    ]
    gradle_path = android_dir / "app" / "build.gradle.kts"
    target_id = expected_app_id or (read_gradle_app_id(gradle_path) if gradle_path.is_file() else None)
    if target_id and target_id not in packages:
        raise ValueError(f"google-services.json package mismatch: expected {target_id!r}, found {packages!r}")
    dest = android_dir / "app" / "google-services.json"
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source_path, dest)
    return dest


def enable_fcm_only(android_dir: Path, fcm_version: str = "24.1.0") -> Path:
    gradle_path = android_dir / "app" / "build.gradle.kts"
    if not gradle_path.is_file():
        raise FileNotFoundError(f"Gradle file not found: {gradle_path}")
    text = gradle_path.read_text()
    check_no_forbidden_firebase(gradle_path)
    if "com.google.gms.google-services" not in text:
        pm = re.search(r"plugins\s*\{", text)
        if not pm:
            raise ValueError(f"Could not find plugins {{ block in {gradle_path}")
        text = text[:pm.end()] + '\n    id("com.google.gms.google-services")' + text[pm.end():]
    if "com.google.firebase:firebase-messaging" not in text:
        dm = re.search(r"dependencies\s*\{", text)
        if not dm:
            raise ValueError(f"Could not find dependencies {{ block in {gradle_path}")
        text = text[:dm.end()] + f'\n    implementation("com.google.firebase:firebase-messaging:{fcm_version}")' + text[dm.end():]
    gradle_path.write_text(text)
    check_no_forbidden_firebase(gradle_path)
    return gradle_path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--android-dir", default="app/src-tauri/gen/android")
    parser.add_argument("--app-id", default=None)
    parser.add_argument("--patch-file-chooser", action="store_true")
    parser.add_argument("--google-services", default=None)
    parser.add_argument("--enable-fcm-only", action="store_true")
    args = parser.parse_args(argv)
    android_dir = Path(args.android_dir)
    try:
        if args.app_id:
            old = update_app_id(android_dir, args.app_id)
            print(f"Updated applicationId: {old} -> {args.app_id}")
        if args.patch_file_chooser:
            print(f"Patched onShowFileChooser: {patch_file_chooser(android_dir)}")
        if args.enable_fcm_only:
            print(f"Enabled FCM V1 only: {enable_fcm_only(android_dir)}")
        if args.google_services:
            print(f"Installed google-services.json: {install_google_services(android_dir, Path(args.google_services), args.app_id)}")
    except (FileNotFoundError, ValueError, json.JSONDecodeError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
