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

    # Test WITHOUT time_signature_hint to verify genuine 3/4 meter detection + dual-hand separation
    draft = draft_score_from_audio(
        wav_bytes,
        "windmill_waltz.wav",
        title="Windmill Waltz Audio Draft",
        time_signature_hint=None,
    )
    assert draft.measures_drafted >= 6
    assert draft.notes_drafted >= 20
    assert draft.estimated_time_signature == "3/4"
    assert 95 <= draft.estimated_bpm <= 135
    assert draft.quality_report["axes"]["audioFidelity"] is not None
    assert draft.quality_report["axes"]["audioFidelity"] >= 55.0

    parsed = parse_score_bytes(draft.musicxml_bytes, "draft.musicxml")
    assert parsed.measure_count >= 6
    assert parsed.qa_score >= 70.0
    hands = {n.hand for n in parsed.notes}
    assert hands == {"right", "left"}


def test_audio_drafter_compound_durations_rubato_dp_and_pedal_brackets():
    import math
    import xml.etree.ElementTree as ET

    from services.mir_worker.audio_drafter import (
        _decompose_clean_durations,
        _expand_cross_bar_ties,
        _inject_musicxml_pedals,
    )

    # Compound duration decomposition honors 4/4 middle-of-bar clarity (Gould: half tied to dotted quarter)
    assert _decompose_clean_durations(2.5) == [2.0, 0.5]
    assert _decompose_clean_durations(3.5) == [2.0, 1.5]
    assert _decompose_clean_durations(1.75) == [1.5, 0.25]

    # Simultaneous tied chord keeps all voices intact across a barline
    chord_evs = [
        (1.0, 7.0, 62, 80.0),
        (1.0, 6.5, 65, 78.0),
        (1.0, 5.0, 69, 75.0),  # slightly shorter finger release inside same chord -> unified!
    ]
    expanded = _expand_cross_bar_ties(chord_evs, beats_per_bar=4, measure_count=2)
    bar1 = [e for e in expanded if e[0] < 4.0]
    bar2 = [e for e in expanded if e[0] >= 4.0]
    assert {e[2] for e in bar1} == {62, 65, 69}
    assert {e[2] for e in bar2} == {62, 65, 69}
    assert all(e[4] == "start" for e in bar1)
    assert all(e[4] == "stop" for e in bar2)

    # Rubato 4/4 performance tracks downbeats cleanly without drifting off barlines
    sc = parse_score_bytes(build_lyric_etude_musicxml(), "ref.musicxml")
    sec_per_q = 60.0 / sc.tempo_bpm
    rubato_notes = [
        PerformedNote(
            midi=n.midi,
            onset_sec=n.offset_quarters * sec_per_q + 0.2 + 0.14 * math.sin(n.offset_quarters * 0.45),
            offset_sec=(n.offset_quarters + n.duration_quarters) * sec_per_q
            + 0.15
            + 0.14 * math.sin(n.offset_quarters * 0.45),
            velocity=76.0,
        )
        for n in sc.notes
    ]
    audio, sr = synthesize_piano_audio(rubato_notes, pedals=[], sample_rate=22050)
    draft = draft_score_from_audio(audio_to_wav_bytes(audio, sr), "rubato_etude.wav", title="Rubato Etude")
    assert draft.estimated_time_signature == "4/4"
    assert 80 <= draft.estimated_bpm <= 108
    assert draft.quality_report["overallScore"] >= 85.0

    # Authentic MusicXML <pedal type="start|stop" line="yes" sign="yes"/> injection round-trips cleanly
    pedaled_xml = _inject_musicxml_pedals(
        draft.musicxml_bytes, [(0.0, 8.0), (8.0, 14.0), (14.0, 16.0)], beats_per_bar=4, measure_count=8
    )
    root = ET.fromstring(pedaled_xml)
    ped_tags = root.findall(".//direction-type/pedal")
    assert len(ped_tags) == 6
    parsed_ped = parse_score_bytes(pedaled_xml, "pedaled.musicxml")
    assert len(parsed_ped.pedal_marks) >= 3

    # Re-injection is idempotent: the supplied spans replace earlier pedal markings instead of stacking
    re_pedaled_xml = _inject_musicxml_pedals(pedaled_xml, [(0.0, 8.0)], beats_per_bar=4, measure_count=8)
    re_types = [el.attrib.get("type") for el in ET.fromstring(re_pedaled_xml).findall(".//direction-type/pedal")]
    assert re_types == ["start", "stop"]

    # Asymmetric tempo elasticity: 16th-note ornament (0.5 + 0.25 + 0.25 + 0.5) inside steady 4/4
    # must NOT cause DP beat compression into a spurious dotted-8th (0.75) + 16th (0.25) artifact.
    from services.mir_worker.audio_drafter import _quantize_notes_adaptive

    beat_s = 60.0 / 116.0
    orn_notes: list[PerformedNote] = []
    # 4 bars of steady 4/4 with an 8th + two 16ths ornament on beat 1.5 of bar 2 & bar 3
    for bar in range(4):
        b0 = bar * 4.0
        pattern = [
            (0.0, 0.5, 46, 85),
            (0.0, 0.5, 62, 82),
            (0.5, 0.25, 53, 72),
            (0.5, 0.25, 69, 86),
            (0.75, 0.25, 67, 78),
            (1.0, 0.5, 69, 84),
            (1.5, 0.5, 53, 70),
            (1.5, 0.5, 67, 78),
            (2.0, 0.5, 46, 82),
            (2.0, 0.5, 69, 82),
            (2.5, 0.5, 53, 72),
            (2.5, 0.5, 74, 86),
            (3.0, 0.5, 69, 80),
            (3.5, 0.5, 53, 70),
            (3.5, 0.5, 67, 76),
        ]
        for off_q, dur_q, mv, vel in pattern:
            t_on = (b0 + off_q) * beat_s + 0.5
            orn_notes.append(PerformedNote(midi=mv, onset_sec=t_on, offset_sec=t_on + dur_q * beat_s * 0.9, velocity=float(vel)))

    q_orn, _, _, _ = _quantize_notes_adaptive(orn_notes, 0.5, [(0.5, 116.0)], beats_per_bar=4)
    # Bar 2 beat 1.5 (q=4.5) and 1.75 (q=4.75) must stay exact, never warped to 4.75 + 5.0!
    bar2_rh_onsets = sorted({round(o, 2) for o, _, mv, _ in q_orn if 4.0 <= o < 8.0 and mv >= 60})
    assert bar2_rh_onsets[:5] == [4.0, 4.5, 4.75, 5.0, 5.5]

    # Biomechanical hand splitting: bass octaves ([D2+D3], [C2+C3]) stay in LH, and compact LH triads
    # ([D4+F4+A4]) stay intact in LH when RH is up in octave 5.
    from services.mir_worker.audio_drafter import _split_hands_continuity

    hand_test_evs = [
        (0.0, 0.5, 58, 80.0),  # Bb3 LH
        (0.0, 0.5, 74, 85.0),  # D5 RH
        (0.5, 0.5, 62, 70.0),  # D4 LH triad under A5 RH melody
        (0.5, 0.5, 65, 70.0),  # F4
        (0.5, 0.5, 69, 70.0),  # A4
        (0.5, 0.5, 81, 86.0),  # A5 RH
        (1.0, 0.5, 62, 70.0),  # D4
        (1.0, 0.5, 65, 70.0),  # F4
        (1.0, 0.5, 69, 70.0),  # A4 -> repeated compact triad must stay together in LH!
        (2.0, 1.0, 38, 85.0),  # D2
        (2.0, 1.0, 50, 82.0),  # D3 -> bass octave must stay together in LH!
        (3.0, 1.0, 36, 85.0),  # C2
        (3.0, 1.0, 48, 82.0),  # C3 -> bass octave must stay together in LH!
    ]
    rh_split, lh_split = _split_hands_continuity(hand_test_evs)
    assert sorted(mv for o, _, mv, _ in lh_split if o == 1.0) == [62, 65, 69]
    assert [mv for o, _, mv, _ in rh_split if o == 1.0] == []
    assert sorted(mv for o, _, mv, _ in lh_split if o == 2.0) == [38, 50]
    assert sorted(mv for o, _, mv, _ in lh_split if o == 3.0) == [36, 48]
    assert all(mv >= 60 for _, _, mv, _ in rh_split)

    # Relative-minor leading-tone enharmonic spelling: C# in F major/D minor, F# in Bb major/G minor
    assert _spell_pitch_for_key(61, key.Key("F")).name == "C#"
    assert _spell_pitch_for_key(61, key.Key("d")).name == "C#"
    assert _spell_pitch_for_key(66, key.Key("B-")).name == "F#"
    # Other chromatic tones in flat keys still spell as flats
    assert _spell_pitch_for_key(63, key.Key("F")).name == "E-"

    # Theoretical 7-accidental key simplification (e.g. C# major -> Db major, avoiding E#/B#)
    from services.mir_worker.audio_drafter import _estimate_key_signature
    from services.mir_worker.sheet_metadata import (
        NormalizedSheetMetadata,
        heuristic_clean_sheet_metadata,
    )

    db_notes = [
        PerformedNote(midi=mv, onset_sec=i * 0.4, offset_sec=i * 0.4 + 0.35, velocity=80.0)
        for i, mv in enumerate([61, 65, 68, 73, 70, 68, 66, 65, 63, 61, 68, 73])
    ]
    est_k = _estimate_key_signature(db_notes)
    assert abs(est_k.sharps) <= 6
    assert est_k.tonic.name != "C#"

    # Sheet metadata heuristic cleanup & standard credit formatting
    m1 = heuristic_clean_sheet_metadata("钢琴｜Merry Christmas Mr. Lawrence 圣诞快乐，劳伦斯先生", "BiBiPiano")
    assert m1.title == "Merry Christmas Mr. Lawrence"
    assert m1.credit_line == "arr. BiBiPiano"
    m2 = heuristic_clean_sheet_metadata("【钢琴独奏】Summer - 久石让 (Piano Cover 4K)", "Animenz")
    assert m2.title == "Summer"
    assert m2.credit_line == "久石让 · arr. Animenz"
    m3 = NormalizedSheetMetadata(title="Merry Christmas, Mr. Lawrence", composer="Ryuichi Sakamoto", arranger="BiBiPiano")
    assert m3.credit_line == "Ryuichi Sakamoto · arr. BiBiPiano"
    m4 = heuristic_clean_sheet_metadata(
        "世界上最著名的探戈：一步之遥 Por una Cabeza（闻香识女人、真实的谎言……插曲）", "BiBiPiano"
    )
    assert "插曲" not in m4.title
    assert "世界上最著名的探戈" not in m4.title

    # High-register two-hand splitting (e.g. treble-clef LH melody D4-F4-A4 under RH ostinato D5-F5 with no low bass)
    high_intro_evs = [
        (0.0, 1.0, 62, 74.0),  # D4 LH melody
        (0.0, 0.5, 74, 80.0),  # D5 RH ostinato
        (0.5, 0.5, 77, 78.0),  # F5 RH
        (1.0, 0.5, 74, 78.0),  # D5 RH
        (1.5, 0.5, 77, 78.0),  # F5 RH
        (2.0, 1.0, 65, 74.0),  # F4 LH melody
        (2.0, 0.5, 74, 80.0),  # D5 RH
        (2.5, 0.5, 77, 78.0),  # F5 RH
        (3.0, 1.0, 69, 74.0),  # A4 LH melody
        (3.0, 0.5, 74, 80.0),  # D5 RH
        (3.5, 0.5, 77, 78.0),  # F5 RH
    ]
    hi_rh, hi_lh = _split_hands_continuity(high_intro_evs)
    assert sorted({mv for _, _, mv, _ in hi_lh}) == [62, 65, 69]
    assert sorted({mv for _, _, mv, _ in hi_rh}) == [74, 77]

    # Parallel major/minor opening key disambiguation (opening G major -> thick G minor B-section)
    mod_notes: list[PerformedNote] = []
    t_cur = 0.0
    # 0..25s: crisp G major opening (balanced diatonic I - IV - V - I)
    for _ in range(6):
        for mv in [55, 59, 62, 60, 64, 67, 62, 66, 69, 71, 67, 74]:
            mod_notes.append(PerformedNote(midi=mv, onset_sec=t_cur, offset_sec=t_cur + 0.35, velocity=78.0))
            t_cur += 0.35
    # 25..75s: denser G minor B-section (i - iv - V - i)
    for _ in range(10):
        for mv in [55, 58, 62, 60, 63, 67, 62, 66, 69, 70, 67, 75]:
            mod_notes.append(PerformedNote(midi=mv, onset_sec=t_cur, offset_sec=t_cur + 0.45, velocity=86.0))
            t_cur += 0.35
    assert _estimate_key_signature(mod_notes).name == "G major"

    # Pedal injection strict non-overlap & whole-note barline extension (no nested starts or 1-beat stubs)
    single_note_bars_xml = b"""<?xml version="1.0" encoding="UTF-8"?>
<score-partwise version="3.1">
  <part-list><score-part id="LH"><part-name>LH</part-name></score-part></part-list>
  <part id="LH">
    <measure number="1">
      <attributes><divisions>4</divisions><time><beats>4</beats><beat-type>4</beat-type></time></attributes>
      <note><pitch><step>G</step><octave>5</octave></pitch><duration>16</duration><type>whole</type></note>
    </measure>
    <measure number="2">
      <note><pitch><step>G</step><octave>5</octave></pitch><duration>8</duration><type>half</type></note>
      <note><pitch><step>G</step><octave>5</octave></pitch><duration>8</duration><type>half</type></note>
    </measure>
    <measure number="3">
      <note><pitch><step>G</step><octave>5</octave></pitch><duration>16</duration><type>whole</type></note>
    </measure>
  </part>
</score-partwise>"""
    clean_ped_xml = _inject_musicxml_pedals(
        single_note_bars_xml, [(0.0, 6.0), (6.0, 12.0)], beats_per_bar=4, measure_count=3
    )
    ped_types = [
        el.attrib.get("type") for el in ET.fromstring(clean_ped_xml).findall(".//direction-type/pedal")
    ]
    assert ped_types == ["start", "stop", "start", "stop"]

    # Dynamic LH clef switching: high-register LH intro opens in Treble Clef (G) and switches to Bass (F)
    import services.mir_worker.audio_drafter as ad_mod
    from services.mir_worker.audio_drafter import _plan_lh_clefs

    clef_notes: list[PerformedNote] = []
    for bar in range(4):
        for beat in range(4):
            t_on = (bar * 4 + beat) * 0.5 + 0.2
            if bar < 2:
                clef_notes.append(PerformedNote(midi=69, onset_sec=t_on, offset_sec=t_on + 0.42, velocity=74.0))
                clef_notes.append(PerformedNote(midi=81, onset_sec=t_on, offset_sec=t_on + 0.42, velocity=82.0))
            else:
                clef_notes.append(PerformedNote(midi=45, onset_sec=t_on, offset_sec=t_on + 0.42, velocity=84.0))
                clef_notes.append(PerformedNote(midi=69, onset_sec=t_on, offset_sec=t_on + 0.42, velocity=82.0))
    orig_neural = ad_mod.transcribe_audio_neural
    ad_mod.transcribe_audio_neural = lambda _b, _f: (clef_notes, [], 8.5, "MockNeural")
    try:
        clef_draft = draft_score_from_audio(b"mock", "clef_switch.wav", title="Clef Test")
    finally:
        ad_mod.transcribe_audio_neural = orig_neural
    clef_root = ET.fromstring(clef_draft.musicxml_bytes)
    assert len(clef_root.findall("part")) == 1
    assert clef_root.findtext(".//attributes/staves") == "2"
    lh_clefs = [
        el.findtext("sign")
        for el in clef_root.findall(".//clef[@number='2']")
    ]
    assert lh_clefs[0] == "G"
    assert "F" in lh_clefs[1:]

    # Phrase-level LH clef planner NEVER switches clef mid-tie or for a brief D4-A4 chord
    tied_ballad_lh = [
        (0.0, 1.0, 50, 80.0, None),       # m.1 beat 0: D3
        (1.0, 3.0, 62, 74.0, "start"),    # m.1 beat 1: [D4+F4+A4] tied into m.2
        (1.0, 3.0, 65, 74.0, "start"),
        (1.0, 3.0, 69, 74.0, "start"),
        (4.0, 4.0, 62, 74.0, "stop"),     # m.2: tied continuation only!
        (4.0, 4.0, 65, 74.0, "stop"),
        (4.0, 4.0, 69, 74.0, "stop"),
        (8.0, 1.0, 48, 80.0, None),       # m.3 beat 0: C3
        (9.0, 3.0, 60, 74.0, None),       # m.3 beat 1: [C4+E4+G4]
    ]
    init_tr, sw = _plan_lh_clefs(tied_ballad_lh, beats_per_bar=4, measure_count=3)
    assert init_tr is False
    assert sw == {}

    # Sheet quality reviewer catches human sight-reading defects: mid-tie clef change, whiplash, nested pedals
    bad_engraving_xml = b"""<?xml version="1.0" encoding="UTF-8"?>
<score-partwise version="3.1">
  <part-list><score-part id="LH"><part-name>LH</part-name></score-part></part-list>
  <part id="LH">
    <measure number="1">
      <attributes>
        <divisions>4</divisions>
        <time><beats>4</beats><beat-type>4</beat-type></time>
        <clef><sign>F</sign><line>4</line></clef>
      </attributes>
      <direction placement="below"><direction-type><pedal type="start" line="yes" sign="yes"/></direction-type></direction>
      <note><pitch><step>D</step><octave>3</octave></pitch><duration>4</duration><type>quarter</type></note>
      <note><pitch><step>A</step><octave>4</octave></pitch><duration>12</duration><tie type="start"/><type>half</type><dot/></note>
    </measure>
    <measure number="2">
      <attributes><clef><sign>G</sign><line>2</line></clef></attributes>
      <direction placement="below"><direction-type><pedal type="start" line="yes" sign="yes"/></direction-type></direction>
      <note><pitch><step>A</step><octave>4</octave></pitch><duration>16</duration><tie type="stop"/><type>whole</type></note>
    </measure>
    <measure number="3">
      <attributes><clef><sign>F</sign><line>4</line></clef></attributes>
      <note><pitch><step>C</step><octave>3</octave></pitch><duration>16</duration><type>whole</type></note>
      <direction placement="below"><direction-type><pedal type="stop" line="yes"/></direction-type></direction>
    </measure>
  </part>
</score-partwise>"""
    parsed_bad = parse_score_bytes(bad_engraving_xml, "bad_clef.musicxml")
    bad_codes = {iss.code for iss in parsed_bad.qa_issues}
    assert "MID_TIE_CLEF_CHANGE" in bad_codes
    assert "EXCESSIVE_CLEF_SWITCHING" in bad_codes
    assert "MALFORMED_PEDAL_MARKING" in bad_codes
    q_bad = judge_sheet_quality(parsed_bad)
    assert q_bad["axes"]["engravingCleanliness"] <= 82.0
    assert any("sight-reading" in rec.lower() for rec in q_bad["recommendations"])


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


def test_concert_engraving_standards() -> None:
    """Verify Elaine Gould / Henle concert-edition engraving rules in audio_drafter."""
    import xml.etree.ElementTree as ET

    import services.mir_worker.audio_drafter as ad_mod
    from services.mir_worker.audio_drafter import (
        _decompose_clean_durations,
        _plan_bar_dynamics,
        _plan_rh_ottava,
        draft_score_from_audio,
    )
    from services.mir_worker.models import PerformedNote
    from services.mir_worker.score_parser import parse_score_bytes

    # 1. 4/4 middle-of-bar visibility & 3/4 rest grouping (Gould pp. 154-166)
    assert _decompose_clean_durations(2.0, cursor=1.0, beats_per_bar=4, is_rest=True) == [1.0, 1.0]
    assert _decompose_clean_durations(3.0, cursor=0.0, beats_per_bar=4, is_rest=True) == [2.0, 1.0]
    assert _decompose_clean_durations(4.0, cursor=0.0, beats_per_bar=4, is_rest=True) == [4.0]
    assert _decompose_clean_durations(1.0, cursor=1.5, beats_per_bar=4, is_rest=False) == [0.5, 0.5]
    assert _decompose_clean_durations(2.0, cursor=1.0, beats_per_bar=4, is_rest=False) == [2.0]
    assert _decompose_clean_durations(3.0, cursor=0.0, beats_per_bar=4, is_rest=False) == [3.0]
    assert _decompose_clean_durations(2.0, cursor=1.0, beats_per_bar=3, is_rest=True) == [1.0, 1.0]

    # 2. Phrase-level dynamic restraint eliminates bar-by-bar mp/p/mp chatter
    chattering_vels = {
        1: [0.40],  # mp
        2: [0.28],  # p  (1-bar blip -> suppressed)
        3: [0.42],  # mp
        4: [0.26],  # p  (1-bar blip -> suppressed)
        5: [0.44],  # mp
        6: [0.82],  # f  (>=2 level jump after >=2 bars -> emitted!)
        7: [0.84],  # f
    }
    planned_dyns = _plan_bar_dynamics(chattering_vels, measure_count=7)
    assert list(planned_dyns.keys()) == [1, 6]
    assert planned_dyns[6] in ("f", "ff")

    # 3. Phrase-level RH 8va planner activates for sustained 4+ ledger-line treble passages without breaking ties
    high_rh_events = [
        (0.0, 1.0, 72, 78.0, None),   # m.1 C5 (normal register)
        (4.0, 2.0, 88, 80.0, None),   # m.2 E6
        (6.0, 2.0, 91, 82.0, None),   # m.2 G6 (4 ledger lines)
        (8.0, 4.0, 96, 84.0, None),   # m.3 C7 (6 ledger lines)
        (12.0, 4.0, 67, 74.0, None),  # m.4 G4 (back to normal)
    ]
    assert _plan_rh_ottava(high_rh_events, beats_per_bar=4, measure_count=4) == [(2, 3)]

    # 4. End-to-end MusicXML: light-heavy final barline, below-staff dynamics, 8va preserves sounding MIDI pitch
    notes: list[PerformedNote] = []
    # 4 bars of 4/4 at 120 BPM (0.5s per quarter); bars 3-4 sit in 8va range (E6..C7)
    for m_idx in range(4):
        for step in range(8):
            t_on = (m_idx * 4.0 + step * 0.5) * 0.5 + 0.1
            rh_p = (91 + (step % 3) * 2) if m_idx >= 2 else (67 + (step % 4))
            lh_p = 48 if step % 4 == 0 else 55
            notes.append(PerformedNote(midi=rh_p, onset_sec=t_on, offset_sec=t_on + 0.22, velocity=78.0))
            if step % 2 == 0:
                notes.append(PerformedNote(midi=lh_p, onset_sec=t_on, offset_sec=t_on + 0.45, velocity=72.0))

    orig_neural = ad_mod.transcribe_audio_neural
    ad_mod.transcribe_audio_neural = lambda _b, _f: (notes, [], 8.4, "MockNeural")
    try:
        draft = draft_score_from_audio(b"mock", "engraving_std.wav", title="Engraving Standard")
    finally:
        ad_mod.transcribe_audio_neural = orig_neural

    root = ET.fromstring(draft.musicxml_bytes)
    measures = root.findall(".//part/measure")
    assert measures[-1].findtext(".//barline/bar-style") == "light-heavy"
    dyn_dirs = [d for d in root.findall(".//direction") if d.find(".//dynamics") is not None]
    assert dyn_dirs and all(d.attrib.get("placement") == "below" for d in dyn_dirs)
    shifts = root.findall(".//direction-type/octave-shift")
    assert [s.attrib.get("type") for s in shifts] == ["down", "stop"]

    # Sounding MIDI pitches under 8va remain exact (no octave shift bug during playback/scoring)
    parsed = parse_score_bytes(draft.musicxml_bytes, "engraving_std.musicxml")
    assert max(n.midi for n in parsed.notes) >= 95

    # 5. Acoustic silence hallucination filter & trailing pedal-decay bar cap
    import numpy as np

    from services.mir_worker.audio_drafter import _trim_trailing_pedal_decay
    from services.mir_worker.neural_transcriber import _filter_silence_hallucinations

    sr = 16000
    t_arr = np.linspace(0.0, 4.0, 4 * sr, endpoint=False, dtype=np.float32)
    sig = np.zeros_like(t_arr)
    # Loud body (0..1.5s) setting p95 RMS ~ 0.14
    sig[: int(1.5 * sr)] = 0.20 * np.sin(2.0 * np.pi * 440.0 * t_arr[: int(1.5 * sr)])
    # Real quiet ppp final bell C7 (2093 Hz) at t=2.0s (~ -30 dB below body, sharp attack)
    i_bell = int(2.0 * sr)
    sig[i_bell : i_bell + int(0.4 * sr)] = 0.006 * np.sin(
        2.0 * np.pi * 2093.0 * t_arr[: int(0.4 * sr)]
    )
    # Ultra-quiet smooth room floor (< -50 dB) from 2.6..4.0s (no struck key!)
    sig[int(2.6 * sr) :] = 0.0002 * np.sin(2.0 * np.pi * 293.0 * t_arr[int(2.6 * sr) :])

    cand_notes = [
        PerformedNote(midi=69, onset_sec=0.2, offset_sec=1.0, velocity=85.0),
        PerformedNote(midi=96, onset_sec=2.0, offset_sec=2.1, velocity=55.0),  # real C7 bell
        PerformedNote(midi=91, onset_sec=2.9, offset_sec=2.96, velocity=42.0),  # ghost G6 in silence
        PerformedNote(midi=91, onset_sec=3.3, offset_sec=3.36, velocity=36.0),  # ghost G6 in silence
    ]
    cleaned = _filter_silence_hallucinations(cand_notes, sig, sr)
    assert [n.midi for n in cleaned] == [69, 96]

    # Final pedal decay ringing 8 beats past beat 1 of bar 2 caps cleanly at bar 2 (no phantom bars 3-4)
    trimmed_q, bar_cnt = _trim_trailing_pedal_decay(
        [(0.0, 4.0, 60, 75.0), (4.0, 8.0, 96, 60.0)], beats_per_bar=4
    )
    assert bar_cnt == 2
    assert trimmed_q[-1][1] == 4.0

    # 6. Gould furthest-from-middle-line stem direction rule on beamed groups
    from music21 import clef as m21_clef
    from music21 import note as m21_note
    from music21 import stream as m21_stream

    from services.mir_worker.audio_drafter import (
        _apply_gould_stem_directions,
        _configure_concert_time_signature,
    )

    p_tr = m21_stream.Part()
    p_tr.append(m21_clef.TrebleClef())
    m_tr = m21_stream.Measure(number=1)
    m_tr.append(_configure_concert_time_signature("4/4"))
    for nm, dur in [("B4", 0.25), ("A4", 0.25), ("E5", 0.5), ("C#5", 0.25), ("B4", 0.25), ("A4", 0.5)]:
        m_tr.append(m21_note.Note(nm, quarterLength=dur))
    m_tr.append(m21_note.Rest(quarterLength=2.0))
    p_tr.append(m_tr)
    p_tr.makeBeams(inPlace=True, setStemDirections=False)
    _apply_gould_stem_directions(p_tr, initial_is_treble=True)
    # E5 is +3 steps above B4 vs A4 -1 step below -> entire beamed group must go DOWN
    assert all(n.stemDirection == "down" for n in m_tr.notes)

    # 7. No dotted rests in simple 4/4 meter, and 8va never extends over a bar dropping below C5 (72)
    assert _decompose_clean_durations(1.5, cursor=0.0, beats_per_bar=4, is_rest=True) == [1.0, 0.5]
    assert _decompose_clean_durations(0.75, cursor=1.0, beats_per_bar=4, is_rest=True) == [0.5, 0.25]
    plunging_rh = [
        (0.0, 2.0, 88, 80.0, None),       # m.1 E6
        (2.0, 2.0, 91, 82.0, "start"),    # m.1 G6 tied into m.2
        (4.0, 1.0, 91, 82.0, "stop"),     # m.2 beat 0 tied release G6
        (5.0, 3.0, 53, 74.0, None),       # m.2 plunges to F3 (< C5)!
    ]
    assert _plan_rh_ottava(plunging_rh, beats_per_bar=4, measure_count=2) == []

    # 8. Pickup / anacrusis alignment, exposition key disambiguation, LH treble clef >= G3, and YouTube metadata
    from services.mir_worker.audio_drafter import _estimate_key_signature, _plan_lh_clefs
    from services.mir_worker.sheet_metadata import heuristic_clean_sheet_metadata

    # High-register LH chord progression ([G3, B3, D4, F#4]) opens cleanly in Treble Clef
    high_lh_chords = [
        (0.0, 2.0, 55, 72.0, None),
        (0.0, 2.0, 59, 72.0, None),
        (0.0, 2.0, 62, 72.0, None),
        (0.0, 2.0, 66, 72.0, None),
        (4.0, 2.0, 57, 72.0, None),
        (4.0, 2.0, 60, 72.0, None),
        (4.0, 2.0, 64, 72.0, None),
        (4.0, 2.0, 67, 72.0, None),
    ]
    lh_init_tr, _ = _plan_lh_clefs(high_lh_chords, beats_per_bar=4, measure_count=2)
    assert lh_init_tr is True

    # Modulating piece (pure C minor opening -> C major / D minor second half) preserves opening C minor key
    mod_cm: list[PerformedNote] = []
    tc = 0.0
    for _ in range(5):
        for mv in [48, 55, 60, 63, 67, 68, 70, 67, 65, 63, 62, 60]:
            mod_cm.append(PerformedNote(midi=mv, onset_sec=tc, offset_sec=tc + 0.4, velocity=76.0))
            tc += 0.45
    for _ in range(5):
        for mv in [50, 57, 62, 65, 69, 67, 64, 60, 62, 65, 69, 62]:
            mod_cm.append(PerformedNote(midi=mv, onset_sec=tc, offset_sec=tc + 0.4, velocity=76.0))
            tc += 0.45
    assert _estimate_key_signature(mod_cm).name == "C minor"

    # Standard YouTube "Artist - Song | Jazz Piano Cover + Sheet" parses song title and artist cleanly
    yt_meta = heuristic_clean_sheet_metadata(
        "Artist Name - Autumn Song | Jazz Piano Cover + Sheet",
        channel="Solo Pianist",
        platform="youtube",
    )
    assert yt_meta.title == "Autumn Song"
    assert yt_meta.composer == "Artist Name"
    assert yt_meta.credit_line == "Artist Name · arr. Solo Pianist"

    yt_quoted = heuristic_clean_sheet_metadata(
        "'Evening Star' Version 2.0 OST | Piano + Sheet",
        channel="Solo Pianist",
        platform="youtube",
    )
    assert yt_quoted.title == "Evening Star"

    # 9. Visual Round-2/3 engraving refinements (3+3+2 tresillo, LH treble hysteresis,
    #    cold-start & mid-register hand splitting, calibrated quiet dynamics, tempo/8va collision guard)
    from services.mir_worker.audio_drafter import _split_hands_continuity

    # 3+3+2 bossa/tresillo middle dotted quarter (1.5..3.0) stays intact as [1.5] for notes,
    # while rests and arbitrary crossings still split cleanly across beat 2.0.
    assert _decompose_clean_durations(1.5, cursor=1.5, beats_per_bar=4, is_rest=False) == [1.5]
    assert _decompose_clean_durations(1.5, cursor=1.5, beats_per_bar=4, is_rest=True) == [0.5, 1.0]

    # LH Treble Clef stays across G3/B3/D4/F#4 and suppresses 1-bar Treble->Bass->Treble dips (>= D3)
    hysteresis_lh = [
        (0.0, 2.0, 57, 70.0, None), (0.0, 2.0, 60, 70.0, None), (0.0, 2.0, 64, 70.0, None), (0.0, 2.0, 67, 70.0, None),
        (4.0, 2.0, 55, 70.0, None), (4.0, 2.0, 59, 70.0, None), (4.0, 2.0, 62, 70.0, None), (4.0, 2.0, 66, 70.0, None),
        (8.0, 2.0, 52, 70.0, None), (8.0, 2.0, 57, 70.0, None), (8.0, 2.0, 60, 70.0, None), (8.0, 2.0, 64, 70.0, None),
        (12.0, 2.0, 57, 70.0, None), (12.0, 2.0, 60, 70.0, None), (12.0, 2.0, 64, 70.0, None), (12.0, 2.0, 67, 70.0, None),
    ]
    lh_tr_h, lh_sw_h = _plan_lh_clefs(hysteresis_lh, beats_per_bar=4, measure_count=4)
    assert lh_tr_h is True
    assert lh_sw_h == {}

    # Cold-start high-register octave chord [G4, B4, D5, G5] splits cleanly into LH=[G4,B4,D5] + RH=[G5]
    high_open = [
        (0.0, 1.0, 67, 68.0), (0.0, 1.0, 71, 68.0), (0.0, 1.0, 74, 68.0), (0.0, 1.0, 79, 74.0),
        (0.5, 0.5, 86, 76.0),
        (1.0, 1.0, 67, 66.0), (1.0, 1.0, 71, 66.0), (1.0, 1.0, 74, 66.0), (1.0, 1.0, 86, 75.0),
    ]
    rh_open, lh_open = _split_hands_continuity(high_open)
    assert sorted(ev[2] for ev in lh_open if ev[0] == 0.0) == [67, 71, 74]
    assert sorted(ev[2] for ev in rh_open if ev[0] == 0.0) == [79]

    # Mid-register bass+melody [Ab3, Eb4, G4] splits into LH=[Ab3] + RH=[Eb4, G4] instead of leaving RH empty
    mid_bm = [
        (0.0, 1.0, 67, 65.0), (1.0, 1.0, 63, 62.0),  # solo intro stays entirely in RH
        (4.0, 1.0, 56, 66.0), (4.0, 1.0, 63, 68.0), (4.0, 1.0, 67, 70.0),
    ]
    rh_bm, lh_bm = _split_hands_continuity(mid_bm)
    assert [ev[2] for ev in lh_bm if ev[0] < 4.0] == []
    assert sorted(ev[2] for ev in lh_bm if ev[0] == 4.0) == [56]
    assert sorted(ev[2] for ev in rh_bm if ev[0] == 4.0) == [63, 67]

    # Quiet recording (vel 25..76, m.1 vel ~58) never inflates opening dynamic to 'f' or 'ff'
    quiet_notes = [
        PerformedNote(midi=67 if i % 2 == 0 else 72, onset_sec=i * 0.5 + 0.1, offset_sec=i * 0.5 + 0.5, velocity=58.0 if i < 8 else (25.0 + (i % 5) * 12.0))
        for i in range(24)
    ]
    orig_neural2 = ad_mod.transcribe_audio_neural
    ad_mod.transcribe_audio_neural = lambda _b, _f: (quiet_notes, [], 13.0, "MockNeural")
    try:
        q_draft = draft_score_from_audio(b"mock", "quiet_piece.wav", title="Quiet Piece")
    finally:
        ad_mod.transcribe_audio_neural = orig_neural2
    q_root = ET.fromstring(q_draft.musicxml_bytes)
    q_m1_dyns = [d.tag for d in q_root.findall(".//measure[@number='1']//dynamics/*")]
    assert q_m1_dyns and q_m1_dyns[0] in ("p", "mp", "mf")
