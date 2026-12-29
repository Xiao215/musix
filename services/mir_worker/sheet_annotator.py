from __future__ import annotations

import statistics
from collections import defaultdict
from dataclasses import dataclass

from .models import GenreProfile, ParsedScore, ScoreNote
from .score_parser import parse_score_bytes
from .score_refiner import DYNAMIC_TO_NORM, apply_refinements_to_musicxml, judge_sheet_quality


@dataclass
class AutoAnnotationResult:
    ai_pedals: list[dict]
    reference_dynamics: list[dict]
    reference_tempo: list[dict]
    fingerings: list[dict]
    pedaling_style: str
    rationale: list[str]
    before_quality: dict
    projected_after_quality: dict


def _is_baroque_or_dry_texture(score: ParsedScore, genre_profile: GenreProfile) -> bool:
    """Detect dry contrapuntal/Baroque textures where blanket full-bar sustain pedaling would muddy the music."""
    title_low = f"{score.title} {score.composer}".lower()
    if any(k in title_low for k in ("baroque", "bach", "invention", "fugue", "scarlatti", "sonatina")):
        return True
    if genre_profile != "classical" or not score.notes or not score.measures:
        return False

    short_ratio = sum(1 for n in score.notes if n.duration_quarters <= 0.51) / max(1, len(score.notes))
    lh_notes = [n for n in score.notes if n.hand == "left"]
    lh_span_per_m: list[int] = []
    by_m: dict[int, list[int]] = defaultdict(list)
    for n in lh_notes:
        by_m[n.measure].append(n.midi)
    for midis in by_m.values():
        if len(midis) >= 2:
            lh_span_per_m.append(max(midis) - min(midis))
    median_lh_span = statistics.median(lh_span_per_m) if lh_span_per_m else 0
    return short_ratio >= 0.55 and median_lh_span <= 7 and len(score.pedal_marks) == 0


def _has_genuine_midbar_harmony_shift(m_notes: list[ScoreNote], expected_quarters: float) -> bool:
    """Return True only when beats 3-4 genuinely shift harmony (not a 1-5-8-5 arpeggio on the same chord!)."""
    if expected_quarters < 4.0:
        return False
    split_beat = 1.0 + expected_quarters / 2.0  # beat 3.0 in 4/4
    first_half = [n for n in m_notes if n.beat < split_beat - 0.1]
    second_half = [n for n in m_notes if n.beat >= split_beat - 0.1]
    if not first_half or not second_half:
        return False

    lh_1 = [n for n in first_half if n.hand == "left"] or first_half
    lh_2 = [n for n in second_half if n.hand == "left"] or second_half
    bass_1 = min(lh_1, key=lambda n: n.midi).midi % 12
    bass_2 = min(lh_2, key=lambda n: n.midi).midi % 12
    if bass_1 == bass_2:
        return False

    # Ignore normal arpeggios where beat 3-4 bass is simply the 3rd or 5th of beat 1-2's chord
    iv = (bass_2 - bass_1) % 12
    if iv in (3, 4, 7):
        pcs_1 = {n.midi % 12 for n in first_half}
        pcs_2 = {n.midi % 12 for n in second_half}
        jaccard = len(pcs_1 & pcs_2) / max(1, len(pcs_1 | pcs_2))
        if jaccard >= 0.50:
            return False

    pcs_1 = {n.midi % 12 for n in first_half}
    pcs_2 = {n.midi % 12 for n in second_half}
    jaccard = len(pcs_1 & pcs_2) / max(1, len(pcs_1 | pcs_2))
    return jaccard < 0.55


def auto_annotate_score(
    score: ParsedScore,
    xml_bytes: bytes,
    genre_profile: GenreProfile = "classical",
) -> AutoAnnotationResult:
    """Intelligently analyze harmony, texture, and melodic contour to add proper sustain pedal, dynamics, rubato, and fingering cues."""
    before_quality = judge_sheet_quality(score)
    rationale: list[str] = []

    notes_by_m: dict[int, list[ScoreNote]] = defaultdict(list)
    for n in score.notes:
        notes_by_m[n.measure].append(n)

    # 1. Texture- & Harmony-Aware Sustain Pedal Planner
    dry_baroque = _is_baroque_or_dry_texture(score, genre_profile)
    ai_pedals: list[dict] = []
    if dry_baroque:
        pedaling_style = "Finger-Legato / Dry Clarity (Baroque Texture)"
        rationale.append(
            "Detected a Baroque/contrapuntal texture with dense 8th-note motion — kept pedaling sparse (cadential resonance only) to preserve voice clarity."
        )
        if score.measures:
            last_m = score.measures[-1]
            if not last_m.pedal_expected:
                ai_pedals.append(
                    {
                        "id": f"auto-ped-m{last_m.measure}",
                        "measure": last_m.measure,
                        "beat": 1.0,
                        "label": "Ped. (cadential)",
                        "detail": f"Light cadential resonance on final {last_m.harmony_label or 'tonic'} chord; keep earlier bars finger-legato.",
                        "confidence": 0.88,
                        "status": "proposed",
                    }
                )
    else:
        pedaling_style = (
            "Syncopated Legato Harmonic Pedaling (Film / ACG Ballad)"
            if genre_profile == "pop_acg"
            else (
                "Harmonic Wash / Half-Pedal (Jazz / Contemporary)"
                if genre_profile in ("jazz", "contemporary")
                else "Syncopated Romantic Legato Pedaling"
            )
        )
        prev_harm = ""
        for m in score.measures:
            m_notes = notes_by_m.get(m.measure, [])
            if not m_notes:
                continue
            has_staccato_all = all("staccato" in n.articulations for n in m_notes)
            if has_staccato_all:
                continue

            if not m.pedal_expected:
                change_note = (
                    f"Syncopated change on {prev_harm} -> {m.harmony_label}"
                    if prev_harm and m.harmony_label and prev_harm != m.harmony_label
                    else f"Catch {m.harmony_label or 'harmony'} cleanly right after beat 1 bass attack"
                )
                ai_pedals.append(
                    {
                        "id": f"auto-ped-m{m.measure}-b1",
                        "measure": m.measure,
                        "beat": 1.0,
                        "label": "Ped. ... *",
                        "detail": f"{change_note} (m.{m.measure}). Lift cleanly before next barline.",
                        "confidence": 0.90,
                        "status": "proposed",
                    }
                )
                if genre_profile in ("pop_acg", "classical") and _has_genuine_midbar_harmony_shift(
                    m_notes, m.expected_quarters
                ):
                    ai_pedals.append(
                        {
                            "id": f"auto-ped-m{m.measure}-b3",
                            "measure": m.measure,
                            "beat": 3.0,
                            "label": "Ped. refresh",
                            "detail": f"Harmony shifts mid-bar in m.{m.measure} beat 3 — lift and re-catch pedal to avoid harmonic blur.",
                            "confidence": 0.84,
                            "status": "proposed",
                        }
                    )
            prev_harm = m.harmony_label or prev_harm

        if ai_pedals:
            rationale.append(
                f"Proposed {len(ai_pedals)} syncopated sustain pedal mark(s) aligned to harmonic root changes ({pedaling_style})."
            )
        else:
            rationale.append(
                "Existing score already contains complete pedal markings across harmonic changes."
            )

    # 2. Melodic-Arc & Phrase-Climax Dynamics Planner (checks explicit per-measure dynamics, not propagated ones!)
    reference_dynamics: list[dict] = []
    explicit_dyn_measures = {d.measure for d in score.dynamics if d.marking in DYNAMIC_TO_NORM}
    melody_peaks: dict[int, float] = {}
    for m in score.measures:
        mel = [n.midi for n in notes_by_m.get(m.measure, []) if n.is_melody]
        if mel:
            melody_peaks[m.measure] = max(mel)
        else:
            all_m = [n.midi for n in notes_by_m.get(m.measure, [])]
            if all_m:
                melody_peaks[m.measure] = max(all_m)

    if melody_peaks:
        lo_p = min(melody_peaks.values())
        hi_p = max(melody_peaks.values())
        span_p = max(4.0, hi_p - lo_p)
        total_m = len(score.measures)
        last_proposed_dyn: str | None = None

        for idx, m in enumerate(score.measures):
            # Never duplicate or overwrite a measure that already has an explicit dynamic marking
            if m.measure in explicit_dyn_measures:
                last_proposed_dyn = m.expected_dynamic
                continue
            # If the piece already has dense explicit dynamics (>= 1 per 2 bars), skip auto-adding more
            if len(explicit_dyn_measures) >= max(3, total_m // 2):
                continue

            peak = melody_peaks.get(m.measure, lo_p)
            rel_height = (peak - lo_p) / span_p
            if idx == 0:
                dyn = "p" if genre_profile == "classical" else "mp"
                reason = "Opening phrase — warm, unforced tone with singing right-hand melody."
            elif idx == total_m - 1 and total_m >= 4:
                dyn = "pp" if genre_profile in ("classical", "pop_acg") else "p"
                reason = f"Final cadence ({m.harmony_label or 'resolution'}) — taper gently into stillness."
            elif rel_height >= 0.80:
                dyn = "f"
                reason = f"Melodic climax in m.{m.measure} ({m.harmony_label or 'peak harmony'}) — open arm weight with full resonance."
            elif rel_height >= 0.48:
                dyn = "mf"
                reason = f"Phrase momentum builds toward upper register in m.{m.measure}."
            else:
                dyn = "mp"
                reason = f"Lyrical mid-phrase shading in m.{m.measure}."

            if dyn != last_proposed_dyn:
                reference_dynamics.append(
                    {
                        "id": f"auto-dyn-m{m.measure}",
                        "measure": m.measure,
                        "beat": 1.0,
                        "label": dyn,
                        "detail": reason,
                        "confidence": 0.86,
                        "status": "proposed",
                    }
                )
                last_proposed_dyn = dyn

    if reference_dynamics:
        rationale.append(
            f"Shaped a {len(reference_dynamics)}-step melodic-arc dynamic plan from phrase opening to melodic climax and cadence."
        )

    # 3. Expressive Rubato / Phrase Breathing Cues (pickup-measure-safe indexing)
    reference_tempo: list[dict] = []
    total_m = len(score.measures)
    if total_m >= 4 and not dry_baroque:
        mid_idx = total_m // 2
        last_m_obj = score.measures[-1]
        if total_m >= 8:
            mid_m_obj = score.measures[mid_idx - 1]
            next_m_obj = score.measures[mid_idx]
            reference_tempo.append(
                {
                    "id": f"auto-tempo-m{mid_m_obj.measure}",
                    "measure": mid_m_obj.measure,
                    "beat": max(1.0, mid_m_obj.expected_quarters - 1.0),
                    "label": f"{round(score.tempo_bpm * 0.93)} BPM (poco rit.)",
                    "detail": f"Slight breath at phrase half-cadence in m.{mid_m_obj.measure} before launching the second phrase.",
                    "value": round(score.tempo_bpm * 0.93, 1),
                    "confidence": 0.80,
                    "status": "proposed",
                }
            )
            reference_tempo.append(
                {
                    "id": f"auto-tempo-m{next_m_obj.measure}",
                    "measure": next_m_obj.measure,
                    "beat": 1.0,
                    "label": f"{round(score.tempo_bpm)} BPM (a tempo)",
                    "detail": f"Restore main pulse cleanly at m.{next_m_obj.measure}.",
                    "value": round(score.tempo_bpm, 1),
                    "confidence": 0.85,
                    "status": "proposed",
                }
            )
        reference_tempo.append(
            {
                "id": f"auto-tempo-m{last_m_obj.measure}",
                "measure": last_m_obj.measure,
                "beat": 1.0,
                "label": f"{round(score.tempo_bpm * 0.85)} BPM (rit.)",
                "detail": f"Broaden tempo gracefully into the closing cadence in m.{last_m_obj.measure}.",
                "value": round(score.tempo_bpm * 0.85, 1),
                "confidence": 0.88,
                "status": "proposed",
            }
        )

    # 4. Practical Piano Fingering Cues on wide melodic leaps (>= 7 semitones)
    fingerings: list[dict] = []
    rh_melody = [n for n in score.notes if n.hand == "right" and n.is_melody]
    for i in range(1, len(rh_melody)):
        prev_n = rh_melody[i - 1]
        cur_n = rh_melody[i]
        leap = cur_n.midi - prev_n.midi
        if abs(leap) >= 7 and len(fingerings) < 8:
            hint = "RH 5 on peak" if leap > 0 else "RH 1 thumb-anchor"
            fingerings.append(
                {
                    "id": f"auto-fing-m{cur_n.measure}-{i}",
                    "measure": cur_n.measure,
                    "beat": round(cur_n.beat, 1),
                    "label": hint,
                    "detail": f"{abs(leap)}-semitone melodic {'leap up' if leap > 0 else 'drop'} in m.{cur_n.measure} beat {cur_n.beat:.1f} — prepare hand position early.",
                    "confidence": 0.82,
                    "status": "proposed",
                }
            )

    if ai_pedals or reference_dynamics or reference_tempo:
        projected_xml, _ = apply_refinements_to_musicxml(
            xml_bytes,
            accepted_diffs=[],
            accepted_dynamics=reference_dynamics,
            accepted_pedals=ai_pedals,
            accepted_tempos=reference_tempo,
        )
        projected_parsed = parse_score_bytes(projected_xml, f"{score.title}.musicxml")
        projected_after = judge_sheet_quality(projected_parsed)
    else:
        projected_after = before_quality

    return AutoAnnotationResult(
        ai_pedals=ai_pedals,
        reference_dynamics=reference_dynamics,
        reference_tempo=reference_tempo,
        fingerings=fingerings,
        pedaling_style=pedaling_style,
        rationale=rationale,
        before_quality=before_quality,
        projected_after_quality=projected_after,
    )
