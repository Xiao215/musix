from __future__ import annotations

import io
import wave
from pathlib import Path

import numpy as np
import pytest
from music21 import chord, key, meter, note, stream, tempo

from services.mir_worker.catalog import get_catalog_entry
from services.mir_worker.grader import grade_performance
from services.mir_worker.models import ParsedScore
from services.mir_worker.piano_synth import build_preview_plan, synthesize_expressive_piano_wav
from services.mir_worker.sample_scores import (
    build_ghibli_waltz_study_musicxml,
    build_nocturne_study_musicxml,
    build_pop_acg_ballad_musicxml,
)
from services.mir_worker.score_parser import parse_music21_score, parse_score_bytes
from services.mir_worker.sheet_annotator import auto_annotate_score


def _wav_samples(wav_bytes: bytes) -> tuple[np.ndarray, int]:
    with wave.open(io.BytesIO(wav_bytes), "rb") as wf:
        sr = wf.getframerate()
        raw = wf.readframes(wf.getnframes())
    arr = np.frombuffer(raw, dtype=np.int16).astype(np.float64) / 32768.0
    return arr, sr


def _build_two_chord_bar_musicxml() -> bytes:
    """Create a 2-measure 4/4 score where m.1 shifts clearly from C major (beats 1-2) to F major (beats 3-4)."""
    s = stream.Score()
    rh = stream.Part(id="P1")
    lh = stream.Part(id="P2")
    for p in (rh, lh):
        p.insert(0, tempo.MetronomeMark(number=84))
        p.insert(0, key.Key("C"))
        p.insert(0, meter.TimeSignature("4/4"))

    # Measure 1: C major (beats 1-2) -> F major (beats 3-4)
    m1_rh = stream.Measure(number=1)
    m1_rh.append(note.Note("E5", quarterLength=2.0))
    m1_rh.append(note.Note("A5", quarterLength=2.0))
    m1_lh = stream.Measure(number=1)
    m1_lh.append(chord.Chord(["C3", "G3"], quarterLength=2.0))
    m1_lh.append(chord.Chord(["F3", "C4"], quarterLength=2.0))

    # Measure 2: G major (beats 1-2) -> C major (beats 3-4)
    m2_rh = stream.Measure(number=2)
    m2_rh.append(note.Note("D5", quarterLength=2.0))
    m2_rh.append(note.Note("C5", quarterLength=2.0))
    m2_lh = stream.Measure(number=2)
    m2_lh.append(chord.Chord(["G2", "D3", "B3"], quarterLength=2.0))
    m2_lh.append(chord.Chord(["C3", "E3", "G3"], quarterLength=2.0))

    rh.append([m1_rh, m2_rh])
    lh.append([m1_lh, m2_lh])
    s.insert(0, rh)
    s.insert(0, lh)
    from music21.musicxml import m21ToXml

    return m21ToXml.GeneralObjectExporter(s).parse()


def test_minor_keys_sharp_keys_and_pure_triad_harmony_symbols():
    waltz = parse_score_bytes(build_ghibli_waltz_study_musicxml(), "waltz.musicxml")
    nocturne = parse_score_bytes(build_nocturne_study_musicxml(), "nocturne.musicxml")
    starlight = parse_score_bytes(build_pop_acg_ballad_musicxml(), "starlight.musicxml")

    assert waltz.key_signature.lower() == "d minor"
    assert nocturne.key_signature.lower() == "a minor"
    # Pure triad in bar 1 of Windmill Waltz (D3, A3, D4, A4, F4) must be "Dm", NOT "Dm7"
    assert waltz.measures[0].harmony_label == "Dm"
    # Starlight Harbor m.1 is G-B-D-F# (true Gmaj7!)
    assert starlight.measures[0].harmony_label == "Gmaj7"
    assert all(m.harmony_label for m in waltz.measures)

    # Pure C major triad must label "C", NOT "C7" or "Cmaj7"
    s_c = stream.Score()
    p_c = stream.Part(id="P1")
    p_c.insert(0, key.Key("C"))
    p_c.insert(0, meter.TimeSignature("4/4"))
    m_c = stream.Measure(number=1)
    m_c.append(chord.Chord(["C3", "E3", "G3", "C4"], quarterLength=4.0))
    p_c.append(m_c)
    s_c.insert(0, p_c)
    parsed_c = parse_music21_score(s_c, fallback_title="Pure C triad")
    assert parsed_c.measures[0].harmony_label == "C"

    # Sharp-key spelling: B minor / B major should use F# (not Gb)
    s = stream.Score()
    p = stream.Part(id="P1")
    p.insert(0, key.Key("b"))
    p.insert(0, meter.TimeSignature("4/4"))
    m = stream.Measure(number=1)
    m.append(chord.Chord(["F#3", "A#3", "C#4"], quarterLength=4.0))
    p.append(m)
    s.insert(0, p)
    parsed_b = parse_music21_score(s, fallback_title="B minor sharp test")
    assert parsed_b.key_signature.lower() == "b minor"
    assert parsed_b.measures[0].harmony_label == "F#"


def test_auto_annotator_adds_clean_pedal_for_ballad_multi_chord_bar_and_respects_baroque():
    # 1. Bare Pop/ACG arrangement (0 pedal marks) should get ~1 clean harmonic pedal per bar
    #    (no bogus beat-3 refreshes on 1-5-8-5 arpeggios!) and lift quality
    pop_xml = build_pop_acg_ballad_musicxml()
    pop_score = parse_score_bytes(pop_xml, "starlight.musicxml")
    assert len(pop_score.pedal_marks) == 0

    pop_ann = auto_annotate_score(pop_score, pop_xml, genre_profile="pop_acg")
    assert 6 <= len(pop_ann.ai_pedals) <= 10
    assert "Syncopated" in pop_ann.pedaling_style
    assert (
        pop_ann.projected_after_quality["overallScore"]
        > pop_ann.before_quality["overallScore"] + 5.0
    )

    # 2. Genuine 2-chord bar (C -> F in m.1, G -> C in m.2) should propose beat-1 AND beat-3 pedals
    two_chord_xml = _build_two_chord_bar_musicxml()
    two_chord_score = parse_score_bytes(two_chord_xml, "two_chord.musicxml")
    two_ann = auto_annotate_score(two_chord_score, two_chord_xml, genre_profile="pop_acg")
    m1_beats = sorted(float(p["beat"]) for p in two_ann.ai_pedals if p["measure"] == 1)
    assert len(m1_beats) >= 2
    assert m1_beats[0] == pytest.approx(1.0)
    assert m1_beats[1] >= 2.5

    # Preview plan renders BOTH beat-1 and beat-3 pedal spans inside m.1!
    two_plan = build_preview_plan(
        two_chord_score,
        overlays=[{"id": "ov-2", "layerType": "ai_pedal", "visible": True, "items": two_ann.ai_pedals}],
        hands="both",
        apply_overlays=True,
    )
    m1_end_sec = two_plan.measure_timings[0].end_sec
    m1_pedals = [p for p in two_plan.pedals if p.onset_sec < m1_end_sec - 0.05]
    assert len(m1_pedals) >= 2
    assert m1_pedals[0].offset_sec <= m1_pedals[1].onset_sec + 0.05

    # 3. Baroque Arpeggio Prelude must NOT blindly slap Ped. on every bar
    baroque_entry = get_catalog_entry("cat-baroque-prelude")
    assert baroque_entry is not None
    baroque_xml = baroque_entry.builder()
    baroque_score = parse_score_bytes(baroque_xml, "baroque.musicxml")
    baroque_ann = auto_annotate_score(baroque_score, baroque_xml, genre_profile="classical")
    assert "Baroque" in baroque_ann.pedaling_style
    assert len(baroque_ann.ai_pedals) <= 1


def test_expressive_piano_preview_integrity_overlays_and_empty_score():
    pop_xml = build_pop_acg_ballad_musicxml()
    pop_score = parse_score_bytes(pop_xml, "starlight.musicxml")
    ann = auto_annotate_score(pop_score, pop_xml, genre_profile="pop_acg")

    # Mark half of pedals rejected, and also test hidden overlay
    mixed_pedals = [
        {**item, "status": "rejected" if idx % 2 == 0 else "accepted"}
        for idx, item in enumerate(ann.ai_pedals)
    ]
    overlays_visible = [
        {"id": "ov-p", "layerType": "ai_pedal", "visible": True, "items": mixed_pedals},
        {"id": "ov-d", "layerType": "reference_dynamics", "visible": True, "items": ann.reference_dynamics},
    ]
    overlays_hidden = [
        {"id": "ov-p", "layerType": "ai_pedal", "visible": False, "items": ann.ai_pedals},
    ]

    plan_raw = build_preview_plan(pop_score, overlays=overlays_visible, hands="both", apply_overlays=False)
    plan_mixed = build_preview_plan(pop_score, overlays=overlays_visible, hands="both", apply_overlays=True)
    plan_hidden = build_preview_plan(pop_score, overlays=overlays_hidden, hands="both", apply_overlays=True)
    plan_rh = build_preview_plan(pop_score, overlays=overlays_visible, hands="right", apply_overlays=True)
    plan_lh = build_preview_plan(pop_score, overlays=overlays_visible, hands="left", apply_overlays=True)

    expected_accepted = sum(1 for item in mixed_pedals if item["status"] != "rejected")
    assert len(plan_raw.pedals) == 0
    assert len(plan_hidden.pedals) == 0
    assert plan_mixed.used_overlay_pedals == expected_accepted
    assert len(plan_rh.notes) + len(plan_lh.notes) == len(plan_mixed.notes)
    assert len(plan_rh.notes) > 0 and len(plan_lh.notes) > 0

    wav_raw = synthesize_expressive_piano_wav(plan_raw)
    wav_ov = synthesize_expressive_piano_wav(plan_mixed)
    wav_rh = synthesize_expressive_piano_wav(plan_rh)
    wav_lh = synthesize_expressive_piano_wav(plan_lh)
    for blob in (wav_raw, wav_ov, wav_rh, wav_lh):
        assert blob[:4] == b"RIFF"
        samples, sr = _wav_samples(blob)
        assert sr == 22050
        assert samples.size > sr
        assert np.all(np.isfinite(samples))
        rms = float(np.sqrt(np.mean(samples**2)))
        assert 0.01 < rms < 0.75

    assert wav_raw != wav_ov
    assert wav_rh != wav_lh

    # Empty score safety (0 notes must never divide-by-zero or crash)
    empty_score = ParsedScore(
        title="Silence",
        composer="Test",
        key_signature="C major",
        time_signature="4/4",
        tempo_bpm=96.0,
        measure_count=0,
        notes=[],
        measures=[],
        dynamics=[],
        pedal_marks=[],
        pitch_contour_hash="empty",
        qa_score=100.0,
        qa_issues=[],
    )
    empty_plan = build_preview_plan(empty_score)
    empty_wav = synthesize_expressive_piano_wav(empty_plan)
    assert empty_wav[:4] == b"RIFF"


def test_grader_pedal_blur_feedback_cites_actual_chord_change():
    from services.mir_worker.aligner import align_performance_to_score
    from services.mir_worker.models import PerformedPedal

    waltz = parse_score_bytes(build_ghibli_waltz_study_musicxml(), "waltz.musicxml")
    plan = build_preview_plan(waltz, apply_overlays=False)
    alignment = align_performance_to_score(waltz, plan.notes)
    # Hold sustain pedal continuously across multiple harmonic changes
    blurred_pedals = [PerformedPedal(onset_sec=0.05, offset_sec=plan.duration_sec, depth=1.0)]
    report = grade_performance(
        "s-blur-p5",
        "ed-waltz",
        waltz,
        alignment,
        plan.notes,
        blurred_pedals,
        plan.duration_sec,
        "pop_acg",
        "midi_live",
    )
    blur_issues = [iss for iss in report["issues"] if iss["category"] == "pedal"]
    assert len(blur_issues) > 0
    # At least one pedal blur issue should mention a concrete harmonic transition with "->"
    assert any("->" in iss["title"] and "->" in iss["detail"] for iss in blur_issues)


@pytest.mark.asyncio
async def test_phase5_api_preview_plan_range_headers_and_auto_annotate(tmp_path: Path, monkeypatch):
    from httpx import ASGITransport, AsyncClient

    from services.api.app import config as config_mod
    from services.api.app import db as db_mod
    from services.api.app.main import app

    monkeypatch.setattr(config_mod.config, "musix_data_dir", str(tmp_path))
    monkeypatch.setattr(config_mod.config, "musix_database_url", f"sqlite+aiosqlite:///{tmp_path}/p5.db")
    monkeypatch.setattr(config_mod.config, "musix_settings_file", str(tmp_path / "settings.json"))
    db_mod._engine = None
    db_mod._session_factory = None
    await db_mod.init_db_and_seed()

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as client:
        # 404 safety on nonexistent editions
        assert (await client.get("/api/editions/nonexistent-id/preview-plan")).status_code == 404
        assert (await client.get("/api/editions/nonexistent-id/reference-audio")).status_code == 404
        assert (await client.post("/api/sheets/nonexistent-id/auto-annotate", json={})).status_code == 404

        works = (await client.get("/api/works")).json()["works"]
        starlight = next(w for w in works if "Starlight" in w["title"])
        ed_id = starlight["editions"][0]["id"]

        # Before auto-annotate: raw preview plan has no pedaled bars and Gmaj7 in m.1
        plan_before = (await client.get(f"/api/editions/{ed_id}/preview-plan?hands=both&applyOverlays=true")).json()
        assert plan_before["usedOverlayPedals"] == 0
        assert all(not mt["pedalActive"] for mt in plan_before["measureTimings"])
        assert plan_before["measureTimings"][0]["harmonyLabel"] == "Gmaj7"

        # Auto-annotate Starlight Harbor
        ann_res = await client.post(f"/api/sheets/{ed_id}/auto-annotate", json={"genreProfile": "pop_acg"})
        assert ann_res.status_code == 200
        ann_data = ann_res.json()
        assert 6 <= ann_data["summary"]["aiPedals"] <= 10
        assert ann_data["projectedAfterQuality"]["overallScore"] > ann_data["beforeQuality"]["overallScore"]
        assert len(ann_data["edition"]["overlays"]) >= 2

        # After auto-annotate: preview-plan with applyOverlays=true activates pedal bars; applyOverlays=false stays dry
        plan_on = (await client.get(f"/api/editions/{ed_id}/preview-plan?hands=both&applyOverlays=true")).json()
        plan_off = (await client.get(f"/api/editions/{ed_id}/preview-plan?hands=both&applyOverlays=false")).json()
        assert plan_on["usedOverlayPedals"] >= 6
        assert any(mt["pedalActive"] for mt in plan_on["measureTimings"])
        assert plan_off["usedOverlayPedals"] == 0

        # Full WAV download includes Accept-Ranges + private no-cache
        wav_rh = await client.get(f"/api/editions/{ed_id}/reference-audio?hands=right&applyOverlays=true")
        assert wav_rh.status_code == 200
        assert wav_rh.headers["content-type"].startswith("audio/wav")
        assert wav_rh.headers.get("accept-ranges") == "bytes"
        assert "no-cache" in wav_rh.headers.get("cache-control", "")
        assert len(wav_rh.content) > 4000

        # Atomic bulk Accept All overlay items in a single PATCH request
        pedal_ov = next(ov for ov in ann_data["edition"]["overlays"] if ov["layerType"] == "ai_pedal")
        bulk_res = await client.patch(
            f"/api/overlays/{pedal_ov['id']}",
            json={"bulkStatus": "accepted"},
        )
        assert bulk_res.status_code == 200
        updated_items = bulk_res.json()["overlay"]["items"]
        assert len(updated_items) >= 6
        assert all(it["status"] == "accepted" for it in updated_items)

        # HTTP Range request returns 206 Partial Content for reliable browser seeking
        wav_partial = await client.get(
            f"/api/editions/{ed_id}/reference-audio?hands=right&applyOverlays=true",
            headers={"Range": "bytes=0-1023"},
        )
        assert wav_partial.status_code == 206
        assert len(wav_partial.content) == 1024
        assert wav_partial.headers["content-range"].startswith("bytes 0-1023/")
