from __future__ import annotations

import copy
import json
import os
import tempfile
from pathlib import Path

from .config import config

DEFAULT_SETTINGS: dict = {
    "version": 1,
    "ai": {
        "providerPreset": "gemini",
        "baseUrl": "https://generativelanguage.googleapis.com/v1beta/openai",
        "apiKey": "",
        "coachModel": "gemini-2.5-pro",
        "visionModel": "gemini-2.5-flash",
        "audioModel": "gemini-2.5-flash",
        "visionDetail": "high",
        "autoCoachAfterAnalysis": True,
    },
    "coach": {
        "defaultGenreProfile": "classical",
        "strictness": "balanced",
        "tone": "supportive",
        "ignoreRecordingQuality": True,
        "globalPracticeNotes": "",
    },
    "audio": {
        "disableAgc": True,
        "disableNoiseSuppression": True,
        "disableEchoCancellation": True,
        "preferredMidiInput": "",
        "latencyOffsetMs": 0,
        "metronomeVolume": 0.6,
    },
    "sheet": {
        "autoRunStaticQa": True,
        "showAiPedalOverlay": True,
        "showDynamicsOverlay": True,
        "showPracticeHeatmap": True,
        "defaultZoom": 0.78,
    },
    "storage": {
        "provider": "local",
        "b2EndpointUrl": "https://s3.us-west-004.backblazeb2.com",
        "b2Region": "us-west-004",
        "b2BucketName": "",
        "b2KeyId": "",
        "b2ApplicationKey": "",
        "b2PublicCdnUrl": "",
        "autoPruneUnstarredDays": 90,
    },
    "google": {
        "clientId": "",
        "clientSecret": "",
    },
}


def mask_secret(val: str) -> str:
    s = str(val or "").strip()
    if not s:
        return ""
    if len(s) <= 8:
        return "••••••••"
    return f"{s[:4]}••••{s[-4:]}"


def is_masked(val: str) -> bool:
    return "••••" in str(val or "")


def _deep_merge(base: dict, patch: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in patch.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def _write_json_atomic(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".settings-", suffix=".tmp", dir=str(path.parent))
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=2)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_name, path)
        os.chmod(path, 0o600)
    except Exception:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)
        raise


def load_settings_raw(settings_path: Path | None = None) -> dict:
    path = settings_path or config.resolved_settings_file
    merged = copy.deepcopy(DEFAULT_SETTINGS)

    # Apply environment defaults before persisted settings.json so env-based setup works out of the box
    if config.musix_ai_base_url.strip():
        merged["ai"]["baseUrl"] = config.musix_ai_base_url.strip().rstrip("/")
        if not config.musix_ai_provider_preset.strip():
            merged["ai"]["providerPreset"] = "local_bridge"
    if config.musix_ai_provider_preset.strip():
        merged["ai"]["providerPreset"] = config.musix_ai_provider_preset.strip()
    if config.musix_ai_api_key.strip():
        merged["ai"]["apiKey"] = config.musix_ai_api_key.strip()
    if config.musix_ai_model.strip():
        merged["ai"]["coachModel"] = config.musix_ai_model.strip()
    if config.musix_ai_vision_model.strip():
        merged["ai"]["visionModel"] = config.musix_ai_vision_model.strip()

    if path.exists():
        try:
            loaded = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                merged = _deep_merge(merged, loaded)
        except Exception:
            pass
    # Always enforce device-invariance core rule
    merged["coach"]["ignoreRecordingQuality"] = True
    return merged


def load_settings_masked(settings_path: Path | None = None) -> dict:
    raw = load_settings_raw(settings_path)
    masked = copy.deepcopy(raw)
    masked["ai"]["apiKey"] = mask_secret(raw["ai"].get("apiKey", ""))
    masked["storage"]["b2ApplicationKey"] = mask_secret(
        raw["storage"].get("b2ApplicationKey", "")
    )
    masked["google"]["clientSecret"] = mask_secret(raw.get("google", {}).get("clientSecret", ""))
    return masked


def save_settings_raw(incoming: dict, settings_path: Path | None = None) -> dict:
    path = settings_path or config.resolved_settings_file
    existing = load_settings_raw(path)
    merged = _deep_merge(existing, incoming if isinstance(incoming, dict) else {})

    # Preserve stored secrets if client sends back masked placeholder
    incoming_ai_key = (incoming.get("ai") or {}).get("apiKey") if isinstance(incoming, dict) else None
    if isinstance(incoming_ai_key, str) and is_masked(incoming_ai_key):
        merged["ai"]["apiKey"] = existing["ai"].get("apiKey", "")

    incoming_b2_key = (
        (incoming.get("storage") or {}).get("b2ApplicationKey") if isinstance(incoming, dict) else None
    )
    if isinstance(incoming_b2_key, str) and is_masked(incoming_b2_key):
        merged["storage"]["b2ApplicationKey"] = existing["storage"].get("b2ApplicationKey", "")

    incoming_google_secret = (
        (incoming.get("google") or {}).get("clientSecret") if isinstance(incoming, dict) else None
    )
    if isinstance(incoming_google_secret, str) and is_masked(incoming_google_secret):
        merged["google"]["clientSecret"] = existing.get("google", {}).get("clientSecret", "")

    merged["coach"]["ignoreRecordingQuality"] = True
    _write_json_atomic(path, merged)
    return merged
