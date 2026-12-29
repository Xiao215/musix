from __future__ import annotations

import pytest

from services.mir_worker.aligner import align_performance_to_score
from services.mir_worker.audio_transcriber import (
    parse_live_midi_events,
    transcribe_audio_array,
    transcribe_audio_bytes,
)
from services.mir_worker.grader import grade_performance
from services.mir_worker.models import PerformedNote, PerformedPedal
from services.mir_worker.sample_scores import (
    build_lyric_etude_musicxml,
    build_nocturne_study_musicxml,
    build_pop_acg_ballad_musicxml,
)
from services.mir_worker.score_parser import parse_score_bytes
from services.mir_worker.synth_test_utils import (
    apply_acoustic_degradation,
    audio_to_wav_bytes,
    synthesize_piano_audio,
)


def _score_to_performed_notes(
    score,
    bpm: float | None = None,
    flat_velocity: float | None = None,
    wrong_note_indices: dict[int, int] | None = None,
    measure_range: tuple[int, int] | None = None,
    pause_after_measure: int | None = None,
    pause_sec: float = 2.5,
) -> list[PerformedNote]:
    bpm = bpm or score.tempo_bpm
    sec_per_q = 60.0 / bpm
    wrong_note_indices = wrong_note_indices or {}
    out: list[PerformedNote] = []

    selected = [
        n
        for n in score.notes
        if measure_range is None or (measure_range[0] <= n.measure <= measure_range[1])
    ]
    if not selected:
        return []
    base_q = selected[0].offset_quarters

    for n in selected:
        onset = (n.offset_quarters - base_q) * sec_per_q + 0.15
        if pause_after_measure is not None and n.measure > pause_after_measure:
            onset += pause_sec
        dur = n.duration_quarters * sec_per_q * (0.4 if "staccato" in n.articulations else 0.92)
        midi = wrong_note_indices.get(n.index, n.midi)
        if flat_velocity is not None:
            vel = flat_velocity
        else:
            # Expressive velocity respecting score dynamics + melody voicing
            base_v = 34.0 + n.expected_velocity_norm * 72.0
            if n.measure in (3, 4):  # crescendo slope
                base_v += (n.offset_quarters - 8.0) * 3.5
            if n.is_melody:
                base_v += 10.0
            vel = max(20.0, min(120.0, base_v))
        out.append(PerformedNote(midi=midi, onset_sec=onset, offset_sec=onset + dur, velocity=vel))
    return out


def test_score_parser_extracts_dynamics_pedals_harmony_and_static_qa():
    xml_bytes = build_lyric_etude_musicxml()
    parsed = parse_score_bytes(xml_bytes, "lyric_etude.musicxml")
    assert parsed.title == "Lyric Etude in C Major"
    assert parsed.measure_count == 8
    assert parsed.tempo_bpm == 92.0
    assert len(parsed.dynamics) >= 4
    assert len(parsed.pedal_marks) >= 6
    assert any(m.is_harmony_change for m in parsed.measures)
    assert parsed.qa_score >= 90.0
    assert len(parsed.pitch_contour_hash) == 16


def test_static_qa_detects_missing_annotations_on_bare_pop_arrangement():
    xml_bytes = build_pop_acg_ballad_musicxml()
    parsed = parse_score_bytes(xml_bytes, "starlight.musicxml")
    assert parsed.measure_count == 8
    codes = {iss.code for iss in parsed.qa_issues}
    assert "MISSING_PEDAL_MARKINGS" in codes


def test_expressive_vs_flat_dynamics_grading():
    score = parse_score_bytes(build_lyric_etude_musicxml(), "etude.musicxml")

    # Expressive take honoring p -> cresc. -> f
    expressive_notes = _score_to_performed_notes(score)
    align_exp = align_performance_to_score(score, expressive_notes)
    report_exp = grade_performance(
        "s-exp", "ed-1", score, align_exp, expressive_notes, [], 22.0, "classical", "midi_live"
    )

    # Flat mechanical take (all vel=64)
    flat_notes = _score_to_performed_notes(score, flat_velocity=64.0)
    align_flat = align_performance_to_score(score, flat_notes)
    report_flat = grade_performance(
        "s-flat", "ed-1", score, align_flat, flat_notes, [], 22.0, "classical", "midi_live"
    )

    assert report_exp["scores"]["dynamics"] >= 82.0
    assert report_flat["scores"]["dynamics"] < 60.0
    assert report_exp["scores"]["dynamics"] - report_flat["scores"]["dynamics"] >= 25.0
    assert any(iss["category"] == "dynamics" for iss in report_flat["issues"])


def test_sustain_pedal_blur_vs_syncopated_clean_vs_dry_gap():
    score = parse_score_bytes(build_lyric_etude_musicxml(), "etude.musicxml")
    notes = _score_to_performed_notes(score)
    alignment = align_performance_to_score(score, notes)

    # Case A: Blurred pedal held straight across harmony changes
    blurred_pedals = [PerformedPedal(onset_sec=0.1, offset_sec=18.0, depth=1.0)]
    rep_blur = grade_performance(
        "s-blur", "ed-1", score, alignment, notes, blurred_pedals, 22.0, "classical", "midi_live"
    )
    assert rep_blur["pedalStats"]["blurEvents"] >= 3
    assert any("blur" in iss["title"].lower() for iss in rep_blur["issues"])

    # Case B: Clean syncopated pedaling lifting right after each measure's downbeat
    sync_pedals = []
    for m_num in range(1, 8):
        t_start, t_end = alignment.measure_time_bounds[m_num]
        next_start = alignment.measure_time_bounds.get(m_num + 1, (t_end, t_end))[0]
        sync_pedals.append(PerformedPedal(onset_sec=t_start + 0.09, offset_sec=next_start + 0.06))
    rep_sync = grade_performance(
        "s-sync", "ed-1", score, alignment, notes, sync_pedals, 22.0, "classical", "midi_live"
    )
    assert rep_sync["pedalStats"]["blurEvents"] == 0
    assert rep_sync["pedalStats"]["syncopatedCleanEvents"] >= 4
    assert rep_sync["scores"]["pedal"] > rep_blur["scores"]["pedal"] + 25.0

    # Case C: Completely dry (no pedal on Ped. passages)
    rep_dry = grade_performance(
        "s-dry", "ed-1", score, alignment, notes, [], 22.0, "classical", "midi_live"
    )
    assert rep_dry["pedalStats"]["dryGapEvents"] >= 4
    assert rep_dry["scores"]["pedal"] < rep_sync["scores"]["pedal"] - 25.0


def test_partial_piece_and_mid_take_pause_alignment_resilience():
    score = parse_score_bytes(build_nocturne_study_musicxml(), "nocturne.musicxml")

    # Player only practices measures 4..7 and pauses 2.5s after measure 5
    partial_notes = _score_to_performed_notes(
        score, measure_range=(4, 7), pause_after_measure=5, pause_sec=2.5
    )
    alignment = align_performance_to_score(score, partial_notes)
    assert alignment.aligned_measure_start == 4
    assert alignment.aligned_measure_end == 7
    assert len(alignment.missed_notes) == 0


def test_wrong_note_detection_and_pinpoint_measure_reporting():
    score = parse_score_bytes(build_lyric_etude_musicxml(), "etude.musicxml")
    target_note = next(n for n in score.notes if n.measure == 5 and n.is_melody)
    notes = _score_to_performed_notes(score, wrong_note_indices={target_note.index: target_note.midi + 1})
    alignment = align_performance_to_score(score, notes)
    report = grade_performance("s-wrong", "ed-1", score, alignment, notes, [], 22.0)

    assert len(alignment.wrong_notes) >= 1
    assert any(iss["category"] == "pitch" and iss["measure"] == 5 for iss in report["issues"])


@pytest.mark.parametrize(
    "profile",
    ["quiet_phone", "budget_android_mic", "reverberant_room", "noisy_living_room"],
)
def test_acoustic_device_invariance_across_microphones(profile):
    """Core Musix invariant: microphone quality & -18dB gain shift must NOT skew musical scores."""
    score = parse_score_bytes(build_lyric_etude_musicxml(), "etude.musicxml")
    perf_notes = _score_to_performed_notes(score)
    # Synthesize with realistic per-measure syncopated pedaling
    sec_per_m = (60.0 / score.tempo_bpm) * 4.0
    pedals = [
        PerformedPedal(onset_sec=0.18 + m * sec_per_m, offset_sec=0.14 + (m + 1) * sec_per_m)
        for m in range(7)
    ]
    clean_audio, sr = synthesize_piano_audio(perf_notes, pedals=pedals, sample_rate=22050)
    degraded_audio = apply_acoustic_degradation(clean_audio, sr, profile)

    notes_clean, pedals_clean, dur_clean = transcribe_audio_array(clean_audio, sr)
    notes_deg, pedals_deg, dur_deg = transcribe_audio_bytes(audio_to_wav_bytes(degraded_audio, sr))

    align_clean = align_performance_to_score(score, notes_clean)
    align_deg = align_performance_to_score(score, notes_deg)

    rep_clean = grade_performance(
        "s-c", "ed-1", score, align_clean, notes_clean, pedals_clean, dur_clean
    )
    rep_deg = grade_performance(
        "s-d", "ed-1", score, align_deg, notes_deg, pedals_deg, dur_deg
    )

    assert rep_clean["scores"]["pitch"] >= 80.0
    assert rep_deg["scores"]["pitch"] >= 75.0
    assert abs(rep_clean["scores"]["dynamics"] - rep_deg["scores"]["dynamics"]) <= 12.0
    assert abs(rep_clean["scores"]["voicing"] - rep_deg["scores"]["voicing"]) <= 12.0
    assert abs(rep_clean["scores"]["overall"] - rep_deg["scores"]["overall"]) <= 10.0
    assert rep_deg["dynamicsStats"]["deviceInvariantNormalized"] is True


def test_acoustic_audio_sustain_pedal_blur_vs_dry_end_to_end():
    """End-to-end WAV test verifying real acoustic sustain pedal detection (zero ground-truth fallback)."""
    score = parse_score_bytes(build_lyric_etude_musicxml(), "etude.musicxml")
    perf_notes = _score_to_performed_notes(score)

    # Synthesize blurred pedal WAV (held down continuously across all harmony changes)
    blur_pedals = [PerformedPedal(onset_sec=0.1, offset_sec=20.0, depth=1.0)]
    wav_blur = audio_to_wav_bytes(*synthesize_piano_audio(perf_notes, pedals=blur_pedals))
    notes_b, pedals_b, dur_b = transcribe_audio_bytes(wav_blur, "blur.wav")
    rep_blur = grade_performance(
        "s-ab", "ed-1", score, align_performance_to_score(score, notes_b), notes_b, pedals_b, dur_b
    )

    # Synthesize dry staccato-release WAV (no pedal)
    dry_notes = [
        PerformedNote(
            midi=n.midi,
            onset_sec=n.onset_sec,
            offset_sec=n.onset_sec + min(0.32, (n.offset_sec - n.onset_sec) * 0.55),
            velocity=n.velocity,
        )
        for n in perf_notes
    ]
    wav_dry = audio_to_wav_bytes(*synthesize_piano_audio(dry_notes, pedals=[]))
    notes_d, pedals_d, dur_d = transcribe_audio_bytes(wav_dry, "dry.wav")
    rep_dry = grade_performance(
        "s-ad", "ed-1", score, align_performance_to_score(score, notes_d), notes_d, pedals_d, dur_d
    )

    assert rep_blur["pedalStats"]["detectedEvents"] >= 1
    assert rep_blur["pedalStats"]["blurEvents"] >= 2
    assert rep_dry["pedalStats"]["blurEvents"] == 0
    assert rep_dry["pedalStats"]["dryGapEvents"] >= 3


def test_paused_practice_does_not_collapse_rhythm_stability():
    score = parse_score_bytes(build_nocturne_study_musicxml(), "nocturne.musicxml")
    paused_notes = _score_to_performed_notes(score, pause_after_measure=4, pause_sec=2.4)
    alignment = align_performance_to_score(score, paused_notes)
    report = grade_performance("s-pause", "ed-1", score, alignment, paused_notes, [], 28.0)
    # Robust MAD rhythm stability should remain high despite one isolated practice pause
    assert report["tempoStats"]["stabilityPct"] >= 82.0


def test_standard_musicxml_pedal_tags_parsed():
    xml = b"""<?xml version="1.0" encoding="UTF-8"?>
<score-partwise version="3.1">
  <part-list><score-part id="P1"><part-name>Piano</part-name></score-part></part-list>
  <part id="P1">
    <measure number="1">
      <attributes><divisions>1</divisions><time><beats>4</beats><beat-type>4</beat-type></time></attributes>
      <direction><direction-type><pedal type="start"/></direction-type></direction>
      <note><pitch><step>C</step><octave>4</octave></pitch><duration>4</duration><type>whole</type><staff>1</staff></note>
      <direction><direction-type><pedal type="stop"/></direction-type></direction>
    </measure>
  </part>
</score-partwise>"""
    parsed = parse_score_bytes(xml, "pedal_tag.musicxml")
    assert len(parsed.pedal_marks) >= 1
    assert parsed.measures[0].pedal_expected is True


def test_live_webmidi_event_parser():
    events = [
        {"type": "pedal", "value": 127, "timeSec": 0.1},
        {"type": "note_on", "midi": 60, "velocity": 82, "timeSec": 0.2},
        {"type": "note_off", "midi": 60, "velocity": 0, "timeSec": 0.8},
        {"type": "pedal", "value": 0, "timeSec": 1.0},
    ]
    notes, pedals, dur = parse_live_midi_events(events)
    assert len(notes) == 1
    assert notes[0].midi == 60
    assert len(pedals) == 1
    assert dur == pytest.approx(1.0)
