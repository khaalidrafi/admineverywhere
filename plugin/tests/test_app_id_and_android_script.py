"""Tests for per-brand appId configuration and configure_android_brand.py."""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path
import pytest
from admineverywhere import branding

SCRIPT_PATH = Path(__file__).resolve().parents[2] / "scripts" / "configure_android_brand.py"


def _load_android_script():
    spec = importlib.util.spec_from_file_location("configure_android_brand", SCRIPT_PATH)
    mod = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(mod)
    return mod


def _minimal_brand(**extra):
    base = {
        "appName": "Example Admin",
        "colors": {"primary": "#112233", "accent": "#445566", "bg": "#ffffff", "surface": "#f5f5f5", "text": "#111111"},
        "radius": "0.5rem",
        "font": "Inter",
    }
    base.update(extra)
    return base


def test_branding_validates_and_patches_app_id(tmp_path):
    assert branding.normalize_app_id("com.example.admin") == "com.example.admin"
    with pytest.raises(ValueError):
        branding.normalize_app_id("Com.Example.Admin")
    assert any("appId" in e for e in branding.validate_brand(_minimal_brand(appId="INVALID")))
    app_dir = tmp_path / "app"
    tauri_dir = app_dir / "src-tauri"
    tauri_dir.mkdir(parents=True)
    conf_path = tauri_dir / "tauri.conf.json"
    conf_path.write_text(json.dumps({"productName": "Stock", "identifier": "com.khaalidrafi.admineverywhere", "app": {"windows": [{"title": "Stock"}], "security": {"csp": "default-src 'self'; connect-src 'self' https://API_HOST"}}}))
    brand_file = tmp_path / "brand.json"
    brand_file.write_text(json.dumps(_minimal_brand(appId="com.example.brand")))
    assert branding.inject_brand(app_dir, brand_file)["app_id"] == "com.example.brand"
    assert json.loads(conf_path.read_text())["identifier"] == "com.example.brand"
    assert branding.inject_brand(app_dir, brand_file, app_id="com.example.override")["app_id"] == "com.example.override"
    assert json.loads(conf_path.read_text())["identifier"] == "com.example.override"


def test_configure_android_brand_updates_id_chooser_and_fcm_only(tmp_path):
    mod = _load_android_script()
    android_dir = tmp_path / "android"
    gradle_path = android_dir / "app" / "build.gradle.kts"
    manifest_path = android_dir / "app" / "src" / "main" / "AndroidManifest.xml"
    main_kt = android_dir / "app" / "src" / "main" / "java" / "com" / "example" / "MainActivity.kt"
    gradle_path.parent.mkdir(parents=True)
    manifest_path.parent.mkdir(parents=True)
    main_kt.parent.mkdir(parents=True)
    gradle_path.write_text('plugins {\n    id("com.android.application")\n}\nandroid {\n    defaultConfig {\n        applicationId = "com.khaalidrafi.admineverywhere"\n    }\n}\ndependencies {\n    implementation("androidx.core:core-ktx:1.12.0")\n}\n')
    manifest_path.write_text('<manifest><application><provider android:authorities="com.khaalidrafi.admineverywhere.fileprovider" /><receiver android:name=".WidgetReceiver"><intent-filter><action android:name="com.khaalidrafi.admineverywhere.UPDATE_WIDGET" /></intent-filter></receiver></application></manifest>\n')
    main_kt.write_text("package com.example\nclass MainActivity : TauriActivity() {\n}\n")
    assert mod.update_app_id(android_dir, "com.example.custom") == "com.khaalidrafi.admineverywhere"
    assert 'applicationId = "com.example.custom"' in gradle_path.read_text()
    assert "com.example.custom.fileprovider" in manifest_path.read_text()
    assert "com.example.custom.UPDATE_WIDGET" in manifest_path.read_text()
    mod.patch_file_chooser(android_dir)
    mod.patch_file_chooser(android_dir)
    kt = main_kt.read_text()
    assert kt.count(mod.FILE_CHOOSER_MARKER) == 1 and "onShowFileChooser" in kt and "EXTRA_ALLOW_MULTIPLE" in kt
    for perm in mod.FORBIDDEN_STORAGE_PERMS:
        assert perm not in kt and perm not in manifest_path.read_text()
    mod.enable_fcm_only(android_dir)
    gt = gradle_path.read_text()
    assert 'id("com.google.gms.google-services")' in gt and "com.google.firebase:firebase-messaging:" in gt
    for forbidden in mod.FORBIDDEN_FIREBASE_ARTIFACTS:
        assert forbidden not in gt
    bad_gs = tmp_path / "bad.json"
    bad_gs.write_text(json.dumps({"client": [{"client_info": {"android_client_info": {"package_name": "com.wrong.app"}}}]}))
    with pytest.raises(ValueError, match="mismatch"):
        mod.install_google_services(android_dir, bad_gs, expected_app_id="com.example.custom")
    good_gs = tmp_path / "good.json"
    good_gs.write_text(json.dumps({"client": [{"client_info": {"android_client_info": {"package_name": "com.example.custom"}}}]}))
    assert mod.install_google_services(android_dir, good_gs, expected_app_id="com.example.custom").is_file()
