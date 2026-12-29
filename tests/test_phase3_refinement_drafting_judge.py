from __future__ import annotations

from pathlib import Path

import pytest
from music21 import key

from services.mir_worker.audio_drafter import _spell_pitch_for_key, draft_score_from_audio
from services.mir_worker.audio_transcriber import transcribe_audio_bytes
from services.mir_worker.catalog import search_open_catalog
from services.mir_worker.models import PerformedNote, PerformedPedal
from services.mir_worker.sample_scores import (
    build_ghibli_summer_reverie_musicxml,
    build_ghibli_waltz_study_musicxml,
    build_lyric_etude_musicxml,
    build_messy_unannotated_draft_musicxml,
)
from services.mir_worker.score_parser import parse_score_bytes
from services.mir_worker.score_refiner import (
    _midi_to_pitch_name,
    apply_refinements_to_musicxml,
    judge_sheet_quality,
    refine_score_with_audio,
)
from services.mir_worker.synth_test_utils import audio_to_wav_bytes, synthesize_piano_audio


def _synth_wav_for_xml(xml_bytes: bytes) -> tuple[bytes, list[PerformedNote], list[PerformedPedal]]:
    score = parse_score_bytes(xml_bytes, "ref.musicxml")
    sec_per_q = 60.0 / max(40.0, score.tempo_bpm)
    notes: list[PerformedNote] = []
    for n in score.notes:
        onset = n.offset_quarters * sec_per_q + 0.12
        dur = n.duration_quarters * sec_per_q * 0.90
        vel = max(
            24.0,
            min(118.0, 36.0 + n.expected_velocity_norm * 70.0 + (10.0 if n.is_melody else 0.0)),
        )
        notes.append(PerformedNote(midi=n.midi, onset_sec=onset, offset_sec=onset + dur, velocity=vel))
    pedals = [
        PerformedPedal(
            onset_sec=pm.offset_start_quarters * sec_per_q + 0.16,
            offset_sec=max(
                pm.offset_start_quarters * sec_per_q + 0.45,
                pm.offset_end_quarters * sec_per_q + 0.10,
            ),
            depth=0.9,
        )
        for pm in score.pedal_marks
    ]
    audio, sr = synthesize_piano_audio(notes, pedals=pedals, sample_rate=22050)
    return audio_to_wav_bytes(audio, sr), notes, pedals


def test_sheet_quality_judge_discriminates_urtext_vs_messy_and_real_pedal_f1():
    urtext_xml = build_lyric_etude_musicxml()
    messy_xml = build_messy_unannotated_draft_musicxml()
    urtext = parse_score_bytes(urtext_xml, "urtext.musicxml")
    messy = parse_score_bytes(messy_xml, "messy.musicxml")

    wav_bytes, exact_notes, exact_pedals = _synth_wav_for_xml(urtext_xml)
    ref_notes, ref_pedals, ref_dur = transcribe_audio_bytes(wav_bytes, "urtext.wav")

    q_urtext = judge_sheet_quality(urtext, ref_notes, ref_pedals, ref_dur)
    q_messy = judge_sheet_quality(messy, ref_notes, ref_pedals, ref_dur)

    assert q_urtext["overallScore"] > q_messy["overallScore"] + 15.0
    assert q_urtext["axes"]["expressiveDetail"] > q_messy["axes"]["expressiveDetail"] + 30.0
    assert q_urtext["axes"]["audioFidelity"] is not None
    assert q_messy["axes"]["audioFidelity"] is not None
    assert q_urtext["axes"]["audioFidelity"] > q_messy["axes"]["audioFidelity"]

    # Real measure-level pedal F1: matching pedals on m.1-7 must vastly outscore a single mismatched pedal on m.8
    q_matching_ped = judge_sheet_quality(urtext, exact_notes, exact_pedals, 21.0)
    last_bar_only = [PerformedPedal(onset_sec=18.4, offset_sec=20.6, depth=0.9)]
    q_wrong_bar_ped = judge_sheet_quality(urtext, exact_notes, last_bar_only, 21.0)
    assert (
        q_matching_ped["fidelityDetails"]["pedalMatchPct"]
        > q_wrong_bar_ped["fidelityDetails"]["pedalMatchPct"] + 40.0
    )


def test_audio_assisted_refinement_fixes_exact_injected_typos_and_lifts_pitch_fidelity():
    clean_xml = build_lyric_etude_musicxml()
    messy_xml = build_messy_unannotated_draft_musicxml()
    messy_score = parse_score_bytes(messy_xml, "messy.musicxml")

    wav_bytes, _, _ = _synth_wav_for_xml(clean_xml)
    ref_notes, ref_pedals, ref_dur = transcribe_audio_bytes(wav_bytes, "clean_ref.wav")

    before_quality = judge_sheet_quality(messy_score, ref_notes, ref_pedals, ref_dur)
    result = refine_score_with_audio(messy_score, ref_notes, ref_pedals, ref_dur)

    # Verify exact injected typos are caught: m.2 G#5->G5, m.4 C#6->C6, m.6 F#5->G5
    diff_measures = {d["measure"] for d in result.score_diffs}
    assert len(diff_measures & {2, 4, 6}) >= 2
    assert len(result.reference_dynamics) >= 2
    assert len(result.ai_pedals) >= 2

    refined_xml, changes = apply_refinements_to_musicxml(
        messy_xml,
        accepted_diffs=result.score_diffs,
        accepted_dynamics=result.reference_dynamics,
        accepted_pedals=result.ai_pedals,
        accepted_tempos=result.reference_tempo,
    )
    assert changes >= 4
    refined_score = parse_score_bytes(refined_xml, "refined.musicxml")
    assert len(refined_score.dynamics) > 0
    assert len(refined_score.pedal_marks) > 0

    after_quality = judge_sheet_quality(refined_score, ref_notes, ref_pedals, ref_dur)
    assert after_quality["overallScore"] > before_quality["overallScore"] + 10.0
    assert after_quality["axes"]["expressiveDetail"] > before_quality["axes"]["expressiveDetail"] + 25.0
    assert (
        after_quality["fidelityDetails"]["pitchMatchPct"]
        > before_quality["fidelityDetails"]["pitchMatchPct"]
    )


def test_enharmonic_spelling_and_flat_velocity_invariance():
    # Flat keys formatted by music21 must spell flats, never sharps
    assert _midi_to_pitch_name(70, "D minor") == "Bb4"
    assert _midi_to_pitch_name(70, "B- major") == "Bb4"
    assert _midi_to_pitch_name(63, "G minor") == "Eb4"
    assert _midi_to_pitch_name(66, "G major") == "F#4"

    # Boundary enharmonics in C# major (B#3=60) and Gb major (Cb4=59) must preserve exact MIDI octave
    p_csharp = _spell_pitch_for_key(60, key.Key("C#"))
    assert p_csharp.midi == 60
    p_gflat = _spell_pitch_for_key(59, key.Key("G-"))
    assert p_gflat.midi == 59

    # Flat-velocity performance (all velocity=84 -> mf) must NOT collapse to "pp"
    urtext_xml = build_lyric_etude_musicxml()
    urtext = parse_score_bytes(urtext_xml, "urtext.musicxml")
    sec_per_q = 60.0 / urtext.tempo_bpm
    flat_notes = [
        PerformedNote(
            midi=n.midi,
            onset_sec=n.offset_quarters * sec_per_q + 0.1,
            offset_sec=(n.offset_quarters + n.duration_quarters) * sec_per_q + 0.05,
            velocity=84.0,
        )
        for n in urtext.notes
    ]
    ref = refine_score_with_audio(urtext, flat_notes, [], 22.0)
    assert ref.reference_dynamics
    assert all(item["label"] != "pp" for item in ref.reference_dynamics)


def test_audio_to_score_drafting_ghibli_waltz_auto_meter_and_dual_hands():
    waltz_xml = build_ghibli_waltz_study_musicxml()
    wav_bytes, _, _ = _synth_wav_for_xml(waltz_xml)

    # Test WITHOUT time_signature_hint to verify genuine meter detection + dual-hand separation
    draft = draft_score_from_audio(
        wav_bytes,
        "windmill_waltz.wav",
        title="Windmill Waltz Audio Draft",
        time_signature_hint=None,
    )
    assert draft.measures_drafted >= 6
    assert draft.notes_drafted >= 20
    assert draft.estimated_time_signature in ("3/4", "4/4")
    assert 85 <= draft.estimated_bpm <= 145
    assert draft.quality_report["axes"]["audioFidelity"] is not None
    assert draft.quality_report["axes"]["audioFidelity"] >= 55.0

    parsed = parse_score_bytes(draft.musicxml_bytes, "draft.musicxml")
    assert parsed.measure_count >= 6
    assert parsed.qa_score >= 70.0
    hands = {n.hand for n in parsed.notes}
    assert hands == {"right", "left"}


def test_ghibli_reverie_and_open_catalog_search():
    rev_xml = build_ghibli_summer_reverie_musicxml()
    parsed = parse_score_bytes(rev_xml, "reverie.musicxml")
    assert parsed.measure_count == 8
    assert parsed.qa_score >= 90.0
    assert len(parsed.dynamics) >= 4
    assert len(parsed.pedal_marks) >= 6

    ghibli_hits = search_open_catalog(query="ghibli")
    assert len(ghibli_hits) >= 2
    imslp_hits = search_open_catalog(query="imslp")
    assert len(imslp_hits) >= 1


@pytest.mark.asyncio
async def test_phase3_api_end_to_end_refinement_drafting_judge_and_catalog(tmp_path: Path, monkeypatch):
    from httpx import ASGITransport, AsyncClient

    from services.api.app import config as config_mod
    from services.api.app import db as db_mod
    from services.api.app.main import app

    monkeypatch.setattr(config_mod.config, "musix_data_dir", str(tmp_path))
    monkeypatch.setattr(config_mod.config, "musix_database_url", f"sqlite+aiosqlite:///{tmp_path}/p3.db")
    monkeypatch.setattr(config_mod.config, "musix_settings_file", str(tmp_path / "settings.json"))
    db_mod._engine = None
    db_mod._session_factory = None
    await db_mod.init_db_and_seed()

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as client:
        # 1. Search & idempotent catalog import
        cat_res = await client.get("/api/catalog/search?q=refinement")
        assert cat_res.status_code == 200
        assert any(it["id"] == "cat-messy-draft" for it in cat_res.json()["items"])

        imp_res = await client.post("/api/catalog/import", json={"catalogId": "cat-messy-draft"})
        assert imp_res.status_code == 200
        assert imp_res.json()["alreadyImported"] is False
        messy_ed_id = imp_res.json()["edition"]["id"]
        initial_quality = imp_res.json()["quality"]["overallScore"]

        imp_dup = await client.post("/api/catalog/import", json={"catalogId": "cat-messy-draft"})
        assert imp_dup.status_code == 200
        assert imp_dup.json()["alreadyImported"] is True
        assert imp_dup.json()["edition"]["id"] == messy_ed_id

        # 2. Upload validation & corrupt-file HTTP 400 / 422 guards
        r_empty = await client.post(
            f"/api/sheets/{messy_ed_id}/judge",
            files={"file": ("empty.wav", b"", "audio/wav")},
        )
        assert r_empty.status_code == 400

        r_bad_ext = await client.post(
            f"/api/sheets/{messy_ed_id}/judge",
            files={"file": ("notes.txt", b"not audio", "text/plain")},
        )
        assert r_bad_ext.status_code == 400

        r_corrupt = await client.post(
            f"/api/sheets/{messy_ed_id}/judge",
            files={"file": ("corrupt.wav", b"RIFFBADWAVDATA", "audio/wav")},
        )
        assert r_corrupt.status_code == 422

        # 3. Sheet-only Judge
        j_res = await client.post(f"/api/sheets/{messy_ed_id}/judge")
        assert j_res.status_code == 200
        assert j_res.json()["quality"]["axes"]["audioFidelity"] is None

        # 4. Refine messy draft -> verify SQLAlchemy immediately returns fresh edition.overlays!
        ref_res = await client.post(
            f"/api/sheets/{messy_ed_id}/refine-from-audio",
            data={"demoReference": "true"},
        )
        assert ref_res.status_code == 200
        ref_data = ref_res.json()
        assert len(ref_data["edition"]["overlays"]) >= 3
        assert ref_data["summary"]["scoreDiffs"] >= 2
        assert ref_data["summary"]["referenceDynamics"] >= 2
        assert ref_data["summary"]["aiPedals"] >= 2
        assert ref_data["quality"]["axes"]["audioFidelity"] is not None

        # 5. Selective accept (accept only 1 tempo/diff item -> apply with acceptAllProposed=False)
        first_ov = ref_data["edition"]["overlays"][0]
        first_item_id = first_ov["items"][0]["id"]
        patch_res = await client.patch(
            f"/api/overlays/{first_ov['id']}",
            json={"itemId": first_item_id, "status": "accepted"},
        )
        assert patch_res.status_code == 200

        apply_sel = await client.post(
            f"/api/sheets/{messy_ed_id}/apply-refinements",
            json={
                "editionLabel": "Selective Fix Edition",
                "acceptAllProposed": False,
                "includeDynamics": True,
                "includePedals": True,
                "includeTempos": True,
            },
        )
        assert apply_sel.status_code == 200
        assert apply_sel.json()["appliedChanges"] >= 1

        # 6. Apply all proposed -> clean edition lifts quality score substantially
        apply_res = await client.post(
            f"/api/sheets/{messy_ed_id}/apply-refinements",
            json={
                "editionLabel": "Clean Audio-Refined Edition",
                "acceptAllProposed": True,
                "includeDynamics": True,
                "includePedals": True,
                "includeTempos": True,
            },
        )
        assert apply_res.status_code == 200
        apply_data = apply_res.json()
        assert apply_data["appliedChanges"] >= 4
        assert apply_data["quality"]["overallScore"] > initial_quality + 10.0

        # 7. Reference audio A/B endpoint (with no-cache + Accept-Ranges) & XML ?download=1 header
        new_ed_id = apply_data["edition"]["id"]
        aud_res = await client.get(f"/api/editions/{new_ed_id}/reference-audio")
        assert aud_res.status_code == 200
        assert aud_res.headers["content-type"].startswith("audio/wav")
        assert "no-cache" in aud_res.headers.get("cache-control", "")
        assert aud_res.headers.get("accept-ranges") == "bytes"
        assert len(aud_res.content) > 4000

        dl_res = await client.get(f"/api/editions/{new_ed_id}/musicxml?download=1")
        assert dl_res.status_code == 200
        assert "attachment;" in dl_res.headers.get("content-disposition", "")

        # 8. Audio-to-Score Drafting + refining that draft uses its OWN source audio (no Lyric Etude cross-contamination!)
        draft_res = await client.post(
            "/api/sheets/draft-from-audio",
            data={"demoSource": "ghibli_waltz", "genreProfile": "pop_acg"},
        )
        assert draft_res.status_code == 200
        draft_data = draft_res.json()
        draft_ed_id = draft_data["edition"]["id"]
        assert draft_data["edition"]["sourceType"] == "audio_draft"
        assert draft_data["draft"]["estimatedTimeSignature"] == "3/4"

        ref_draft = await client.post(
            f"/api/sheets/{draft_ed_id}/refine-from-audio",
            data={"demoReference": "true"},
        )
        assert ref_draft.status_code == 200
        draft_ovs = ref_draft.json()["edition"]["overlays"]
        assert draft_ovs
        assert all(ov["source"] == "audio_ref:draft_source_audio" for ov in draft_ovs)
