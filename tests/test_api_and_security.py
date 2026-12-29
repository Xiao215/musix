from __future__ import annotations

import os
import stat
from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient

from services.api.app import config as config_mod
from services.api.app import db as db_mod
from services.api.app.ai_proxy import validate_ai_outbound_url
from services.api.app.main import app
from services.api.app.settings_store import (
    load_settings_masked,
    load_settings_raw,
    save_settings_raw,
)
from services.mir_worker.sample_scores import build_lyric_etude_musicxml


@pytest.fixture
async def api_client(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(config_mod.config, "musix_data_dir", str(tmp_path))
    monkeypatch.setattr(config_mod.config, "musix_database_url", f"sqlite+aiosqlite:///{tmp_path}/test.db")
    monkeypatch.setattr(config_mod.config, "musix_settings_file", str(tmp_path / "settings.json"))
    db_mod._engine = None
    db_mod._session_factory = None
    await db_mod.init_db_and_seed()

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as client:
        yield client


def test_settings_store_0600_atomic_and_secret_masking(tmp_path: Path):
    settings_path = tmp_path / "settings.json"
    save_settings_raw(
        {
            "ai": {
                "providerPreset": "anthropic",
                "baseUrl": "https://api.anthropic.com/v1",
                "apiKey": "sk-ant-secret-key-987654321",
                "coachModel": "claude-sonnet-4-5",
            },
            "coach": {"ignoreRecordingQuality": False},
        },
        settings_path=settings_path,
    )
    mode = stat.S_IMODE(os.stat(settings_path).st_mode)
    assert mode == 0o600

    masked = load_settings_masked(settings_path)
    assert "987654321" not in masked["ai"]["apiKey"]
    assert "••••" in masked["ai"]["apiKey"]
    assert masked["coach"]["ignoreRecordingQuality"] is True

    # Saving back masked secret must preserve real key
    save_settings_raw(masked, settings_path=settings_path)
    raw = load_settings_raw(settings_path)
    assert raw["ai"]["apiKey"] == "sk-ant-secret-key-987654321"


def test_ai_proxy_ssrf_guards():
    from fastapi import HTTPException

    # Block cloud metadata IP
    with pytest.raises(HTTPException) as exc1:
        validate_ai_outbound_url("http://169.254.169.254/v1/models", "GET", server_port=8000)
    assert exc1.value.status_code == 403

    # Block RFC1918 private network
    with pytest.raises(HTTPException) as exc2:
        validate_ai_outbound_url("http://10.0.0.5/v1/chat/completions", "POST", server_port=8000)
    assert exc2.value.status_code == 403

    # Block self-port loopback loop
    with pytest.raises(HTTPException) as exc3:
        validate_ai_outbound_url("http://127.0.0.1:8000/v1/models", "GET", server_port=8000)
    assert exc3.value.status_code == 403

    # Block non-AI endpoint paths
    with pytest.raises(HTTPException) as exc4:
        validate_ai_outbound_url("http://127.0.0.1:11434/etc/passwd", "GET", server_port=8000)
    assert exc4.value.status_code == 403

    # Block unauthorized loopback port
    with pytest.raises(HTTPException) as exc5:
        validate_ai_outbound_url("http://127.0.0.1:5432/v1/models", "GET", server_port=8000)
    assert exc5.value.status_code == 403

    # Allow standard Ollama and Local CLI Bridge loopback ports
    ok_ollama = validate_ai_outbound_url("http://127.0.0.1:11434/v1/models", "GET", server_port=8000)
    assert ok_ollama.is_loopback is True
    ok_bridge = validate_ai_outbound_url(
        "http://127.0.0.1:8787/v1/chat/completions", "POST", server_port=8000
    )
    assert ok_bridge.is_loopback is True

    # Block IPv4-mapped IPv6 cloud metadata
    with pytest.raises(HTTPException) as exc6:
        validate_ai_outbound_url("http://[::ffff:169.254.169.254]/v1/models", "GET", server_port=8000)
    assert exc6.value.status_code == 403

    # Block path traversal after /models
    with pytest.raises(HTTPException) as exc7:
        validate_ai_outbound_url("http://127.0.0.1:11434/v1/models/../../admin", "GET", server_port=8000)
    assert exc7.value.status_code == 403

    # Block embedded URL credentials
    with pytest.raises(HTTPException) as exc8:
        validate_ai_outbound_url("https://user:pass@api.openai.com/v1/models", "GET", server_port=8000)
    assert exc8.value.status_code == 403


def test_stored_api_key_never_exfiltrated_to_untrusted_origin(tmp_path: Path, monkeypatch):
    from services.api.app.ai_proxy import resolve_proxy_api_key
    from services.api.app.storage import validate_b2_endpoint_url

    monkeypatch.setattr(config_mod.config, "musix_settings_file", str(tmp_path / "settings.json"))
    save_settings_raw(
        {
            "ai": {
                "baseUrl": "https://api.anthropic.com/v1",
                "apiKey": "sk-ant-top-secret-123456",
            }
        }
    )
    # Matching origin gets stored key
    assert resolve_proxy_api_key("", "https://api.anthropic.com") == "sk-ant-top-secret-123456"
    assert resolve_proxy_api_key("sk-a••••3456", "https://api.anthropic.com") == "sk-ant-top-secret-123456"
    # Untrusted origin NEVER receives stored key
    assert resolve_proxy_api_key("", "https://attacker.example") == ""
    assert resolve_proxy_api_key("sk-a••••3456", "https://attacker.example") == ""

    # B2 endpoint SSRF guard rejects private/http endpoints
    with pytest.raises(ValueError):
        validate_b2_endpoint_url("http://s3.us-west-004.backblazeb2.com")
    with pytest.raises(ValueError):
        validate_b2_endpoint_url("https://169.254.169.254")


@pytest.mark.asyncio
async def test_health_settings_works_upload_and_demo_analysis_flow(api_client: AsyncClient):
    r_health = await api_client.get("/api/health")
    assert r_health.status_code == 200
    assert r_health.json()["ok"] is True

    # Seeded curated repertoire should exist immediately
    r_works = await api_client.get("/api/works")
    assert r_works.status_code == 200
    works = r_works.json()["works"]
    assert len(works) >= 3
    first_edition = works[0]["editions"][0]

    # Fetch canonical MusicXML for OSMD
    r_xml = await api_client.get(f"/api/editions/{first_edition['id']}/musicxml")
    assert r_xml.status_code == 200
    assert b"<score-partwise" in r_xml.content

    # Upload a new edition of the same piece -> auto-grouped under same Work via pitch contour hash
    xml_bytes = build_lyric_etude_musicxml()
    r_up = await api_client.post(
        "/api/sheets/upload",
        files={"file": ("etude_custom.musicxml", xml_bytes, "application/xml")},
        data={"editionLabel": "My Practice Copy", "genreProfile": "classical"},
    )
    assert r_up.status_code == 200
    assert r_up.json()["edition"]["label"] == "My Practice Copy"

    # Run a full unassisted acoustic audio demo take analysis (blurred pedal)
    r_demo = await api_client.post(
        "/api/practice/demo-take",
        json={"editionId": first_edition["id"], "scenario": "blurred_pedal"},
    )
    assert r_demo.status_code == 200
    sess = r_demo.json()["session"]
    assert sess["report"]["dynamicsStats"]["deviceInvariantNormalized"] is True
    assert sess["report"]["pedalStats"]["blurEvents"] >= 1
    assert sess["audioUrl"].endswith("/audio")

    # Fetch stored WAV audio back
    r_aud = await api_client.get(sess["audioUrl"])
    assert r_aud.status_code == 200
    assert r_aud.content[:4] == b"RIFF"

    # Analyze live WebMIDI payload
    r_midi = await api_client.post(
        "/api/practice/analyze-midi",
        json={
            "editionId": first_edition["id"],
            "events": [
                {"type": "note_on", "midi": 76, "velocity": 80, "timeSec": 0.1},
                {"type": "note_off", "midi": 76, "velocity": 0, "timeSec": 0.6},
                {"type": "note_on", "midi": 79, "velocity": 90, "timeSec": 0.7},
                {"type": "note_off", "midi": 79, "velocity": 0, "timeSec": 1.2},
            ],
        },
    )
    assert r_midi.status_code == 200
    assert r_midi.json()["session"]["inputSource"] == "midi_live"

    # Delete session cleanly
    r_del_s = await api_client.delete(f"/api/practice/sessions/{sess['id']}")
    assert r_del_s.status_code == 200

    # List sessions returns persisted history
    r_list = await api_client.get(f"/api/practice/sessions?editionId={first_edition['id']}")
    assert r_list.status_code == 200
    assert all(s["id"] != sess["id"] for s in r_list.json()["sessions"])

    # Presign upload returns local fallback cleanly when B2 is unconfigured
    r_pre = await api_client.post(
        "/api/storage/presign-upload",
        json={"scope": "practice", "filename": "take.wav", "contentType": "audio/wav"},
    )
    assert r_pre.status_code == 200
    assert r_pre.json()["provider"] == "local"
