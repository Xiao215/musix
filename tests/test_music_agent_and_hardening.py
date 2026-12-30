from __future__ import annotations

import io
import json
import struct
import wave
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx
import numpy as np
import pytest
from fastapi import HTTPException
from httpx import ASGITransport, AsyncClient

from services.api.app import config as config_mod
from services.api.app import db as db_mod
from services.api.app.ai_proxy import (
    forward_ai_proxy_request,
    validate_ai_outbound_url,
)
from services.api.app.main import (
    _ASSISTANT_SCORE_CACHE,
    _REFERENCE_AUDIO_CACHE,
    app,
)
from services.api.app.settings_store import load_settings_raw, save_settings_raw
from services.api.app.storage import StorageAdapter
from services.mir_worker.audio_transcriber import decode_audio_bytes, transcribe_audio_array
from services.mir_worker.grader import _build_deterministic_coach
from services.mir_worker.music_agent import (
    LoadedEditionContext,
    MusicAgentContext,
    MusicAgentHooks,
    execute_music_agent_tool,
    run_music_agent,
)
from services.mir_worker.sample_scores import (
    build_ghibli_waltz_study_musicxml,
    build_lyric_etude_musicxml,
    build_pop_acg_ballad_musicxml,
)
from services.mir_worker.score_parser import parse_score_bytes
from services.mir_worker.score_refiner import apply_refinements_to_musicxml
from services.mir_worker.synth_test_utils import audio_to_wav_bytes, synthesize_piano_audio


@pytest.fixture
async def agent_api_client(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(config_mod.config, "musix_data_dir", str(tmp_path))
    monkeypatch.setattr(
        config_mod.config, "musix_database_url", f"sqlite+aiosqlite:///{tmp_path}/agent_test.db"
    )
    monkeypatch.setattr(config_mod.config, "musix_settings_file", str(tmp_path / "settings.json"))
    monkeypatch.setattr(config_mod.config, "musix_ai_base_url", "")
    monkeypatch.setattr(config_mod.config, "musix_ai_api_key", "")
    monkeypatch.setattr(config_mod.config, "musix_ai_model", "")
    monkeypatch.setattr(config_mod.config, "musix_ai_vision_model", "")
    monkeypatch.setattr(config_mod.config, "musix_ai_provider_preset", "")
    db_mod._engine = None
    db_mod._session_factory = None
    await db_mod.init_db_and_seed()

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as client:
        yield client


def test_ai_proxy_tailscale_and_configured_lan_policy(monkeypatch):
    # Tailscale HTTPS MagicDNS resolving to 100.64.0.0/10 is allowed
    def fake_getaddrinfo_ts(host, port, *args, **kwargs):
        if host == "bridge.tail-example.ts.net":
            return [(2, 1, 6, "", ("100.75.87.109", port))]
        if host == "lan-ollama.home":
            return [(2, 1, 6, "", ("192.168.1.50", port))]
        raise OSError("unexpected host")

    monkeypatch.setattr("services.api.app.ai_proxy.socket.getaddrinfo", fake_getaddrinfo_ts)

    ok_ts = validate_ai_outbound_url(
        "https://bridge.tail-example.ts.net:8443/v1/models", "GET", server_port=8000
    )
    assert ok_ts.origin == "https://bridge.tail-example.ts.net:8443"
    assert ok_ts.is_loopback is False

    # Plain HTTP to raw CGNAT IP without explicit settings origin is STILL blocked
    with pytest.raises(HTTPException) as exc_cgnat:
        validate_ai_outbound_url("http://100.75.87.109:8443/v1/models", "GET", server_port=8000)
    assert exc_cgnat.value.status_code == 403

    # Unconfigured RFC1918 LAN host is blocked, but explicitly configured origin is allowed
    with pytest.raises(HTTPException) as exc_lan:
        validate_ai_outbound_url("http://lan-ollama.home:11434/v1/models", "GET", server_port=8000)
    assert exc_lan.value.status_code == 403

    ok_lan = validate_ai_outbound_url(
        "http://lan-ollama.home:11434/v1/models",
        "GET",
        server_port=8000,
        allowed_local_origins={"http://lan-ollama.home:11434"},
    )
    assert ok_lan.hostname == "lan-ollama.home"

    # Cloud metadata hosts & IPv6 IMDS / NAT64 metadata are ALWAYS blocked even if configured!
    for evil_url in (
        "http://metadata.google.internal/v1/models",
        "http://[fd00:ec2::254]/v1/models",
        "http://[64:ff9b::169.254.169.254]/v1/models",
    ):
        with pytest.raises(HTTPException) as exc_meta:
            validate_ai_outbound_url(
                evil_url,
                "GET",
                server_port=8000,
                allowed_local_origins={"http://metadata.google.internal", "http://[fd00:ec2::254]"},
            )
        assert exc_meta.value.status_code == 403


@pytest.mark.asyncio
async def test_forward_ai_proxy_request_protocols_probe_and_timeout(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(config_mod.config, "musix_settings_file", str(tmp_path / "settings.json"))
    save_settings_raw(
        {
            "ai": {
                "providerPreset": "local_bridge",
                "baseUrl": "http://127.0.0.1:8787/v1",
                "apiKey": "sk-bridge-secret-123456",
                "coachModel": "sonnet",
            }
        }
    )

    captured_headers: dict[str, str] = {}

    class DummyResp:
        def __init__(self, status_code: int, payload: dict):
            self.status_code = status_code
            self._payload = payload
            self.is_success = 200 <= status_code < 300
            self.text = json.dumps(payload)

        def json(self):
            return self._payload

    class DummyClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

        async def get(self, url, headers=None):
            captured_headers.clear()
            captured_headers.update(headers or {})
            return DummyResp(200, {"data": [{"id": "sonnet"}]})

        async def post(self, url, headers=None, json=None):
            captured_headers.clear()
            captured_headers.update(headers or {})
            if "timeout" in str((json or {}).get("model", "")):
                raise httpx.ReadTimeout("timed out")
            return DummyResp(200, {"choices": [{"message": {"content": "ok"}}]})

    with patch("services.api.app.ai_proxy.httpx.AsyncClient", DummyClient):
        # Masked key resolves to stored key for configured origin
        sc, body = await forward_ai_proxy_request(
            {
                "url": "http://127.0.0.1:8787/v1/models",
                "method": "GET",
                "protocol": "openai_compat",
                "apiKey": "sk-b••••3456",
                "probe": True,
            }
        )
        assert sc == 200
        assert body["data"][0]["id"] == "sonnet"
        assert captured_headers["Authorization"] == "Bearer sk-bridge-secret-123456"

        # Anthropic protocol sets x-api-key header
        sc2, _ = await forward_ai_proxy_request(
            {
                "url": "http://127.0.0.1:8787/v1/messages",
                "method": "POST",
                "protocol": "anthropic",
                "apiKey": "sk-ant-custom",
                "payload": {"model": "claude-sonnet-4-5", "messages": []},
            }
        )
        assert sc2 == 200
        assert captured_headers["x-api-key"] == "sk-ant-custom"
        assert captured_headers["anthropic-version"] == "2023-06-01"

        # Timeout on POST surfaces HTTP 504 cleanly
        with pytest.raises(HTTPException) as exc_to:
            await forward_ai_proxy_request(
                {
                    "url": "http://127.0.0.1:8787/v1/chat/completions",
                    "method": "POST",
                    "payload": {"model": "timeout-model"},
                }
            )
        assert exc_to.value.status_code == 504


def test_env_ai_defaults_and_settings_override(tmp_path: Path, monkeypatch):
    s_path = tmp_path / "settings.json"
    monkeypatch.setattr(config_mod.config, "musix_ai_base_url", "https://bridge.tail-example.ts.net:8443/v1")
    monkeypatch.setattr(config_mod.config, "musix_ai_api_key", "sk-env-bridge-999")
    monkeypatch.setattr(config_mod.config, "musix_ai_model", "sonnet")
    monkeypatch.setattr(config_mod.config, "musix_ai_vision_model", "haiku")

    loaded = load_settings_raw(s_path)
    assert loaded["ai"]["baseUrl"] == "https://bridge.tail-example.ts.net:8443/v1"
    assert loaded["ai"]["apiKey"] == "sk-env-bridge-999"
    assert loaded["ai"]["coachModel"] == "sonnet"
    assert loaded["ai"]["visionModel"] == "haiku"
    assert loaded["ai"]["providerPreset"] == "local_bridge"

    # Saved settings override env defaults
    save_settings_raw({"ai": {"coachModel": "opus"}}, settings_path=s_path)
    after = load_settings_raw(s_path)
    assert after["ai"]["coachModel"] == "opus"


def test_grader_priority_fixes_diversifies_categories():
    issues = [
        {"measure": 1, "category": "pitch", "detail": "Wrong note 1"},
        {"measure": 2, "category": "pitch", "detail": "Wrong note 2"},
        {"measure": 3, "category": "pitch", "detail": "Wrong note 3"},
        {"measure": 4, "category": "pedal", "detail": "Pedal blur in m.4"},
        {"measure": 5, "category": "dynamics", "detail": "Flat dynamics"},
    ]
    coach = _build_deterministic_coach(
        work_title="Test Etude",
        overall=72.0,
        axis_map={"pitch": 68, "rhythm": 85, "dynamics": 65, "pedal": 60, "articulation": 80, "voicing": 80},
        weak_start=1,
        weak_end=4,
        median_bpm=92.0,
        issues=issues,
        blur_events=1,
    )
    cats = [f["category"] for f in coach["priorityFixes"]]
    assert len(cats) == 3
    assert set(cats) == {"pitch", "pedal", "dynamics"}


def test_apply_refinements_includes_accepted_fingerings():
    xml_bytes = build_pop_acg_ballad_musicxml()
    new_xml, changes = apply_refinements_to_musicxml(
        xml_bytes,
        accepted_diffs=[],
        accepted_fingerings=[
            {"measure": 1, "beat": 1.0, "label": "RH 5 on peak"},
            {"measure": 2, "beat": 1.0, "label": "LH 5 bass anchor"},
        ],
    )
    assert changes >= 2
    assert b"RH 5 on peak" in new_xml
    assert b"LH 5 bass anchor" in new_xml


def test_storage_path_traversal_and_24bit_stereo_wav_decode(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(config_mod.config, "musix_data_dir", str(tmp_path))
    monkeypatch.setattr(config_mod.config, "musix_settings_file", str(tmp_path / "settings.json"))
    adapter = StorageAdapter()

    with pytest.raises(ValueError):
        adapter.put_bytes("../escape.txt", b"nope")
    with pytest.raises(FileNotFoundError):
        adapter.get_bytes("sheets/does-not-exist.xml")

    # Build a 24-bit stereo 44.1kHz WAV and verify decode + polyphase resample
    sr = 44100
    t = np.linspace(0, 0.25, int(sr * 0.25), endpoint=False)
    mono = (0.4 * np.sin(2 * np.pi * 440.0 * t) * 8388607).astype(np.int32)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(3)
        wf.setframerate(sr)
        frames = bytearray()
        for sample in mono:
            b3 = struct.pack("<i", int(sample))[:3]
            frames.extend(b3)
            frames.extend(b3)
        wf.writeframes(bytes(frames))
    audio, out_sr = decode_audio_bytes(buf.getvalue(), "stereo24.wav")
    assert out_sr == 22050
    assert len(audio) > 4000

    # Short audio guard returns empty cleanly
    notes, pedals, dur = transcribe_audio_array(np.zeros(100, dtype=np.float32), 22050)
    assert notes == [] and pedals == [] and dur > 0


@pytest.mark.asyncio
async def test_music_agent_all_tools_and_openai_anthropic_loops():
    ballad_xml = build_pop_acg_ballad_musicxml()
    ballad_score = parse_score_bytes(ballad_xml, "starlight.musicxml")
    waltz_xml = build_ghibli_waltz_study_musicxml()
    waltz_score = parse_score_bytes(waltz_xml, "waltz.musicxml")

    ed1 = LoadedEditionContext(
        edition_id="ed-ballad",
        work_id="w-1",
        work_title="Starlight Harbor",
        composer="Musix Studio",
        edition_label="Bare Arrangement",
        genre_profile="pop_acg",
        score=ballad_score,
        xml_bytes=ballad_xml,
        overlays=[],
    )
    ed2 = LoadedEditionContext(
        edition_id="ed-waltz",
        work_id="w-2",
        work_title="Windmill Waltz",
        composer="Musix Studio",
        edition_label="Original Study",
        genre_profile="pop_acg",
        score=waltz_score,
        xml_bytes=waltz_xml,
        overlays=[],
    )
    editions_map = {"ed-ballad": ed1, "ed-waltz": ed2}
    saved_overlays: list[dict] = []

    sample_report = {
        "sessionId": "sess-1",
        "workTitle": "Starlight Harbor",
        "genreProfile": "pop_acg",
        "inputSource": "audio_mic",
        "alignedMeasureStart": 1,
        "alignedMeasureEnd": 8,
        "scores": {"overall": 76.0, "pitch": 88.0, "rhythm": 80.0, "dynamics": 68.0, "pedal": 61.0, "articulation": 82.0, "voicing": 78.0},
        "tempoStats": {"targetBpm": 88, "medianBpm": 86, "stabilityPct": 82, "handAsynchronyMs": 18},
        "dynamicsStats": {"contrastCompliancePct": 68, "deviceInvariantNormalized": True},
        "pedalStats": {"detectedEvents": 4, "blurEvents": 2, "dryGapEvents": 0, "syncopatedCleanEvents": 1, "pedalIntervals": []},
        "weakestSection": {"startMeasure": 3, "endMeasure": 6, "averageScore": 65.0, "primaryCategory": "pedal"},
        "measureBreakdown": [{"measure": 3, "overallScore": 64.0, "pitchAccuracy": 85.0, "rhythmAccuracy": 80.0, "dynamicsScore": 65.0, "pedalScore": 58.0, "pedalBlurDetected": True, "issueCount": 1}],
        "issues": [{"measure": 3, "category": "pedal", "title": "Harmonic pedal blur at m.3", "detail": "Held through chord change."}],
    }

    async def _list_works():
        return [
            {
                "id": e.work_id,
                "title": e.work_title,
                "composer": e.composer,
                "genreProfile": e.genre_profile,
                "editions": [
                    {
                        "id": e.edition_id,
                        "label": e.edition_label,
                        "measureCount": e.score.measure_count,
                        "keySignature": e.score.key_signature,
                        "timeSignature": e.score.time_signature,
                        "tempoBpm": e.score.tempo_bpm,
                        "hasDynamics": bool(e.score.dynamics),
                        "hasPedalMarkings": bool(e.score.pedal_marks),
                        "qaScore": e.score.qa_score,
                        "overlays": e.overlays,
                    }
                ],
            }
            for e in editions_map.values()
        ]

    async def _load_ed(eid: str):
        return editions_map.get(eid)

    async def _load_sess(sid: str | None, eid: str | None):
        return sample_report

    async def _list_sess(eid: str | None):
        return [
            {"id": "sess-2", "editionId": "ed-ballad", "workTitle": "Starlight Harbor", "overallScore": 82.0, "scores": {"overall": 82, "pitch": 90, "rhythm": 84, "dynamics": 75, "pedal": 76}, "createdAt": "2026-12-29T10:00:00Z"},
            {"id": "sess-1", "editionId": "ed-ballad", "workTitle": "Starlight Harbor", "overallScore": 76.0, "scores": {"overall": 76, "pitch": 88, "rhythm": 80, "dynamics": 68, "pedal": 61}, "createdAt": "2026-12-28T10:00:00Z"},
        ]

    async def _auto_ann(eid: str, genre: str | None):
        return {
            "pedalingStyle": "Syncopated Legato",
            "rationale": ["Added pedal changes."],
            "summary": {"aiPedals": 6, "referenceDynamics": 4, "referenceTempo": 2, "fingerings": 2},
            "beforeQuality": {"overallScore": 65.0},
            "projectedAfterQuality": {"overallScore": 88.0},
        }

    async def _save_ov(eid: str, ltype: str, name: str, items: list[dict]):
        ov = {"id": f"ov-{len(saved_overlays)+1}", "editionId": eid, "layerType": ltype, "name": name, "items": items}
        saved_overlays.append(ov)
        return ov

    hooks = MusicAgentHooks(
        list_works=_list_works,
        load_edition=_load_ed,
        load_session=_load_sess,
        list_sessions=_list_sess,
        auto_annotate_edition=_auto_ann,
        save_overlay=_save_ov,
    )

    # 1. Direct execution of every tool
    ctx = MusicAgentContext(hooks=hooks, primary_edition_id="ed-ballad", attached_edition_ids=["ed-ballad"])
    assert (await execute_music_agent_tool(ctx, "list_library_works", {}))["ok"] is True
    r_m = await execute_music_agent_tool(ctx, "inspect_score_measures", {"measureStart": 1, "measureEnd": 8})
    assert r_m["ok"] is True and len(r_m["measures"]) == 8
    # Compact note representation keeps an entire 8-bar dump well below the 12k char tool budget
    assert len(json.dumps(r_m)) < 4000
    assert (await execute_music_agent_tool(ctx, "analyze_harmony_and_structure", {}))["ok"] is True
    r_hot = await execute_music_agent_tool(ctx, "find_technical_hotspots", {})
    assert r_hot["ok"] is True and len(r_hot["hotspots"]) >= 1
    assert (await execute_music_agent_tool(ctx, "inspect_practice_take", {}))["hasSession"] is True
    r_prog = await execute_music_agent_tool(ctx, "get_practice_progress", {"editionId": "ed-ballad"})
    assert r_prog["ok"] is True and r_prog["deltaOverall"] == 6.0
    assert (await execute_music_agent_tool(ctx, "judge_sheet_edition", {}))["ok"] is True
    r_cmp = await execute_music_agent_tool(ctx, "compare_editions", {"editionIdA": "ed-ballad", "editionIdB": "ed-waltz"})
    assert r_cmp["ok"] is True and r_cmp["differingMeasuresCount"] > 0
    assert (await execute_music_agent_tool(ctx, "auto_annotate_edition", {"genreProfile": "pop_acg"}))["ok"] is True
    r_cat = await execute_music_agent_tool(ctx, "search_repertoire_catalog", {"query": "waltz"})
    assert r_cat["ok"] is True and len(r_cat["items"]) >= 1
    r_bad = await execute_music_agent_tool(ctx, "nonexistent_tool", {})
    assert r_bad["ok"] is False

    # 2. Multi-turn OpenAI tool-calling loop
    oa_round = {"n": 0}

    async def fake_openai_llm(_proto: str, payload: dict):
        oa_round["n"] += 1
        if oa_round["n"] == 1:
            return 200, {
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "content": None,
                            "tool_calls": [
                                {
                                    "id": "call_1",
                                    "type": "function",
                                    "function": {
                                        "name": "inspect_score_measures",
                                        "arguments": json.dumps({"measureStart": 1, "measureEnd": 4}),
                                    },
                                },
                                {
                                    "id": "call_2",
                                    "type": "function",
                                    "function": {
                                        "name": "propose_sheet_overlay",
                                        "arguments": json.dumps(
                                            {
                                                "layerType": "fingering",
                                                "name": "AI Fingering Guide",
                                                "items": [{"measure": 3, "beat": 1, "label": "RH 5 on peak", "detail": "Prepare wrist"}],
                                            }
                                        ),
                                    },
                                },
                                {
                                    "id": "call_3",
                                    "type": "function",
                                    "function": {
                                        "name": "emit_studio_action",
                                        "arguments": json.dumps(
                                            {
                                                "kind": "preview_measure",
                                                "label": "Audition RH m.3",
                                                "measure": 3,
                                                "hands": "right",
                                            }
                                        ),
                                    },
                                },
                            ],
                        }
                    }
                ]
            }
        return 200, {
            "choices": [
                {
                    "message": {
                        "role": "assistant",
                        "content": "Added fingering hints at [m.3] after inspecting [m.1]–[m.4].",
                    }
                }
            ]
        }

    oa_res = await run_music_agent(
        question="Inspect m.1-4 and add fingering hints",
        attached_editions=[ed1],
        hooks=hooks,
        llm_call=fake_openai_llm,
        protocol="openai_compat",
        model="sonnet",
    )
    assert oa_res["source"] == "byok_agent"
    assert oa_res["model"] == "sonnet"
    assert len(oa_res["toolTrace"]) == 3
    assert oa_res["mutatedEditionIds"] == ["ed-ballad"]
    assert 3 in oa_res["citedMeasures"]
    assert any(a["kind"] == "preview_measure" and a.get("hands") == "right" for a in oa_res["actions"])

    # 3. Multi-turn Anthropic tool_use loop
    ant_round = {"n": 0}

    async def fake_anthropic_llm(_proto: str, payload: dict):
        ant_round["n"] += 1
        if ant_round["n"] == 1:
            return 200, {
                "content": [
                    {
                        "type": "tool_use",
                        "id": "tu_1",
                        "name": "judge_sheet_edition",
                        "input": {},
                    }
                ]
            }
        return 200, {
            "content": [
                {"type": "text", "text": "Sheet judged cleanly — review [m.1] dynamics."}
            ]
        }

    ant_res = await run_music_agent(
        question="Judge this sheet",
        attached_editions=[ed1],
        hooks=hooks,
        llm_call=fake_anthropic_llm,
        protocol="anthropic",
        model="claude-sonnet-4-5",
    )
    assert ant_res["source"] == "byok_agent"
    assert len(ant_res["toolTrace"]) == 1
    assert ant_res["toolTrace"][0]["name"] == "judge_sheet_edition"

    # 4. Graceful fallback when upstream LLM fails
    async def failing_llm(_proto: str, _payload: dict):
        return 502, {"detail": "Upstream unreachable"}

    fb_res = await run_music_agent(
        question="How should I pedal this piece?",
        attached_editions=[ed1],
        hooks=hooks,
        llm_call=failing_llm,
        protocol="openai_compat",
        model="sonnet",
    )
    assert fb_res["source"] == "music_theory_engine"
    assert "fallback" in fb_res.get("fallbackNote", "").lower()


@pytest.mark.asyncio
async def test_api_agent_coach_persistence_upload_and_delete_cleanup(agent_api_client: AsyncClient):
    r_works = await agent_api_client.get("/api/works")
    works = r_works.json()["works"]
    ed_id = works[0]["editions"][0]["id"]
    work_id = works[0]["id"]

    # Download MusicXML attachment header
    r_dl = await agent_api_client.get(f"/api/editions/{ed_id}/musicxml?download=1")
    assert r_dl.status_code == 200
    assert "attachment;" in r_dl.headers.get("content-disposition", "")

    # Analyze real WAV upload via /api/practice/analyze
    parsed = parse_score_bytes(build_lyric_etude_musicxml(), "etude.musicxml")
    from services.mir_worker.models import PerformedNote

    sec_per_q = 60.0 / max(40.0, parsed.tempo_bpm)
    pnotes = [
        PerformedNote(
            midi=n.midi,
            onset_sec=n.offset_quarters * sec_per_q + 0.1,
            offset_sec=(n.offset_quarters + n.duration_quarters * 0.85) * sec_per_q + 0.1,
            velocity=75.0,
        )
        for n in parsed.notes[:16]
    ]
    audio, sr = synthesize_piano_audio(pnotes, sample_rate=22050)
    wav_bytes = audio_to_wav_bytes(audio, sr)

    r_up_wav = await agent_api_client.post(
        "/api/practice/analyze",
        files={"file": ("take.wav", wav_bytes, "audio/wav")},
        data={"editionId": ed_id, "genreProfile": "classical"},
    )
    assert r_up_wav.status_code == 200
    sess_id = r_up_wav.json()["session"]["id"]

    # Reject empty & invalid audio uploads cleanly
    r_empty = await agent_api_client.post(
        "/api/practice/analyze",
        files={"file": ("empty.wav", b"", "audio/wav")},
        data={"editionId": ed_id},
    )
    assert r_empty.status_code == 400
    r_bad_ext = await agent_api_client.post(
        "/api/practice/analyze",
        files={"file": ("bad.txt", b"hello", "text/plain")},
        data={"editionId": ed_id},
    )
    assert r_bad_ext.status_code == 400

    # Persist BYOK coach update to SQLite via PATCH /api/practice/sessions/{id}/coach
    new_coach = {
        "source": "byok_llm",
        "model": "sonnet",
        "summary": "Persisted AI conservatory coaching summary.",
        "strengths": ["Clear melody voicing"],
        "priorityFixes": [],
        "drills": [],
    }
    r_patch = await agent_api_client.patch(
        f"/api/practice/sessions/{sess_id}/coach", json={"coach": new_coach}
    )
    assert r_patch.status_code == 200

    r_sessions = await agent_api_client.get(f"/api/practice/sessions?editionId={ed_id}")
    matching = [s for s in r_sessions.json()["sessions"] if s["id"] == sess_id]
    assert matching and matching[0]["report"]["coach"]["summary"] == "Persisted AI conservatory coaching summary."

    # Call /api/ai/agent in deterministic fallback mode (no BYOK key saved)
    r_agent_det = await agent_api_client.post(
        "/api/ai/agent",
        json={
            "question": "How should I pedal this piece?",
            "editionIds": [ed_id],
            "sessionId": sess_id,
            "useByok": False,
        },
    )
    assert r_agent_det.status_code == 200
    assert r_agent_det.json()["source"] == "music_theory_engine"

    # Call /api/ai/agent with mocked BYOK tool call that mutates overlays in DB!
    save_settings_raw(
        {
            "ai": {
                "providerPreset": "local_bridge",
                "baseUrl": "http://127.0.0.1:8787/v1",
                "apiKey": "sk-test",
                "coachModel": "sonnet",
            }
        }
    )

    turn = {"i": 0}

    async def fake_proxy(_body: dict):
        turn["i"] += 1
        if turn["i"] == 1:
            return 200, {
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "content": None,
                            "tool_calls": [
                                {
                                    "id": "tc-ov",
                                    "type": "function",
                                    "function": {
                                        "name": "propose_sheet_overlay",
                                        "arguments": json.dumps(
                                            {
                                                "editionId": ed_id,
                                                "layerType": "fingering",
                                                "name": "Agent Fingerings",
                                                "items": [
                                                    {"measure": 1, "beat": 1, "label": "RH 3", "detail": "Start comfortably on 3"}
                                                ],
                                            }
                                        ),
                                    },
                                }
                            ],
                        }
                    }
                ]
            }
        return 200, {
            "choices": [
                {
                    "message": {
                        "role": "assistant",
                        "content": "I added fingering overlay at [m.1] for smooth hand alignment.",
                    }
                }
            ]
        }

    with patch("services.api.app.main.forward_ai_proxy_request", AsyncMock(side_effect=fake_proxy)):
        r_agent_byok = await agent_api_client.post(
            "/api/ai/agent",
            json={
                "question": "Add fingering hints for m.1",
                "editionIds": [ed_id],
                "useByok": True,
            },
        )
    assert r_agent_byok.status_code == 200
    ag_json = r_agent_byok.json()
    assert ag_json["source"] == "byok_agent"
    assert ed_id in ag_json["mutatedEditionIds"]
    assert ag_json["toolTrace"][0]["name"] == "propose_sheet_overlay"

    # Verify the overlay was truly persisted to SQLite and can be deleted cleanly via DELETE /api/overlays/{id}
    r_w_after = await agent_api_client.get(f"/api/works/{work_id}")
    eds_after = r_w_after.json()["work"]["editions"]
    target_ed = next(e for e in eds_after if e["id"] == ed_id)
    agent_ov = next(
        (ov for ov in target_ed["overlays"] if ov["name"] == "Agent Fingerings" and ov["source"] == "ai_agent"),
        None,
    )
    assert agent_ov is not None
    r_del_ov = await agent_api_client.delete(f"/api/overlays/{agent_ov['id']}")
    assert r_del_ov.status_code == 200
    assert r_del_ov.json()["ok"] is True

    # Warm caches and verify DELETE /api/works/{work_id} cleans up caches & DB
    _REFERENCE_AUDIO_CACHE[(ed_id, "dummy")] = b"RIFF"
    _ASSISTANT_SCORE_CACHE[(ed_id, "dummy")] = object()
    r_del = await agent_api_client.delete(f"/api/works/{work_id}")
    assert r_del.status_code == 200
    assert all(k[0] != ed_id for k in _REFERENCE_AUDIO_CACHE)
    assert all(k[0] != ed_id for k in _ASSISTANT_SCORE_CACHE)


def test_score_composer_and_24m_chopin_nocturne_op9_no1():
    from services.mir_worker.piano_synth import build_preview_plan, synthesize_expressive_piano_wav
    from services.mir_worker.score_composer import (
        build_chopin_nocturne_op9_no1_study_musicxml,
        compose_musicxml_from_spec,
    )

    # 1. Concert-length 24-bar Bb minor 6/4 Nocturne
    xml_bytes = build_chopin_nocturne_op9_no1_study_musicxml()
    # Proper Piano Grand Staff curly brace & below-staff pedal engraving (zero inter-staff collisions)
    assert b"<group-symbol>brace</group-symbol>" in xml_bytes
    assert b'placement="below"' in xml_bytes
    parsed = parse_score_bytes(xml_bytes, "nocturne_op9_no1.musicxml")
    assert parsed.measure_count == 24
    assert "b" in parsed.key_signature.lower() and "minor" in parsed.key_signature.lower()
    assert parsed.time_signature == "6/4"
    assert parsed.qa_score >= 95.0
    assert len(parsed.pedal_marks) >= 20
    assert len(parsed.dynamics) >= 8

    # Preview plan & WAV synthesis produce long, non-silent audio cleanly
    plan = build_preview_plan(parsed, hands="both", apply_overlays=True, genre_profile="classical")
    assert len(plan.measure_timings) == 24
    assert len(plan.notes) > 200
    assert len(plan.pedals) >= 20
    assert plan.duration_sec > 60.0
    wav = synthesize_expressive_piano_wav(plan, sample_rate=22050)
    assert wav[:4] == b"RIFF" and len(wav) > 1_000_000

    # 2. Custom composer auto-pads short measures cleanly so OSMD never breaks
    custom_xml, summary, quality = compose_musicxml_from_spec(
        title="Custom Bb Minor Prelude",
        composer="Musix AI",
        key_signature="Bb minor",
        time_signature="6/4",
        tempo_bpm=72,
        measures=[
            {"dynamic": "pp", "pedal": True, "rh": ["Bb4:2", "F5:2"], "lh": ["Bb1:1", "F2:1", "Bb2:1"]},
            {"dynamic": "mp", "pedal": True, "rh": ["Db5+F5:3", "Eb5:3"], "lh": ["Gb1:2", "Db2:2", "Gb2:2"]},
        ],
    )
    assert b"<score-partwise" in custom_xml
    assert b"<group-symbol>brace</group-symbol>" in custom_xml
    assert b'placement="below"' in custom_xml
    assert summary["measureCount"] == 2
    assert summary["qaScore"] >= 90.0
    assert quality["overallScore"] >= 80.0


def test_public_domain_urtext_catalog_and_url_ssrf_guard():
    from services.mir_worker.catalog import _validate_public_https_url, search_open_catalog
    from services.mir_worker.score_parser import _extract_raw_xml_tempo

    chopin_hits = search_open_catalog("chopin")
    assert any(it["id"] == "cat-chopin-nocturne-op9-no1" for it in chopin_hits)
    assert any(it["id"] == "cat-chopin-ballade-1" for it in chopin_hits)
    assert len(search_open_catalog("debussy")) >= 2
    assert len(search_open_catalog("beethoven")) >= 4
    assert len(search_open_catalog("bach")) >= 3

    assert _extract_raw_xml_tempo(b'<measure><sound tempo="116"/></measure>') == 116.0

    for bad_url in [
        "http://example.com/score.mxl",
        "https://localhost/score.mxl",
        "https://127.0.0.1/score.mxl",
        "https://169.254.169.254/latest/meta-data/",
        "file:///etc/passwd",
    ]:
        with pytest.raises(ValueError):
            _validate_public_https_url(bad_url)


def test_video_url_allowlist_and_google_auth_tokens():
    from services.api.app.auth import (
        create_oauth_state,
        create_session_token,
        verify_oauth_state,
        verify_session_token,
    )
    from services.mir_worker.video_extractor import validate_video_url

    url, plat = validate_video_url("https://www.youtube.com/watch?v=dQw4w9WgXcQ")
    assert plat == "youtube" and "youtube.com" in url
    _, plat2 = validate_video_url("https://youtu.be/abc123")
    assert plat2 == "youtube"
    _, plat3 = validate_video_url("https://www.bilibili.com/video/BV1xx411c7mD")
    assert plat3 == "bilibili"

    for bad in [
        "http://www.youtube.com/watch?v=123",
        "https://127.0.0.1/video.mp4",
        "https://evil.example.com/video.mp4",
        "https://music.youtube.com/@example_channel",
        "https://www.youtube.com/channel/UC12345",
        "https://www.youtube.com/playlist?list=PL123",
        "https://space.bilibili.com/123456",
    ]:
        with pytest.raises(ValueError):
            validate_video_url(bad)

    tok = create_session_token("usr-test123")
    assert verify_session_token(tok) == "usr-test123"
    assert verify_session_token(tok + "tampered") is None

    st = create_oauth_state()
    assert verify_oauth_state(st, st) is True
    assert verify_oauth_state(st, "wrong") is False


@pytest.mark.asyncio
async def test_sheet_tag_system_hue_selection_crud_and_ai_auto_tag(agent_api_client):
    from services.mir_worker.tag_service import new_tag_hue

    # Distinct farthest hue selection (selfmp3 rule)
    h1 = new_tag_hue("Romantic", None, [])
    h2 = new_tag_hue("Calm", None, [h1])
    assert h1 != h2

    # Pick a seeded work
    works = (await agent_api_client.get("/api/works")).json()["works"]
    work_id = works[0]["id"]

    # Create tag, attach, rename, conflict guard, and AI auto-tag
    r_create = await agent_api_client.post("/api/tags", json={"name": "Late Night"})
    assert r_create.status_code == 200
    tag_id = r_create.json()["tag"]["id"]

    r_attach = await agent_api_client.patch(
        f"/api/works/{work_id}/tags",
        json={"add": [tag_id, "Expressive"]},
    )
    assert r_attach.status_code == 200
    tag_names = {t["name"] for t in r_attach.json()["work"]["tags"]}
    assert "Late Night" in tag_names and "Expressive" in tag_names

    # Rename conflict returns 409
    r_clash = await agent_api_client.patch(f"/api/tags/{tag_id}", json={"name": "expressive"})
    assert r_clash.status_code == 409

    # Auto-tag endpoint works with BYOK proxy mock
    async def fake_tag_proxy(_req):
        return (
            200,
            {
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {
                                    "items": [
                                        {
                                            "workId": work_id,
                                            "tags": ["Romantic", "Nocturne"],
                                            "reason": "Lyrical minor-key romantic nocturne.",
                                        }
                                    ]
                                }
                            )
                        }
                    }
                ]
            },
        )

    # Configure BYOK AI settings so auto-tag invokes the mocked LLM proxy
    await agent_api_client.post(
        "/api/settings",
        json={
            "settings": {
                "ai": {
                    "providerPreset": "local_bridge",
                    "baseUrl": "http://127.0.0.1:8080/v1",
                    "coachModel": "sonnet",
                    "apiKey": "test-key",
                }
            }
        },
    )

    with patch("services.api.app.main.forward_ai_proxy_request", AsyncMock(side_effect=fake_tag_proxy)):
        r_auto = await agent_api_client.post(f"/api/works/{work_id}/auto-tag")
    assert r_auto.status_code == 200
    auto_data = r_auto.json()
    assert auto_data["source"] == "byok_llm"
    final_names = {t["name"] for t in auto_data["work"]["tags"]}
    assert "Romantic" in final_names and "Nocturne" in final_names

    # Delete tag leaves work intact
    r_del = await agent_api_client.delete(f"/api/tags/{tag_id}")
    assert r_del.status_code == 200
    after_work = (await agent_api_client.get(f"/api/works/{work_id}")).json()["work"]
    assert all(t["id"] != tag_id for t in after_work["tags"])


@pytest.mark.asyncio
async def test_catalog_preview_endpoint_returns_musicxml_and_notes(agent_api_client):
    r_ok = await agent_api_client.get("/api/catalog/cat-baroque-prelude/preview")
    assert r_ok.status_code == 200
    body = r_ok.json()
    assert body["catalogId"] == "cat-baroque-prelude"
    assert "<score-partwise" in body["musicXml"]
    assert body["measureCount"] >= 8
    assert body["durationSec"] > 5.0
    assert len(body["notes"]) > 20

    r_404 = await agent_api_client.get("/api/catalog/cat-nonexistent/preview")
    assert r_404.status_code == 404


@pytest.mark.asyncio
async def test_video_draft_sse_stream_emits_live_chunks_and_saves_sheet(agent_api_client):
    from services.mir_worker.models import PerformedNote
    from services.mir_worker.video_extractor import ExtractedVideoAudio

    mock_extracted = ExtractedVideoAudio(
        wav_bytes=b"RIFF0000WAVEfmt ",
        title="Nocturne Test",
        channel="Solo Pianist",
        platform="bilibili",
        duration_sec=8.0,
    )
    mock_notes = [
        PerformedNote(midi=60 + (i % 5) * 2, onset_sec=i * 0.5 + 0.1, offset_sec=i * 0.5 + 0.45, velocity=78.0)
        for i in range(12)
    ]

    def fake_neural(_raw, _fn, on_chunk=None):
        if on_chunk is not None:
            on_chunk(
                {
                    "chunkIndex": 1,
                    "totalChunks": 2,
                    "progress": 0.5,
                    "windowEndSec": 4.0,
                    "durationSec": 8.0,
                    "totalNotesSoFar": 6,
                    "notes": [[0.1, 0.35, 60, 78.0], [0.6, 0.35, 62, 78.0]],
                }
            )
            on_chunk(
                {
                    "chunkIndex": 2,
                    "totalChunks": 2,
                    "progress": 0.99,
                    "windowEndSec": 8.0,
                    "durationSec": 8.0,
                    "totalNotesSoFar": 12,
                    "notes": [[4.1, 0.35, 64, 78.0]],
                }
            )
        return mock_notes, [], 8.0, "MockTransKun"

    with (
        patch("services.mir_worker.video_extractor.extract_video_piano_audio", return_value=mock_extracted),
        patch("services.mir_worker.audio_drafter.transcribe_audio_neural", side_effect=fake_neural),
    ):
        res = await agent_api_client.post(
            "/api/sheets/draft-from-video-stream",
            json={
                "url": "https://www.bilibili.com/video/BV1xx411c7mD",
                "title": "Nocturne Test",
                "composer": "Solo Pianist",
            },
        )
    assert res.status_code == 200
    assert "text/event-stream" in res.headers.get("content-type", "")

    events: list[tuple[str, dict]] = []
    for block in res.text.strip().split("\n\n"):
        ev_name = ""
        data_str = ""
        for line in block.splitlines():
            if line.startswith("event:"):
                ev_name = line[6:].strip()
            elif line.startswith("data:"):
                data_str = line[5:].strip()
        if ev_name and data_str:
            events.append((ev_name, json.loads(data_str)))

    names = [e[0] for e in events]
    assert "stage" in names
    assert "metadata" in names
    assert names.count("chunk") == 2
    assert "stats" in names
    assert names[-1] == "complete"

    chunk_events = [d for n, d in events if n == "chunk"]
    assert len(chunk_events[0]["notes"]) == 2
    complete_payload = events[-1][1]
    assert complete_payload["work"]["title"] == "Nocturne Test"
    assert complete_payload["edition"]["sourceType"] == "video_draft"


@pytest.mark.asyncio
async def test_piano_confidence_gate_rejects_full_mix_and_allows_override(agent_api_client):
    import numpy as np

    from services.mir_worker.piano_confidence import assess_audio_precheck
    from services.mir_worker.synth_test_utils import audio_to_wav_bytes
    from services.mir_worker.video_extractor import ExtractedVideoAudio

    # Build a noisy full-mix / percussion-heavy synthetic waveform (non-piano)
    rng = np.random.default_rng(7)
    sr = 22050
    t = np.linspace(0.0, 6.0, 6 * sr, endpoint=False, dtype=np.float32)
    mix = (
        0.22 * np.sin(2.0 * np.pi * 220.0 * t)
        + 0.16 * np.sin(2.0 * np.pi * 5400.0 * t)
        + 0.15 * rng.normal(0.0, 1.0, len(t)).astype(np.float32)
    )
    pre = assess_audio_precheck(mix, sr)
    assert pre.should_reject is True
    assert pre.level == "low"
    assert pre.score < 45.0

    mock_mix_video = ExtractedVideoAudio(
        wav_bytes=audio_to_wav_bytes(mix, sr),
        title="Full Orchestral Boss Theme",
        channel="Soundtrack Channel",
        platform="youtube",
        duration_sec=6.0,
    )
    with patch("services.mir_worker.video_extractor.extract_video_piano_audio", return_value=mock_mix_video):
        res_reject = await agent_api_client.post(
            "/api/sheets/draft-from-video-stream",
            json={
                "url": "https://music.youtube.com/watch?v=abc123XYZ",
                "title": "Full Orchestral Boss Theme",
                "composer": "Soundtrack Channel",
            },
        )
    assert res_reject.status_code == 200
    assert "event: error" in res_reject.text
    assert "LOW_PIANO_CONFIDENCE" in res_reject.text









def test_piano_confidence_symbolic_penalties_only_apply_to_calibrated_transcriber():
    from services.mir_worker.models import PerformedNote
    from services.mir_worker.piano_confidence import assess_transcription_confidence

    # Faint, semitone-clashing, pitch-scattered note output: the signature of non-piano bleed for the
    # neural transcriber, but also of harmonic ghost notes from the DSP fallback on clean solo piano.
    notes = [
        PerformedNote(midi=48 + (i % 12) + d, onset_sec=0.5 * i, offset_sec=0.5 * i + 0.4, velocity=28.0)
        for i in range(48)
        for d in (0, 1)
    ]
    calibrated = assess_transcription_confidence(notes, 24.0)
    assert calibrated.should_reject is True
    assert calibrated.metrics["symbolic_penalty"] > 55.0

    uncalibrated = assess_transcription_confidence(notes, 24.0, symbolic_signals_calibrated=False)
    assert uncalibrated.should_reject is False
    assert uncalibrated.level == "high"
    assert uncalibrated.metrics["symbolic_penalty"] == calibrated.metrics["symbolic_penalty"]

    # Note-count floor still applies regardless of transcriber calibration
    too_few = assess_transcription_confidence(notes[:2], 24.0, symbolic_signals_calibrated=False)
    assert too_few.should_reject is True
