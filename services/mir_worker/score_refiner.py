from __future__ import annotations

import copy
import re
import statistics
from collections import defaultdict
from dataclasses import dataclass

from music21 import chord, converter, dynamics, expressions, key, note, pitch, stream, tempo
from music21.musicxml import m21ToXml

from .aligner import align_performance_to_score
from .models import ParsedScore, PerformedNote, PerformedPedal

DYNAMIC_MARK_LEVELS: list[tuple[float, str]] = [
    (0.18, "pp"),
    (0.34, "p"),
    (0.50, "mp"),
    (0.66, "mf"),
    (0.82, "f"),
    (1.01, "ff"),
]

DYNAMIC_TO_NORM: dict[str, float] = {
    "ppp": 0.10,
    "pp": 0.18,
    "p": 0.30,
    "mp": 0.45,
    "mf": 0.60,
    "f": 0.78,
    "ff": 0.90,
    "fff": 0.97,
}

FLAT_KEY_SIGNATURES = {
    "f major",
    "d minor",
    "b- major",
    "bb major",
    "g minor",
    "e- major",
    "eb major",
    "c minor",
    "a- major",
    "ab major",
    "f minor",
    "d- major",
    "db major",
    "b- minor",
    "bb minor",
    "g- major",
    "gb major",
    "e- minor",
    "eb minor",
    "c- major",
    "cb major",
}


def _key_prefers_flats(key_sig: str) -> bool:
    """Accurately detect flat keys from music21 strings like 'D minor', 'B- major', 'F major', or 'Bb'."""
    norm = key_sig.strip().lower()
    if not norm:
        return False
    if "#" in norm:
        return False
    if norm in FLAT_KEY_SIGNATURES:
        return True
    if "-" in norm or re.search(r"^[a-g]b\b", norm):
        return True
    return norm in ("f", "d", "g", "c", "bb", "eb", "ab", "db", "gb") and key_sig.strip() in (
        "F",
        "d",
        "g",
        "c",
        "f",
        "Bb",
        "Eb",
        "Ab",
        "Db",
        "Gb",
    )


def _midi_to_pitch_name(midi_val: int, key_sig: str = "C") -> str:
    """Spell a MIDI note cleanly respecting flat vs sharp key signatures."""
    use_flats = _key_prefers_flats(key_sig)
    sharp_names = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"]
    flat_names = ["C", "Db", "D", "Eb", "E", "F", "Gb", "G", "Ab", "A", "Bb", "B"]
    octave = (midi_val // 12) - 1
    names = flat_names if use_flats else sharp_names
    return f"{names[midi_val % 12]}{octave}"


def _normalize_velocity(vel: float, vel_lo: float, vel_hi: float) -> float:
    """Device-invariant relative velocity in [0, 1] without collapsing flat dynamics to pp (0.0)."""
    raw_span = vel_hi - vel_lo
    if raw_span < 12.0:
        # Low-variance take: anchor gently to MIDI/energy scale centered around mp/mf instead of 0.0 (pp)
        return max(0.22, min(0.84, (vel / 127.0) * 0.90 + 0.05))
    return max(0.0, min(1.0, (vel - vel_lo) / raw_span))


def _norm_to_dynamic(norm_val: float) -> str:
    for threshold, label in DYNAMIC_MARK_LEVELS:
        if norm_val <= threshold:
            return label
    return "ff"


def _map_pedals_to_measures(
    pedals: list[PerformedPedal],
    bounds: dict[int, tuple[float, float]],
    min_overlap_sec: float = 0.25,
) -> dict[int, list[tuple[PerformedPedal, float]]]:
    """Map performed sustain pedal intervals onto every measure they materially overlap."""
    by_measure: dict[int, list[tuple[PerformedPedal, float]]] = defaultdict(list)
    for ped in pedals:
        if ped.offset_sec - ped.onset_sec < 0.20:
            continue
        for m_num, (m_start, m_end) in bounds.items():
            ov = min(ped.offset_sec, m_end) - max(ped.onset_sec, m_start)
            m_dur = max(0.25, m_end - m_start)
            if ov >= min(min_overlap_sec, m_dur * 0.28):
                by_measure[m_num].append((ped, ov))
    return by_measure


@dataclass
class RefinementResult:
    score_diffs: list[dict]
    ai_pedals: list[dict]
    reference_dynamics: list[dict]
    reference_tempo: list[dict]
    quality_report: dict
    aligned_measures: tuple[int, int]


def judge_sheet_quality(
    score: ParsedScore,
    reference_notes: list[PerformedNote] | None = None,
    reference_pedals: list[PerformedPedal] | None = None,
    reference_duration_sec: float | None = None,
) -> dict:
    """Evaluate a sheet edition on Engraving Cleanliness, Expressive Detail, Playability, and optional Audio Fidelity."""
    measure_count = max(1, score.measure_count)

    # 1. Engraving Cleanliness (from static QA + dual-hand structure)
    engraving = float(score.qa_score)
    hands = {n.hand for n in score.notes}
    single_hand_penalty = len(hands) < 2 and len(score.notes) >= 8
    if single_hand_penalty:
        engraving -= 8.0
    engraving = max(0.0, min(100.0, engraving))

    # 2. Expressive Detail (dynamics, hairpins, pedal marks, articulations)
    dyn_marks = [d for d in score.dynamics if d.marking in DYNAMIC_TO_NORM]
    hairpin_marks = [d for d in score.dynamics if d.marking in ("cresc.", "dim.", "sfz", "fp")]
    unique_dyn_levels = len({d.marking for d in dyn_marks})
    dyn_density = min(1.0, len(dyn_marks) / max(2.0, measure_count * 0.35))
    dyn_variety = min(1.0, unique_dyn_levels / 3.0)
    pedal_density = min(1.0, len(score.pedal_marks) / max(1.0, measure_count * 0.35))
    artic_count = sum(1 for n in score.notes if n.articulations)
    artic_bonus = min(12.0, artic_count * 3.0)
    hairpin_bonus = min(10.0, len(hairpin_marks) * 6.0)
    tempo_bonus = 10.0 if score.tempo_bpm > 0 else 0.0

    expressive = (
        18.0
        + 32.0 * dyn_density
        + 16.0 * dyn_variety
        + 24.0 * pedal_density
        + artic_bonus
        + hairpin_bonus
        + tempo_bonus
    )
    expressive = max(0.0, min(100.0, expressive))

    # 3. Playability (hand stretch feasibility & register separation)
    by_hand_onset: dict[tuple[str, float], list[int]] = defaultdict(list)
    for n in score.notes:
        q_key = round(n.offset_quarters * 4.0) / 4.0
        by_hand_onset[(n.hand, q_key)].append(n.midi)

    wide_stretches = 0
    extreme_register = 0
    total_chords = max(1, len(by_hand_onset))
    for (hand, _), midis in by_hand_onset.items():
        if len(midis) >= 2 and (max(midis) - min(midis)) > 14:
            wide_stretches += 1
        if hand == "right" and min(midis) < 43:
            extreme_register += 1
        elif hand == "left" and max(midis) > 76:
            extreme_register += 1

    playability = 96.0 - (wide_stretches / total_chords) * 45.0 - min(18.0, extreme_register * 2.5)
    if not score.notes:
        playability = 20.0
    playability = max(0.0, min(100.0, playability))

    # 4. Audio Fidelity (optional, when reference audio/MIDI is provided)
    audio_fidelity: float | None = None
    fidelity_details: dict | None = None
    if reference_notes:
        alignment = align_performance_to_score(score, reference_notes)
        matched = len(alignment.matched_pairs)
        wrong = len(alignment.wrong_notes)
        missed = len(alignment.missed_notes)
        extra = len(alignment.extra_notes)
        total_ref = max(1, matched + wrong + missed)
        pitch_match_pct = (matched / total_ref) * 100.0
        chord_precision = matched / max(1, matched + wrong + extra)
        completeness_pct = (0.65 * (matched / total_ref) + 0.35 * chord_precision) * 100.0

        # Dynamic contour comparison (device-invariant relative velocity within reference)
        perf_vels = [pn.velocity for _, pn in alignment.matched_pairs]
        vel_lo = min(perf_vels) if perf_vels else 40.0
        vel_hi = max(perf_vels) if perf_vels else 100.0

        m_perf_norm: dict[int, list[float]] = defaultdict(list)
        for sn, pn in alignment.matched_pairs:
            m_perf_norm[sn.measure].append(_normalize_velocity(pn.velocity, vel_lo, vel_hi))

        dyn_errors: list[float] = []
        for m in score.measures:
            if m.measure in m_perf_norm and m.expected_dynamic in DYNAMIC_TO_NORM:
                actual_n = statistics.mean(m_perf_norm[m.measure])
                target_n = DYNAMIC_TO_NORM[m.expected_dynamic]
                dyn_errors.append(abs(actual_n - target_n))

        if dyn_errors:
            dyn_match_pct = max(0.0, min(100.0, (1.0 - statistics.mean(dyn_errors) * 1.45) * 100.0))
        elif len(dyn_marks) == 0 and (vel_hi - vel_lo) > 18:
            # Reference performance has expressive dynamic contrast, but sheet has zero dynamic marks
            dyn_match_pct = 45.0
        else:
            dyn_match_pct = 72.0

        # Genuine measure-level pedal F1/Jaccard agreement against reference_pedals
        aligned_range = {
            m.measure
            for m in score.measures
            if alignment.aligned_measure_start <= m.measure <= alignment.aligned_measure_end
        }
        score_ped_measures = {
            m.measure for m in score.measures if m.measure in aligned_range and m.pedal_expected
        }
        ref_ped_map = _map_pedals_to_measures(reference_pedals or [], alignment.measure_time_bounds)
        ref_ped_measures = {m_num for m_num in ref_ped_map.keys() if m_num in aligned_range}

        if not score_ped_measures and not ref_ped_measures:
            pedal_match_pct = 96.0
        elif not score_ped_measures and ref_ped_measures:
            # Sheet omits sustain pedaling that the reference performance clearly uses
            coverage_ratio = len(ref_ped_measures) / max(1, len(aligned_range))
            pedal_match_pct = max(18.0, 58.0 - coverage_ratio * 32.0)
        elif score_ped_measures and not ref_ped_measures:
            # Sheet calls for pedaling but reference performance is dry
            coverage_ratio = len(score_ped_measures) / max(1, len(aligned_range))
            pedal_match_pct = max(25.0, 68.0 - coverage_ratio * 30.0)
        else:
            inter = len(score_ped_measures & ref_ped_measures)
            prec = inter / max(1, len(score_ped_measures))
            rec = inter / max(1, len(ref_ped_measures))
            f1 = (2.0 * prec * rec / (prec + rec)) if (prec + rec) > 0 else 0.0
            pedal_match_pct = max(10.0, min(100.0, f1 * 100.0))

        audio_fidelity = (
            0.50 * pitch_match_pct
            + 0.25 * completeness_pct
            + 0.15 * dyn_match_pct
            + 0.10 * pedal_match_pct
        )
        audio_fidelity = max(0.0, min(100.0, audio_fidelity))
        fidelity_details = {
            "pitchMatchPct": round(pitch_match_pct, 1),
            "completenessPct": round(completeness_pct, 1),
            "dynamicMatchPct": round(dyn_match_pct, 1),
            "pedalMatchPct": round(pedal_match_pct, 1),
            "matchedNotes": matched,
            "wrongNotes": wrong,
            "missedNotes": missed,
            "extraNotes": extra,
            "alignedMeasures": [alignment.aligned_measure_start, alignment.aligned_measure_end],
            "referenceDurationSec": round(reference_duration_sec or 0.0, 2),
        }

    if audio_fidelity is not None:
        overall = (
            0.22 * engraving
            + 0.22 * expressive
            + 0.14 * playability
            + 0.42 * audio_fidelity
        )
    else:
        overall = 0.40 * engraving + 0.38 * expressive + 0.22 * playability

    overall = round(max(0.0, min(100.0, overall)), 1)

    if overall >= 86:
        tier = "Concert-Ready Edition"
    elif overall >= 72:
        tier = "Solid Study Edition"
    elif overall >= 55:
        tier = "Needs Annotation & Cleanup"
    else:
        tier = "Rough Draft — Revision Needed"

    strengths: list[str] = []
    recommendations: list[str] = []

    if engraving >= 88:
        strengths.append(
            f"Clean, readable engraving ({round(engraving)}/100) with consistent bar durations, clefs, and dual-staff layout."
        )
    else:
        readability_codes = {
            "MID_TIE_CLEF_CHANGE",
            "EXCESSIVE_CLEF_SWITCHING",
            "EXTREME_LEDGER_LINES",
            "MALFORMED_PEDAL_MARKING",
        }
        readability_issues = [i for i in score.qa_issues if i.code in readability_codes]
        if readability_issues:
            recommendations.append(
                f"Resolve {len(readability_issues)} sight-reading engraving issue(s): {readability_issues[0].message}"
            )
        elif len(score.qa_issues) > 0:
            recommendations.append(
                f"Fix {len(score.qa_issues)} static engraving QA issue(s) (bar lengths or extreme register notes)."
            )
        if single_hand_penalty:
            recommendations.append(
                "Separate accompaniment and melody onto a dual-staff grand piano layout (RH/LH)."
            )

    if expressive >= 75:
        strengths.append(
            f"Rich expressive detail ({len(dyn_marks)} dynamics, {len(score.pedal_marks)} pedal spans)."
        )
    else:
        if len(dyn_marks) == 0:
            recommendations.append(
                "Add phrase dynamics (pp–ff and cresc./dim.) or run Audio-Assisted Refinement."
            )
        if len(score.pedal_marks) == 0:
            recommendations.append(
                "Add sustain pedal markings (Ped./*) so legato harmonies are clearly notated."
            )

    if playability >= 88:
        strengths.append("Comfortable hand spans and clear right/left register separation.")
    elif wide_stretches > 0:
        recommendations.append(
            f"Re-voice {wide_stretches} wide chord(s) exceeding a 9th stretch for smoother playability."
        )

    if audio_fidelity is not None and fidelity_details is not None:
        if audio_fidelity >= 85:
            strengths.append(
                f"High fidelity to reference audio ({fidelity_details['pitchMatchPct']}% exact pitch match)."
            )
        else:
            if fidelity_details["wrongNotes"] > 0 or fidelity_details["missedNotes"] > 0:
                recommendations.append(
                    f"Review {fidelity_details['wrongNotes']} pitch mismatch(es) and {fidelity_details['missedNotes']} missing note(s) against the reference recording."
                )
            if fidelity_details["dynamicMatchPct"] < 70:
                recommendations.append(
                    "Reference audio shows stronger dynamic shading than notated — accept the Reference Dynamics overlay."
                )
            if fidelity_details["pedalMatchPct"] < 70:
                recommendations.append(
                    "Sustain pedal markings diverge from the reference recording — review the AI Pedal overlay."
                )

    if not strengths:
        strengths.append("Parseable MusicXML structure ready for iterative audio-assisted refinement.")

    if audio_fidelity is not None:
        verdict = (
            f"{tier} ({overall}/100): matches the reference performance at "
            f"{round(audio_fidelity, 1)}/100 audio fidelity with {round(engraving)}/100 "
            f"engraving cleanliness and {round(expressive)}/100 expressive detail."
        )
    else:
        verdict = (
            f"{tier} ({overall}/100): scored {round(engraving)}/100 on engraving cleanliness, "
            f"{round(expressive)}/100 on expressive detail, and {round(playability)}/100 on playability."
        )

    return {
        "overallScore": overall,
        "tier": tier,
        "verdict": verdict,
        "axes": {
            "engravingCleanliness": round(engraving, 1),
            "expressiveDetail": round(expressive, 1),
            "playability": round(playability, 1),
            "audioFidelity": round(audio_fidelity, 1) if audio_fidelity is not None else None,
        },
        "fidelityDetails": fidelity_details,
        "strengths": strengths,
        "recommendations": recommendations,
    }


def refine_score_with_audio(
    score: ParsedScore,
    performed_notes: list[PerformedNote],
    pedals: list[PerformedPedal],
    duration_sec: float,
) -> RefinementResult:
    """Align a reference piano performance to a sheet and propose Score Diffs, AI Pedal, Dynamics, and Tempo overlays."""
    alignment = align_performance_to_score(score, performed_notes)
    quality_report = judge_sheet_quality(
        score,
        reference_notes=performed_notes,
        reference_pedals=pedals,
        reference_duration_sec=duration_sec,
    )

    # 1. Score Diff proposals from aligned pitch mismatches
    score_diffs: list[dict] = []
    seen_slots: set[tuple[int, float, int]] = set()
    for idx, (sn, pn) in enumerate(alignment.wrong_notes):
        semitone_delta = abs(pn.midi - sn.midi)
        if semitone_delta == 0 or semitone_delta > 12:
            continue
        slot = (sn.measure, round(sn.beat, 2), sn.midi)
        if slot in seen_slots:
            continue
        seen_slots.add(slot)
        orig_name = _midi_to_pitch_name(sn.midi, score.key_signature)
        sugg_name = _midi_to_pitch_name(pn.midi, score.key_signature)
        conf = 0.93 if semitone_delta <= 2 else (0.85 if semitone_delta <= 5 else 0.74)
        score_diffs.append(
            {
                "id": f"diff-{idx + 1}",
                "measure": sn.measure,
                "beat": round(sn.beat, 2),
                "label": f"{orig_name} -> {sugg_name}",
                "detail": f"Reference audio strongly favors {sugg_name} (MIDI {pn.midi}) over {orig_name} in m.{sn.measure} beat {sn.beat:.1f}.",
                "value": float(pn.midi),
                "confidence": round(conf, 2),
                "status": "proposed",
                "originalNote": orig_name,
                "suggestedNote": sugg_name,
            }
        )

    # 2. Reference Dynamics overlay (device-invariant relative normalization per measure)
    all_matched_vels = [pn.velocity for _, pn in alignment.matched_pairs] + [
        pn.velocity for _, pn in alignment.wrong_notes
    ]
    vel_lo = min(all_matched_vels) if all_matched_vels else 38.0
    vel_hi = max(all_matched_vels) if all_matched_vels else 102.0

    vels_by_measure: dict[int, list[float]] = defaultdict(list)
    for sn, pn in alignment.matched_pairs + alignment.wrong_notes:
        vels_by_measure[sn.measure].append(_normalize_velocity(pn.velocity, vel_lo, vel_hi))

    reference_dynamics: list[dict] = []
    prev_dyn: str | None = None
    prev_val: float | None = None
    for m_num in sorted(vels_by_measure.keys()):
        mean_norm = statistics.mean(vels_by_measure[m_num])
        dyn_label = _norm_to_dynamic(mean_norm)
        trend_note = ""
        if prev_val is not None:
            if mean_norm - prev_val >= 0.16:
                trend_note = " (cresc. from previous bar)"
            elif prev_val - mean_norm >= 0.16:
                trend_note = " (dim. from previous bar)"
        if dyn_label != prev_dyn or m_num == alignment.aligned_measure_start:
            reference_dynamics.append(
                {
                    "id": f"refdyn-m{m_num}",
                    "measure": m_num,
                    "beat": 1.0,
                    "label": dyn_label,
                    "detail": f"Inferred {dyn_label} relative dynamic contour from reference audio{trend_note}.",
                    "value": round(mean_norm, 2),
                    "confidence": 0.86,
                    "status": "proposed",
                }
            )
            prev_dyn = dyn_label
        prev_val = mean_norm

    # 3. AI Pedal overlay from detected reference sustain intervals (supports multi-bar & meter-aware beats)
    measure_map = {m.measure: m for m in score.measures}
    bounds = alignment.measure_time_bounds
    ped_by_measure = _map_pedals_to_measures(pedals, bounds, min_overlap_sec=0.25)

    ai_pedals: list[dict] = []
    ped_counter = 0
    for m_num in sorted(ped_by_measure.keys()):
        m_start, m_end = bounds[m_num]
        m_dur = max(0.2, m_end - m_start)
        beats_in_bar = measure_map[m_num].expected_quarters if m_num in measure_map else 4.0
        # Keep up to 2 distinct pedal events per bar sorted by onset
        events_in_bar = sorted(ped_by_measure[m_num], key=lambda pair: pair[0].onset_sec)[:2]
        for ped, ov in events_in_bar:
            ped_counter += 1
            frac = max(0.0, min(0.95, (max(ped.onset_sec, m_start) - m_start) / m_dur))
            rel_beat = max(1.0, min(beats_in_bar, 1.0 + frac * max(1.0, beats_in_bar - 0.25)))
            ai_pedals.append(
                {
                    "id": f"aiped-{ped_counter}",
                    "measure": m_num,
                    "beat": round(rel_beat, 1),
                    "label": "Ped. ... *",
                    "detail": f"Reference recording sustains pedal in m.{m_num} ({ov:.2f}s overlap).",
                    "value": round(ov, 2),
                    "confidence": 0.84,
                    "status": "proposed",
                }
            )

    # 4. Reference Tempo / Rubato overlay
    bpms: list[tuple[int, float]] = []
    for m_num in sorted(bounds.keys()):
        m_start, m_end = bounds[m_num]
        dur = m_end - m_start
        q_len = measure_map[m_num].expected_quarters if m_num in measure_map else 4.0
        if dur >= 0.35 and q_len > 0:
            bpm = (q_len / dur) * 60.0
            if 35.0 <= bpm <= 220.0:
                bpms.append((m_num, bpm))

    median_bpm = statistics.median([b for _, b in bpms]) if bpms else score.tempo_bpm
    reference_tempo: list[dict] = []
    for m_num, bpm in bpms:
        pct_diff = ((bpm - median_bpm) / max(1.0, median_bpm)) * 100.0
        if abs(pct_diff) >= 7.0 or m_num == alignment.aligned_measure_start:
            rubato_tag = (
                "rit." if pct_diff <= -7.0 else ("accel." if pct_diff >= 7.0 else "a tempo")
            )
            reference_tempo.append(
                {
                    "id": f"reftempo-m{m_num}",
                    "measure": m_num,
                    "beat": 1.0,
                    "label": f"{round(bpm)} BPM ({rubato_tag})",
                    "detail": f"Measured {round(bpm, 1)} BPM vs {round(median_bpm, 1)} BPM piece median ({pct_diff:+.1f}%).",
                    "value": round(bpm, 1),
                    "confidence": 0.82,
                    "status": "proposed",
                }
            )

    return RefinementResult(
        score_diffs=score_diffs,
        ai_pedals=ai_pedals,
        reference_dynamics=reference_dynamics,
        reference_tempo=reference_tempo,
        quality_report=quality_report,
        aligned_measures=(alignment.aligned_measure_start, alignment.aligned_measure_end),
    )


def apply_refinements_to_musicxml(
    xml_bytes: bytes,
    accepted_diffs: list[dict],
    accepted_dynamics: list[dict] | None = None,
    accepted_pedals: list[dict] | None = None,
    accepted_tempos: list[dict] | None = None,
    accepted_fingerings: list[dict] | None = None,
) -> tuple[bytes, int]:
    """Materialize accepted score diffs, dynamics, pedal marks, and tempo/rubato markings into canonical MusicXML."""
    sc = converter.parseData(xml_bytes, format="musicxml")
    if not isinstance(sc, stream.Score):
        wrapper = stream.Score()
        wrapper.insert(0, sc)
        sc = wrapper

    sc = copy.deepcopy(sc)
    applied_changes = 0

    parts = list(sc.parts)
    if not parts:
        return xml_bytes, 0

    # Determine key signature (works with both <key><mode> and <fifths>-only KeySignature)
    first_key = sc.recurse().getElementsByClass(key.Key).first()
    first_ks = sc.recurse().getElementsByClass(key.KeySignature).first()
    if first_key is not None:
        key_str = f"{first_key.tonic.name} {first_key.mode}"
    elif first_ks is not None:
        key_str = "F major" if first_ks.sharps < 0 else "C major"
    else:
        key_str = "C major"

    # 1. Apply accepted score_diff note replacements with tight beat-distance guard
    for diff in accepted_diffs:
        target_m = int(diff.get("measure") or 0)
        target_beat = float(diff.get("beat") or 1.0)
        orig_name = str(diff.get("originalNote") or "").strip()
        sugg_name = str(diff.get("suggestedNote") or "").strip()
        sugg_midi_raw = diff.get("value")

        if target_m < 1 or not sugg_name:
            continue

        try:
            orig_midi = pitch.Pitch(orig_name).midi if orig_name and orig_name != "—" else None
        except Exception:
            orig_midi = None

        try:
            if sugg_midi_raw is not None:
                sugg_pitch = pitch.Pitch(
                    _midi_to_pitch_name(int(round(float(sugg_midi_raw))), key_str)
                )
            else:
                sugg_pitch = pitch.Pitch(sugg_name)
        except Exception:
            continue

        best_match: tuple[float, object, int | None] | None = None
        for p in parts:
            m_obj = p.measure(target_m)
            if m_obj is None:
                continue
            for el in m_obj.recurse().notes:
                beat_dist = abs(float(el.beat) - target_beat)
                if beat_dist > 1.25:
                    continue
                if isinstance(el, note.Note):
                    if orig_midi is None or el.pitch.midi == orig_midi:
                        score_dist = beat_dist + (0.0 if orig_midi == el.pitch.midi else 1.5)
                        if best_match is None or score_dist < best_match[0]:
                            best_match = (score_dist, el, None)
                elif isinstance(el, chord.Chord):
                    for c_idx, cp in enumerate(el.pitches):
                        if orig_midi is None or cp.midi == orig_midi:
                            score_dist = beat_dist + (0.0 if orig_midi == cp.midi else 1.5)
                            if best_match is None or score_dist < best_match[0]:
                                best_match = (score_dist, el, c_idx)

        if best_match is not None:
            _, el, c_idx = best_match
            if isinstance(el, note.Note):
                el.pitch = copy.deepcopy(sugg_pitch)
                applied_changes += 1
            elif isinstance(el, chord.Chord) and c_idx is not None:
                new_pitches = list(el.pitches)
                new_pitches[c_idx] = copy.deepcopy(sugg_pitch)
                # Deduplicate identical MIDI pitches inside a chord cleanly
                dedup: list[pitch.Pitch] = []
                seen_m: set[int] = set()
                for cp in new_pitches:
                    if cp.midi not in seen_m:
                        seen_m.add(cp.midi)
                        dedup.append(cp)
                el.pitches = dedup
                applied_changes += 1

    # 2. Apply accepted reference dynamics to top staff (replacing conflicting offset-0 dynamics)
    rh_part = parts[0]
    for dyn_item in accepted_dynamics or []:
        target_m = int(dyn_item.get("measure") or 0)
        label = str(dyn_item.get("label") or "").strip()
        if target_m < 1 or label not in DYNAMIC_TO_NORM:
            continue
        m_obj = rh_part.measure(target_m)
        if m_obj is None:
            continue
        existing_at_start = [
            d for d in m_obj.getElementsByClass(dynamics.Dynamic) if abs(float(d.offset)) < 0.05
        ]
        if any(d.value == label for d in existing_at_start):
            continue
        for old_d in existing_at_start:
            m_obj.remove(old_d)
        m_obj.insert(0.0, dynamics.Dynamic(label))
        applied_changes += 1

    # 3. Apply accepted AI pedal marks to lower staff (honoring multi-beat mid-bar pedal refreshes)
    lh_part = parts[-1]
    pedals_by_bar: dict[int, list[float]] = defaultdict(list)
    for ped_item in accepted_pedals or []:
        target_m = int(ped_item.get("measure") or 0)
        if target_m < 1:
            continue
        beat_pos = max(1.0, float(ped_item.get("beat") or 1.0))
        if all(abs(beat_pos - b) >= 0.45 for b in pedals_by_bar[target_m]):
            pedals_by_bar[target_m].append(beat_pos)

    for target_m, beats in sorted(pedals_by_bar.items()):
        m_obj = lh_part.measure(target_m)
        if m_obj is None:
            continue
        existing_ped_offsets = [
            float(te.offset)
            for te in m_obj.getElementsByClass(expressions.TextExpression)
            if "ped" in str(te.content).strip().lower()
        ]
        m_dur = float(m_obj.barDuration.quarterLength) if m_obj.barDuration else 4.0
        sorted_beats = sorted(beats)
        for idx_b, beat_pos in enumerate(sorted_beats):
            start_off = max(0.0, min(m_dur - 0.5, beat_pos - 1.0))
            if any(abs(start_off - eo) < 0.45 for eo in existing_ped_offsets):
                continue
            next_off = (
                max(start_off + 0.5, sorted_beats[idx_b + 1] - 1.0 - 0.25)
                if idx_b + 1 < len(sorted_beats)
                else max(start_off + 0.5, m_dur - 0.5)
            )
            ped_on = expressions.TextExpression("Ped.")
            ped_on.placement = "below"
            ped_off = expressions.TextExpression("*")
            ped_off.placement = "below"
            m_obj.insert(start_off, ped_on)
            m_obj.insert(next_off, ped_off)
            existing_ped_offsets.append(start_off)
            applied_changes += 1

    # 4. Apply accepted Reference Tempo & Rubato markings (beat-aware + deduplicated)
    for t_item in accepted_tempos or []:
        target_m = int(t_item.get("measure") or 0)
        if target_m < 1:
            continue
        m_obj = rh_part.measure(target_m)
        if m_obj is None:
            continue
        label = str(t_item.get("label") or "").strip()
        beat_off = max(0.0, float(t_item.get("beat") or 1.0) - 1.0)
        bpm_val = t_item.get("value")
        if target_m == 1 and bpm_val is not None:
            try:
                num = float(bpm_val)
                if 35.0 <= num <= 220.0:
                    for old_mm in list(m_obj.getElementsByClass(tempo.MetronomeMark)):
                        m_obj.remove(old_mm)
                    m_obj.insert(0.0, tempo.MetronomeMark(number=round(num)))
                    applied_changes += 1
                    continue
            except (TypeError, ValueError):
                pass
        existing_texts = {
            str(te.content).strip().lower()
            for te in m_obj.getElementsByClass(expressions.TextExpression)
        }
        tag_to_add = (
            "rit."
            if "rit." in label.lower()
            else ("accel." if "accel." in label.lower() else ("a tempo" if "a tempo" in label.lower() else ""))
        )
        if tag_to_add and tag_to_add not in existing_texts:
            m_obj.insert(beat_off, expressions.TextExpression(tag_to_add))
            applied_changes += 1

    # 5. Apply accepted Fingering hints onto target staff/measure/beat (deduplicated)
    for f_item in accepted_fingerings or []:
        target_m = int(f_item.get("measure") or 0)
        label = str(f_item.get("label") or "").strip()[:48]
        if target_m < 1 or not label:
            continue
        target_part = lh_part if label.lower().startswith("lh") else rh_part
        m_obj = target_part.measure(target_m)
        if m_obj is None:
            continue
        beat_off = max(0.0, float(f_item.get("beat") or 1.0) - 1.0)
        existing_texts = {
            str(te.content).strip().lower()
            for te in m_obj.getElementsByClass(expressions.TextExpression)
        }
        if label.lower() not in existing_texts:
            m_obj.insert(beat_off, expressions.TextExpression(label))
            applied_changes += 1

    exporter = m21ToXml.GeneralObjectExporter(sc)
    out_bytes = exporter.parse()
    return out_bytes, applied_changes
