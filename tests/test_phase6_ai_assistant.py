from __future__ import annotations

from pathlib import Path

import pytest
from music21 import chord, key, meter, stream

from services.mir_worker.catalog import get_catalog_entry
from services.mir_worker.models import ParsedScore, ScoreMeasure
from services.mir_worker.music_assistant import (
    AssistantEditionInput,
    build_music_assistant_response,
)
from services.mir_worker.sample_scores import (
    build_ghibli_waltz_study_musicxml,
    build_pop_acg_ballad_musicxml,
)
from services.mir_worker.score_parser import parse_music21_score, parse_score_bytes


def test_music_assistant_baroque_vs_pop_pedaling_and_measure_deep_dive():
    # 1. Bare Pop/ACG ballad should recommend syncopated pedal + auto_annotate action
    pop_xml = build_pop_acg_ballad_musicxml()
    pop_score = parse_score_bytes(pop_xml, "starlight.musicxml")
    pop_ed = AssistantEditionInput(
        edition_id="ed-pop",
        work_title="Starlight Harbor",
        composer="Musix Studio",
        edition_label="Original Arrangement",
        genre_profile="pop_acg",
        score=pop_score,
        overlays=[],
    )

    pedal_res = build_music_assistant_response(
        question="How should I use the sustain pedal on this piece?",
        editions=[pop_ed],
    )
    assert "Syncopated" in pedal_res["answer"]
    assert "0 written pedal" in pedal_res["answer"]
    assert any(a["kind"] == "auto_annotate" for a in pedal_res["actions"])
    assert len(pedal_res["citedMeasures"]) >= 2
    assert "Gmaj7" in pedal_res["groundedUserPrompt"]

    # 2. Baroque prelude must advise dry finger-legato clarity, NOT slapping pedal on every bar
    baroque_entry = get_catalog_entry("cat-baroque-prelude")
    assert baroque_entry is not None
    baroque_score = parse_score_bytes(baroque_entry.builder(), "baroque.musicxml")
    baroque_ed = AssistantEditionInput(
        edition_id="ed-baroque",
        work_title=baroque_entry.title,
        composer=baroque_entry.composer,
        edition_label=baroque_entry.edition_label,
        genre_profile="classical",
        score=baroque_score,
        overlays=[],
    )
    baroque_res = build_music_assistant_response(
        question="Should I use sustain pedal on this piece?",
        editions=[baroque_ed],
    )
    assert "dry" in baroque_res["answer"].lower()
    assert not any(a["kind"] == "auto_annotate" for a in baroque_res["actions"])

    # 3. Inline measure parsing ("Explain m.4") and Chinese range ("第4到第6小节")
    waltz_score = parse_score_bytes(build_ghibli_waltz_study_musicxml(), "waltz.musicxml")
    waltz_ed = AssistantEditionInput(
        edition_id="ed-waltz",
        work_title="Windmill Waltz in D Minor",
        composer="Musix Studio",
        edition_label="Original Study",
        genre_profile="pop_acg",
        score=waltz_score,
        overlays=[],
    )
    m4_res = build_music_assistant_response(question="Explain m.4 for me", editions=[waltz_ed])
    assert "[m.4]" in m4_res["answer"]
    assert 4 in m4_res["citedMeasures"]
    assert any(a["kind"] == "preview_measure" and a["measure"] == 4 for a in m4_res["actions"])

    zh_range = build_music_assistant_response(question="帮我看看第4到第6小节", editions=[waltz_ed])
    assert "m.4–6" in zh_range["contextSummary"]
    assert 4 in zh_range["citedMeasures"] and 6 in zh_range["citedMeasures"]


def test_music_assistant_intent_disambiguation_leap_accuracy_and_edge_cases():
    waltz_score = parse_score_bytes(build_ghibli_waltz_study_musicxml(), "waltz.musicxml")
    waltz_ed = AssistantEditionInput(
        edition_id="ed-waltz",
        work_title="Windmill Waltz",
        composer="Studio",
        edition_label="Original",
        genre_profile="pop_acg",
        score=waltz_score,
        overlays=[],
    )

    # Word-boundary intent checks: "tempo" must NOT match "mp" (dynamics); "rhythm in this take" must hit take_report
    tempo_res = build_music_assistant_response(question="What is the tempo of this piece?", editions=[waltz_ed])
    assert "Dynamics & Phrase Shaping" not in tempo_res["answer"]
    assert "Score Overview" in tempo_res["answer"]

    difficult_res = build_music_assistant_response(question="Which bar is most difficult?", editions=[waltz_ed])
    assert "Dynamics & Phrase Shaping" not in difficult_res["answer"]

    take_rhythm = build_music_assistant_response(
        question="How is my rhythm in this take?",
        editions=[waltz_ed],
        session_report={
            "workTitle": "Windmill Waltz",
            "scores": {"overall": 78, "pitch": 90, "rhythm": 65, "dynamics": None, "pedal": 80},
            "weakestSection": {
                "startMeasure": 5,
                "endMeasure": 7,
                "averageScore": 64.5,
                "primaryCategory": "rhythm",
            },
            "issues": [{"measure": None, "category": "rhythm", "title": "Rushed beat", "detail": "Slow down"}],
        },
    )
    assert "Practice Take Breakdown" in take_rhythm["answer"]
    assert "[m.5]" in take_rhythm["answer"] and "[m.7]" in take_rhythm["answer"]
    assert any(
        a["kind"] == "set_loop" and a["measure"] == 5 and a["endMeasure"] == 7
        for a in take_rhythm["actions"]
    )
    assert "m.5–7" in take_rhythm["groundedUserPrompt"]

    # Simultaneous LH octave chord must NOT be flagged as a 12-semitone leap!
    s = stream.Score()
    lh = stream.Part(id="P2")
    lh.insert(0, key.Key("C"))
    lh.insert(0, meter.TimeSignature("4/4"))
    m1 = stream.Measure(number=1)
    m1.append(chord.Chord(["C2", "C3"], quarterLength=2.0))
    m1.append(chord.Chord(["C2", "C3"], quarterLength=2.0))
    lh.append(m1)
    s.insert(0, lh)
    oct_score = parse_music21_score(s, fallback_title="Octave Chord Test")
    oct_ed = AssistantEditionInput(
        edition_id="ed-oct",
        work_title="Octave Study",
        composer="Test",
        edition_label="Clean",
        genre_profile="classical",
        score=oct_score,
        overlays=[],
    )
    tech_res = build_music_assistant_response(question="Check left hand leaps and fingering", editions=[oct_ed])
    assert "Left Hand leap" not in tech_res["answer"]

    # 0-measure empty score must not raise IndexError
    empty_score = ParsedScore(
        title="Empty",
        composer="Test",
        key_signature="C major",
        time_signature="4/4",
        tempo_bpm=90.0,
        measure_count=0,
        notes=[],
        measures=[],
        dynamics=[],
        pedal_marks=[],
        pitch_contour_hash="empty",
        qa_score=100.0,
        qa_issues=[],
    )
    empty_ed = AssistantEditionInput(
        edition_id="ed-empty",
        work_title="Empty Sheet",
        composer="Test",
        edition_label="Blank",
        genre_profile="classical",
        score=empty_score,
        overlays=[],
    )
    empty_res = build_music_assistant_response(question="Explain m.4", editions=[empty_ed])
    assert "0 engraved measures" in empty_res["answer"]

    # Pickup measure (measure == 0) + out-of-range clamp notice
    pickup_score = ParsedScore(
        title="Pickup",
        composer="Test",
        key_signature="C major",
        time_signature="3/4",
        tempo_bpm=100.0,
        measure_count=2,
        notes=[],
        measures=[
            ScoreMeasure(measure=0, start_quarters=0.0, end_quarters=1.0, time_signature="3/4", expected_quarters=3.0, actual_quarters=1.0),
            ScoreMeasure(measure=1, start_quarters=1.0, end_quarters=4.0, time_signature="3/4", expected_quarters=3.0, actual_quarters=3.0),
        ],
        dynamics=[],
        pedal_marks=[],
        pitch_contour_hash="pickup",
        qa_score=95.0,
        qa_issues=[],
    )
    pickup_ed = AssistantEditionInput(
        edition_id="ed-pickup",
        work_title="Pickup Waltz",
        composer="Test",
        edition_label="Original",
        genre_profile="classical",
        score=pickup_score,
        overlays=[],
    )
    clamped_res = build_music_assistant_response(
        question="Explain this bar",
        editions=[pickup_ed],
        measure_start=25,
        measure_end=25,
    )
    assert "spans measures 0–1" in clamped_res["answer"]


def test_music_assistant_multi_sheet_comparison_and_empty_reference():
    waltz_score = parse_score_bytes(build_ghibli_waltz_study_musicxml(), "waltz.musicxml")
    pop_score = parse_score_bytes(build_pop_acg_ballad_musicxml(), "starlight.musicxml")

    ed1 = AssistantEditionInput(
        edition_id="ed-1",
        work_title="Windmill Waltz",
        composer="Studio",
        edition_label="Urtext",
        genre_profile="pop_acg",
        score=waltz_score,
        overlays=[],
    )
    ed2 = AssistantEditionInput(
        edition_id="ed-2",
        work_title="Starlight Harbor",
        composer="Studio",
        edition_label="Bare Draft",
        genre_profile="pop_acg",
        score=pop_score,
        overlays=[],
    )

    cmp_res = build_music_assistant_response(
        question="Compare these two sheets",
        editions=[ed1, ed2],
    )
    assert "Edition Comparison" in cmp_res["answer"]
    assert "Windmill Waltz" in cmp_res["answer"]
    assert "Starlight Harbor" in cmp_res["answer"]
    # Refine button should target the lower-QA edition (Starlight Harbor, ed-2)
    assert any(a["kind"] == "open_refine" and a["editionId"] == "ed-2" for a in cmp_res["actions"])

    empty_res = build_music_assistant_response(question="Help", editions=[])
    assert "No sheet edition" in empty_res["answer"]


@pytest.mark.asyncio
async def test_phase6_api_assistant_with_sheet_measure_take_report_and_validation(tmp_path: Path, monkeypatch):
    from httpx import ASGITransport, AsyncClient

    from services.api.app import config as config_mod
    from services.api.app import db as db_mod
    from services.api.app.main import app

    monkeypatch.setattr(config_mod.config, "musix_data_dir", str(tmp_path))
    monkeypatch.setattr(config_mod.config, "musix_database_url", f"sqlite+aiosqlite:///{tmp_path}/p6.db")
    monkeypatch.setattr(config_mod.config, "musix_settings_file", str(tmp_path / "settings.json"))
    db_mod._engine = None
    db_mod._session_factory = None
    await db_mod.init_db_and_seed()

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as client:
        # Input validation guards (whitespace question, inverted measure range, >4 editions)
        assert (await client.post("/api/ai/assistant", json={"question": "   ", "editionIds": []})).status_code == 422
        assert (
            await client.post(
                "/api/ai/assistant",
                json={"question": "Explain", "editionIds": [], "measureStart": 6, "measureEnd": 2},
            )
        ).status_code == 422
        assert (
            await client.post(
                "/api/ai/assistant",
                json={"question": "Compare", "editionIds": ["a", "b", "c", "d", "e"]},
            )
        ).status_code == 422

        works = (await client.get("/api/works")).json()["works"]
        waltz = next(w for w in works if "Windmill Waltz" in w["title"])
        waltz_ed = waltz["editions"][0]["id"]

        # 1. Harmony question on Windmill Waltz returns exact Dm / Bb / Gm7 chords
        harm_res = await client.post(
            "/api/ai/assistant",
            json={
                "question": "Explain the chord progression bar-by-bar",
                "editionIds": [waltz_ed],
            },
        )
        assert harm_res.status_code == 200
        harm = harm_res.json()
        assert "Dm" in harm["answer"]
        assert len(harm["citedMeasures"]) >= 4
        assert harm["groundedSystemPrompt"] and harm["groundedUserPrompt"]

        # 2. Run a demo take, then verify AI Side Panel uses exact weakestSection startMeasure..endMeasure!
        demo_res = await client.post(
            "/api/practice/demo-take",
            json={"editionId": waltz_ed, "scenario": "blurred_pedal", "genreProfile": "pop_acg"},
        )
        assert demo_res.status_code == 200
        sess = demo_res.json()["session"]
        sess_id = sess["id"]
        weak = sess["report"]["weakestSection"]

        take_res = await client.post(
            "/api/ai/assistant",
            json={
                "question": "Break down my latest take & weakest section",
                "editionIds": [waltz_ed],
                "sessionId": sess_id,
            },
        )
        assert take_res.status_code == 200
        take_data = take_res.json()
        assert "Practice Take Breakdown" in take_data["answer"]
        assert "Take Report" in take_data["contextSummary"]
        if weak:
            assert f"m.{weak['startMeasure']}–{weak['endMeasure']}" in take_data["groundedUserPrompt"]
            assert any(
                a["kind"] == "set_loop"
                and a["measure"] == weak["startMeasure"]
                and a["endMeasure"] == weak["endMeasure"]
                for a in take_data["actions"]
            )

        # 3. Sheet Quality Judge reference
        jq_res = await client.post(
            "/api/ai/assistant",
            json={
                "question": "Judge this sheet's quality and missing markings",
                "editionIds": [waltz_ed],
                "includeQualityJudge": True,
            },
        )
        assert jq_res.status_code == 200
        jq_data = jq_res.json()
        assert "Sheet Quality Judge" in jq_data["answer"]
        assert "Sheet Judge" in jq_data["contextSummary"]
