from __future__ import annotations

import copy
import math
import statistics
import xml.etree.ElementTree as ET
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import numpy as np
from music21 import (
    articulations,
    bar,
    chord,
    clef,
    dynamics,
    expressions,
    key,
    layout,
    metadata,
    meter,
    note,
    pitch,
    stream,
    tempo,
    tie,
)
from music21.musicxml import m21ToXml

from .audio_transcriber import decode_audio_bytes, transcribe_audio_bytes, transcribe_midi_bytes
from .models import PerformedNote, PerformedPedal
from .neural_transcriber import transcribe_audio_neural
from .piano_confidence import (
    LowConfidenceExtractionError,
    assess_audio_precheck,
    assess_transcription_confidence,
)
from .score_parser import parse_score_bytes
from .score_refiner import _norm_to_dynamic, _normalize_velocity, judge_sheet_quality


@dataclass
class AudioDraftResult:
    musicxml_bytes: bytes
    estimated_bpm: float
    estimated_key: str
    estimated_time_signature: str
    notes_drafted: int
    measures_drafted: int
    quality_report: dict
    diagnostics: list[str]
    extraction_confidence: dict | None = None


def _cluster_chord_onsets(
    notes: list[PerformedNote], tol_sec: float = 0.065
) -> list[tuple[float, float]]:
    """Collapse simultaneous chord notes into (onset_sec, total_weight) impulses."""
    if not notes:
        return []
    ordered = sorted(notes, key=lambda n: n.onset_sec)
    clusters: list[list[PerformedNote]] = [[ordered[0]]]
    for n in ordered[1:]:
        if n.onset_sec - clusters[-1][0].onset_sec <= tol_sec:
            clusters[-1].append(n)
        else:
            clusters.append([n])
    out: list[tuple[float, float]] = []
    for grp in clusters:
        t_mean = statistics.median(x.onset_sec for x in grp)
        w = sum((x.velocity / 127.0) * (1.4 if x.midi < 56 else 1.0) for x in grp)
        out.append((t_mean, w))
    return out


def _estimate_local_bpm_from_clusters(
    clusters: list[tuple[float, float]],
    prior_center: float = 94.0,
) -> float:
    """Estimate quarter-note BPM from a slice of chord clusters via rubato-immune local IOI pairs."""
    if len(clusters) < 3:
        return prior_center

    pairs: list[tuple[float, float]] = []
    n_c = len(clusters)
    for i in range(n_c):
        ti, wi = clusters[i]
        for j in range(i + 1, min(n_c, i + 7)):
            dt = clusters[j][0] - ti
            if dt < 0.16:
                continue
            if dt > 2.8:
                break
            wj = clusters[j][1]
            step_w = 1.0 if (j - i) <= 2 else 0.55
            pairs.append((dt, math.sqrt(wi * wj) * step_w))

    if not pairs:
        return prior_center

    best_bpm = prior_center
    best_score = -1e9
    bpm_scores: dict[int, float] = {}
    for bpm in range(56, 156):
        beat = 60.0 / bpm
        score = 0.0
        for dt, w in pairs:
            q = dt / beat
            nearest_half = round(q * 2.0) / 2.0
            if nearest_half < 0.5 or nearest_half > 4.0:
                continue
            err = abs(q - nearest_half)
            if err <= 0.11:
                fit = math.exp(-0.5 * (err / 0.055) ** 2)
                is_whole = abs(nearest_half - round(nearest_half)) < 1e-6
                mult_bonus = (
                    1.35
                    if nearest_half == 1.0
                    else (1.15 if nearest_half in (0.5, 2.0) else (0.95 if is_whole else 0.72))
                )
                score += w * fit * mult_bonus
        prior = math.exp(-0.5 * (math.log2(bpm / prior_center) / 0.42) ** 2)
        total = score * (0.74 + 0.26 * prior)
        bpm_scores[bpm] = total
        if total > best_score:
            best_score = total
            best_bpm = float(bpm)

    # Disambiguate half-time octave errors (e.g. 57 BPM vs 114 BPM in 3/4 waltzes or rubato)
    if best_bpm < 68.0:
        doubled = int(round(best_bpm * 2.0))
        best_2x = max(
            ((b, bpm_scores.get(b, -1e9)) for b in range(max(56, doubled - 3), min(155, doubled + 4))),
            key=lambda x: x[1],
            default=(doubled, -1e9),
        )
        if best_2x[1] >= best_score * 0.84:
            best_bpm = float(best_2x[0])

    return float(max(52.0, min(168.0, round(best_bpm))))


def _build_tempo_segments(
    notes: list[PerformedNote],
    pedals: list[PerformedPedal] | None = None,
) -> tuple[float, float, list[tuple[float, float]]]:
    """Detect initial BPM, t0, and any genuine multi-section tempo changes across the recording.

    Returns (initial_bpm, t0, segments) where each segment is (start_sec, bpm).
    Only introduces a new tempo segment when a window shifts consistently by >= 8% BPM,
    keeping steady pieces single-tempo while honoring real intro->main tempo shifts.
    """
    if len(notes) < 3:
        t0 = min((n.onset_sec for n in notes), default=0.0)
        return 96.0, t0, [(t0, 96.0)]

    clusters = _cluster_chord_onsets(notes)
    if len(clusters) < 3:
        return 96.0, clusters[0][0], [(clusters[0][0], 96.0)]

    t0 = clusters[0][0]
    t_end = clusters[-1][0]
    total_span = t_end - t0

    # Short recordings (< 32s): estimate one clean tempo across the whole excerpt
    if total_span < 32.0 or len(clusters) < 28:
        bpm = _estimate_local_bpm_from_clusters(clusters)
        return bpm, t0, [(t0, bpm)]

    # Evaluate local tempo in ~18-second windows stepping every 12 seconds
    win_sec = 20.0
    step_sec = 12.0
    win_estimates: list[tuple[float, float]] = []
    cur_t = t0
    while cur_t < t_end - 6.0:
        w_clusters = [c for c in clusters if cur_t <= c[0] < cur_t + win_sec]
        if len(w_clusters) >= 8:
            est = _estimate_local_bpm_from_clusters(w_clusters)
            win_estimates.append((cur_t, est))
        cur_t += step_sec

    if not win_estimates:
        bpm = _estimate_local_bpm_from_clusters(clusters)
        return bpm, t0, [(t0, bpm)]

    # Smooth out single-window glitches with a 3-point median, preserving real section steps
    smoothed: list[tuple[float, float]] = []
    for i, (wt, wb) in enumerate(win_estimates):
        if i == 0:
            smoothed.append((wt, wb))
        elif i == len(win_estimates) - 1:
            smoothed.append((wt, wb))
        else:
            med = statistics.median([win_estimates[i - 1][1], wb, win_estimates[i + 1][1]])
            smoothed.append((wt, float(round(med))))

    initial_bpm = smoothed[0][1]
    segments: list[tuple[float, float]] = [(t0, initial_bpm)]
    for wt, wb in smoothed[1:]:
        prev_bpm = segments[-1][1]
        # Avoid false 2x/0.5x jumps; accept genuine musical tempo shifts (8%..38%)
        ratio = wb / max(1.0, prev_bpm)
        if (1.08 <= ratio <= 1.38) or (0.72 <= ratio <= 0.92):
            segments.append((wt, wb))

    return initial_bpm, t0, segments


def _estimate_tempo_and_phase(
    notes: list[PerformedNote], pedals: list[PerformedPedal] | None = None
) -> tuple[float, float]:
    """Return initial quarter-note BPM and start time t0."""
    bpm, t0, _ = _build_tempo_segments(notes, pedals=pedals)
    return bpm, t0


def _estimate_tempo_bpm(notes: list[PerformedNote]) -> float:
    """Backward-compatible wrapper returning estimated quarter-note BPM."""
    bpm, _ = _estimate_tempo_and_phase(notes)
    return bpm


def _estimate_time_signature(
    notes: list[PerformedNote],
    beat_sec: float,
    hint: str | None = None,
    pedals: list[PerformedPedal] | None = None,
) -> tuple[str, int]:
    """Detect 3/4 waltz vs 4/4 common meter via downbeat bass/pedal/velocity periodicity."""
    if hint in ("3/4", "4/4", "6/8"):
        beats = 3 if hint == "3/4" else (4 if hint == "4/4" else 3)
        return hint, beats

    if len(notes) < 12:
        return "4/4", 4

    t0 = min(n.onset_sec for n in notes)
    # Inspect the first ~45 seconds at the initial tempo so later tempo changes don't alias meter
    early_notes = [n for n in notes if n.onset_sec <= t0 + 48.0]
    if len(early_notes) < 12:
        early_notes = notes
    early_pedals = [p for p in (pedals or []) if p.onset_sec <= t0 + 48.0]

    by_beat: dict[int, list[PerformedNote]] = defaultdict(list)
    for n in early_notes:
        b_idx = int(round((n.onset_sec - t0) / max(0.2, beat_sec)))
        by_beat[b_idx].append(n)

    max_b = max(by_beat.keys()) if by_beat else 0
    if max_b < 8:
        return "4/4", 4

    # Score downbeat periodicity via harmonic novelty, bass-register drops, and syncopated pedals
    beat_down: dict[int, float] = defaultdict(float)
    prev_bass: int | None = None
    prev_lh_pcs: set[int] = set()
    for b in range(max_b + 1):
        grp = by_beat.get(b)
        if grp:
            lo = min(x.midi for x in grp)
            lh_pcs = {x.midi % 12 for x in grp if x.midi < 68}
            if lh_pcs and prev_lh_pcs:
                overlap = len(lh_pcs & prev_lh_pcs) / max(1, len(lh_pcs | prev_lh_pcs))
                novelty = 1.0 - overlap
                if novelty >= 0.65:
                    beat_down[b] += 1.6 * novelty
            if lh_pcs:
                prev_lh_pcs = lh_pcs
            if lo < 60:
                if prev_bass is None or lo <= prev_bass - 3:
                    beat_down[b] += 2.6 + max(0.0, (60 - lo) * 0.08)
                elif lo != prev_bass:
                    beat_down[b] += 0.9
                prev_bass = lo

    for p in early_pedals:
        if p.offset_sec - p.onset_sec >= 0.45:
            # Syncopated legato pedal depression (~120ms after chord) belongs to that beat
            b_idx = max(0, int(round((p.onset_sec - 0.12 - t0) / max(0.2, beat_sec))))
            beat_down[b_idx] += 2.2

    def _period_contrast(period: int) -> float:
        vals = [
            sum(beat_down.get(b, 0.0) for b in range(ph, max_b + 1, period))
            / max(1, (max_b - ph) // period + 1)
            for ph in range(period)
        ]
        pk = max(vals)
        others = (sum(vals) - pk) / max(1, period - 1)
        return pk - others

    c3 = _period_contrast(3)
    c4 = _period_contrast(4)

    if c3 > max(0.25, c4 * 1.15):
        return "3/4", 3
    return "4/4", 4


def _estimate_key_signature(notes: list[PerformedNote]) -> key.Key:
    """Use Krumhansl-Schmuckler pitch-class profile analysis and simplify theoretical 7-accidental keys.

    Also resolves parallel major/minor modulations (e.g., opening in G major and modulating to G minor
    in the B-section) by checking whether the opening section overwhelmingly establishes the parallel mode.
    """
    canonical_enharmonics = {
        ("C#", "major"): ("D-", "major"),
        ("A#", "minor"): ("B-", "minor"),
        ("C-", "major"): ("B", "major"),
        ("A-", "minor"): ("G#", "minor"),
        ("D#", "minor"): ("E-", "minor"),
    }

    def _normalize_key(k_in: key.Key) -> key.Key:
        pair = (k_in.tonic.name, k_in.mode)
        if pair in canonical_enharmonics:
            new_tonic, new_mode = canonical_enharmonics[pair]
            return key.Key(new_tonic, new_mode)
        return k_in

    s = stream.Stream()
    for n in notes:
        dur = max(0.25, min(4.0, n.offset_sec - n.onset_sec))
        s.append(note.Note(n.midi, quarterLength=dur))
    try:
        analyzed = s.analyze("key")
        if isinstance(analyzed, key.Key):
            chosen = analyzed
            # If the piece is long enough to modulate (e.g. opening in C minor then modulating to C major
            # or D minor in the second half), check whether the opening ~30% strongly establishes its own
            # tonic key with substantially higher correlation than the modulated global average.
            if len(notes) >= 40:
                t0 = min(n.onset_sec for n in notes)
                t1 = max(n.offset_sec for n in notes)
                span = max(1.0, t1 - t0)
                if span >= 35.0:
                    cutoff = t0 + min(35.0, span * 0.30)
                    open_notes = [n for n in notes if n.onset_sec <= cutoff]
                    if len(open_notes) >= 24:
                        s_open = stream.Stream()
                        for n in open_notes:
                            dur = max(0.25, min(4.0, n.offset_sec - n.onset_sec))
                            s_open.append(note.Note(n.midi, quarterLength=dur))
                        k_open = s_open.analyze("key")
                        if (
                            isinstance(k_open, key.Key)
                            and k_open.correlationCoefficient >= 0.85
                            and k_open.correlationCoefficient > analyzed.correlationCoefficient + 0.05
                        ):
                            chosen = k_open
            return _normalize_key(chosen)
    except Exception:
        pass
    return key.Key("C")


def _spell_pitch_for_key(midi_val: int, k_obj: key.Key) -> pitch.Pitch:
    """Return a music21 Pitch with exact MIDI equality and musical enharmonic spelling for k_obj."""
    scale_pcs = {p.pitchClass: p.name for p in k_obj.pitches}
    octave = (midi_val // 12) - 1
    pc = midi_val % 12
    if pc in scale_pcs:
        p_name = scale_pcs[pc]
    else:
        # In 1-flat (F maj / D min) and 2-flat (Bb maj / G min) keys, the harmonic-minor leading tone
        # of the relative minor (C# in Dm, F# in Gm) is conventionally spelled with a sharp, not a flat.
        rel_minor_pc = (
            k_obj.tonic.pitchClass if k_obj.mode == "minor" else (k_obj.tonic.pitchClass - 3) % 12
        )
        leading_tone_pc = (rel_minor_pc - 1) % 12
        if k_obj.sharps in (-1, -2) and pc == leading_tone_pc:
            use_flats = False
        else:
            use_flats = k_obj.sharps < 0
        sharp_names = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"]
        flat_names = ["C", "D-", "D", "E-", "E", "F", "G-", "G", "A-", "A", "B-", "B"]
        p_name = (flat_names if use_flats else sharp_names)[pc]

    p = pitch.Pitch(f"{p_name}{octave}")
    while p.midi > midi_val:
        p.octave = (p.octave or octave) - 1
    while p.midi < midi_val:
        p.octave = (p.octave or octave) + 1
    return p


def _split_hands_continuity(
    quantized_events: list[tuple[float, float, int, float]],
) -> tuple[list[tuple[float, float, int, float]], list[tuple[float, float, int, float]]]:
    """Assign each note/chord to RH or LH using 1-octave hand span & dual-hand proximity continuity.

    Keeps playable single-hand octaves (e.g. [D2+D3], [C2+C3]) and compact accompaniment triads
    (e.g. [D4+F4+A4]) intact in the anatomically closer hand rather than slicing them across staves.
    """
    by_onset: dict[float, list[tuple[float, float, int, float]]] = defaultdict(list)
    for ev in quantized_events:
        by_onset[ev[0]].append(ev)

    rh: list[tuple[float, float, int, float]] = []
    lh: list[tuple[float, float, int, float]] = []
    lh_anchor = 53.0  # F3 nominal LH center
    rh_anchor = 72.0  # C5 nominal RH center
    last_lh_pitches: set[int] = set()
    last_rh_pitches: set[int] = set()
    last_lh_onset = -99.0
    last_rh_onset = -99.0

    sorted_onsets = sorted(by_onset.keys())
    onset_max_pitch = {o: max(x[2] for x in by_onset[o]) for o in sorted_onsets}
    onset_min_pitch = {o: min(x[2] for x in by_onset[o]) for o in sorted_onsets}

    for o_idx, onset in enumerate(sorted_onsets):
        group = sorted(by_onset[onset], key=lambda x: x[2])
        lo_m = group[0][2]
        hi_m = group[-1][2]
        span = hi_m - lo_m
        max_gap = max((group[i][2] - group[i - 1][2] for i in range(1, len(group))), default=0)

        # Look at local ±2.0 beat context: is the left hand busy in the bass (< Bb3/58), or free in upper register?
        has_active_bass = False
        local_hi = hi_m
        j = o_idx
        while j >= 0 and onset - sorted_onsets[j] <= 2.0:
            oj = sorted_onsets[j]
            if onset_min_pitch[oj] < 58:
                has_active_bass = True
            if onset - oj <= 1.5 and onset_max_pitch[oj] > local_hi:
                local_hi = onset_max_pitch[oj]
            j -= 1
        j = o_idx + 1
        while j < len(sorted_onsets) and sorted_onsets[j] - onset <= 2.0:
            oj = sorted_onsets[j]
            if onset_min_pitch[oj] < 58:
                has_active_bass = True
            if oj - onset <= 1.5 and onset_max_pitch[oj] > local_hi:
                local_hi = onset_max_pitch[oj]
            j += 1

        # Gentle relaxation of anchors toward nominal keyboard centers so idle hands don't stay stuck
        lh_anchor = 0.94 * lh_anchor + 0.06 * (64.0 if not has_active_bass and lo_m >= 60 else 54.0)
        if onset - last_rh_onset >= 2.0:
            rh_anchor = 0.80 * rh_anchor + 0.20 * 68.0
        else:
            rh_anchor = 0.94 * rh_anchor + 0.06 * 72.0

        # A span <= 12 semitones (up to one octave) is comfortably playable by ONE hand unless:
        # 1) wide split between bass & treble, OR
        # 2) high-register two-hand texture (e.g. music-box / treble-clef LH accompaniment under a RH melody
        #    where the lower note + surrounding RH figure exceeds a playable hand span while LH has no bass).
        upper_continues_rh = (
            onset - last_rh_onset <= 1.5
            and bool(last_rh_pitches)
            and (hi_m in last_rh_pitches or min(abs(hi_m - p) for p in last_rh_pitches) <= 3)
        )
        high_register_two_hand = (
            not has_active_bass
            and len(group) >= 2
            and lo_m >= 58
            and (
                (hi_m >= 72 and max_gap >= 6 and (local_hi - lo_m) >= 11)
                or (hi_m >= 72 and max_gap >= 5 and upper_continues_rh and (local_hi - lo_m) >= 8)
                or (len(group) >= 3 and span >= 10 and max_gap >= 5 and (hi_m >= 84 or (hi_m >= 79 and (local_hi - lo_m) >= 14)))
                or (hi_m >= 67 and max_gap >= 7)
            )
        )
        mid_register_bass_melody = (
            len(group) >= 3
            and lo_m < 58
            and hi_m >= 65
            and max_gap >= 7
            and (upper_continues_rh or span >= 10)
        )
        needs_two_hands = (
            span > 12
            or (len(group) >= 3 and max_gap >= 9 and hi_m >= 67 and lo_m < 58)
            or high_register_two_hand
            or mid_register_bass_melody
        )

        if not needs_two_hands:
            center = sum(x[2] for x in group) / len(group)
            grp_pitches = {x[2] for x in group}
            if hi_m <= 57:
                # Strictly below A3 -> always left hand (keeps bass octaves like [C2+C3]/[D2+D3] in bass clef)
                to_rh = False
            elif lo_m >= 74:
                # Strictly above D5 -> always right hand
                to_rh = True
            elif lo_m >= 60 and not has_active_bass and (onset - last_lh_onset) > 3.5:
                # Solo passage at or above Middle C while LH is idle -> keep intact in RH
                to_rh = True
            else:
                # Compare ergonomic proximity to current LH vs RH positions + repeated-chord hand affinity
                lh_repeat = (
                    -4.5
                    if (onset - last_lh_onset <= 3.0 and last_lh_pitches and len(grp_pitches & last_lh_pitches) / len(grp_pitches) >= 0.6)
                    else 0.0
                )
                rh_repeat = (
                    -4.5
                    if (onset - last_rh_onset <= 3.0 and last_rh_pitches and len(grp_pitches & last_rh_pitches) / len(grp_pitches) >= 0.6)
                    else 0.0
                )
                lh_cost = abs(center - lh_anchor) + max(0.0, center - 67.0) * 0.9 + lh_repeat
                rh_cost = abs(center - rh_anchor) + max(0.0, 61.0 - center) * 1.1 + rh_repeat
                to_rh = rh_cost < lh_cost

            if to_rh:
                rh.extend(group)
                rh_anchor = 0.55 * rh_anchor + 0.45 * max(64.0, min(88.0, center))
                last_rh_pitches = grp_pitches
                last_rh_onset = onset
            else:
                lh.extend(group)
                lh_max_anchor = 76.0 if not has_active_bass else 65.0
                lh_anchor = 0.55 * lh_anchor + 0.45 * max(40.0, min(lh_max_anchor, center))
                last_lh_pitches = grp_pitches
                last_lh_onset = onset
        else:
            best_cut = 1
            best_score = -1e9
            high_lh_thresh = 78 if not has_active_bass else 72
            cold_start_high = not has_active_bass and last_lh_onset < 0 and last_rh_onset < 0
            anchor_w = 0.04 if cold_start_high else 0.24
            for cut in range(1, len(group)):
                lh_sub = group[:cut]
                rh_sub = group[cut:]
                gap = rh_sub[0][2] - lh_sub[-1][2]
                lh_c = sum(x[2] for x in lh_sub) / len(lh_sub)
                rh_c = sum(x[2] for x in rh_sub) / len(rh_sub)
                lh_span = lh_sub[-1][2] - lh_sub[0][2]
                rh_span = rh_sub[-1][2] - rh_sub[0][2]
                span_pen = (16.0 if lh_span > 12 else 0.0) + (16.0 if rh_span > 12 else 0.0)
                low_rh_pen = 14.0 if rh_sub[0][2] < 55 else 0.0
                high_lh_pen = 10.0 if lh_sub[-1][2] > high_lh_thresh else 0.0
                s_val = (
                    gap * 1.45
                    - anchor_w * abs(lh_c - lh_anchor)
                    - anchor_w * abs(rh_c - rh_anchor)
                    - span_pen
                    - low_rh_pen
                    - high_lh_pen
                )
                if s_val > best_score:
                    best_score = s_val
                    best_cut = cut
            lh_part_g = group[:best_cut]
            rh_part_g = group[best_cut:]
            lh.extend(lh_part_g)
            rh.extend(rh_part_g)
            lh_c = sum(x[2] for x in lh_part_g) / len(lh_part_g)
            rh_c = sum(x[2] for x in rh_part_g) / len(rh_part_g)
            lh_max_anchor = 76.0 if not has_active_bass else 65.0
            lh_anchor = 0.55 * lh_anchor + 0.45 * max(40.0, min(lh_max_anchor, lh_c))
            rh_anchor = 0.55 * rh_anchor + 0.45 * max(64.0, min(88.0, rh_c))
            last_lh_pitches = {x[2] for x in lh_part_g}
            last_rh_pitches = {x[2] for x in rh_part_g}
            last_lh_onset = onset
            last_rh_onset = onset

    return rh, lh


def _select_playable_chord_pitches(
    slot_items: list[tuple[float, int, float, str | None]],
    is_right_hand: bool,
    max_voices: int = 4,
    max_span: int = 12,
) -> list[int]:
    """Select up to max_voices simultaneous notes within a human-playable single-hand span (<=12 semitones)."""
    best_vel_by_midi: dict[int, float] = {}
    for _, mv, vel, _ in slot_items:
        if mv not in best_vel_by_midi or vel > best_vel_by_midi[mv]:
            best_vel_by_midi[mv] = vel

    midis = sorted(best_vel_by_midi.keys())
    if len(midis) <= 1:
        return midis

    if is_right_hand:
        max_v = max(best_vel_by_midi.values())
        prominent = [m for m in midis if best_vel_by_midi[m] >= max_v * 0.55]
        anchor = max(prominent) if prominent else midis[-1]
        in_span = [m for m in midis if 0 <= (anchor - m) <= max_span]
    else:
        best_window: list[int] = [midis[0]]
        best_weight = -1.0
        for lo in midis:
            win = [m for m in midis if lo <= m <= lo + max_span]
            weight = sum(best_vel_by_midi[m] for m in win)
            if weight > best_weight:
                best_weight = weight
                best_window = win
        in_span = best_window

    if len(in_span) <= max_voices:
        return in_span

    lo_n, hi_n = in_span[0], in_span[-1]
    inner = sorted(in_span[1:-1], key=lambda m: best_vel_by_midi[m], reverse=True)
    return sorted([lo_n, *inner[: max_voices - 2], hi_n])


def _decompose_clean_durations(
    total_q: float,
    cursor: float = 0.0,
    beats_per_bar: int = 4,
    is_rest: bool = False,
) -> list[float]:
    """Split a duration into standard tied notation values honoring Elaine Gould's metric-hierarchy rules.

    Key engraving rules:
    - In 4/4, NEVER hide the invisible middle of the bar (beat 2.0) with a rest (e.g. half rest on beats 2-3
      or dotted-half rest on beats 1-3) or with an off-beat note crossing beat 2.0.
      (Whole note 0..4, dotted-half 0..3, and classic quarter-half-quarter syncopation 1..3 are preserved.)
    - In 3/4, NEVER combine beats 2+3 into a half rest (always two quarter rests).
    - Split off-beat rests or long off-beat notes (>= 1.25q) cleanly at integer beat boundaries.
    """
    valid = [4.0, 3.0, 2.0, 1.5, 1.0, 0.75, 0.5, 0.25]
    start = round(cursor * 4.0) / 4.0
    rem = round(total_q * 4.0) / 4.0
    end = round((start + rem) * 4.0) / 4.0
    if rem < 0.24:
        return [0.25]

    if beats_per_bar == 4:
        if is_rest:
            if abs(start) < 1e-4 and abs(end - 4.0) < 1e-4:
                return [4.0]
            if start < 2.0 - 1e-4 and end > 2.0 + 1e-4:
                return _decompose_clean_durations(
                    2.0 - start, start, 4, True
                ) + _decompose_clean_durations(end - 2.0, 2.0, 4, True)
            # Off-beat rest crossing an integer beat -> complete the current beat first
            frac = round((start - math.floor(start)) * 4.0) / 4.0
            next_beat = math.floor(start) + 1.0
            if frac > 1e-4 and end > next_beat + 1e-4:
                return _decompose_clean_durations(
                    next_beat - start, start, 4, True
                ) + _decompose_clean_durations(end - next_beat, next_beat, 4, True)
        else:
            # Standard 3+3+2 tresillo / bossa dotted-quarter cell (quarter. + quarter. + quarter: 0..1.5, 1.5..3.0, 3.0..4.0)
            # is clearer as a single dotted quarter than a tied eighth+quarter (Elaine Gould p. 163).
            if abs(start - 1.5) < 1e-4 and abs(end - 3.0) < 1e-4:
                return [1.5]
            allowed_mid_crossing = (
                (abs(start) < 1e-4 and abs(end - 4.0) < 1e-4)  # whole note 0..4
                or (abs(start) < 1e-4 and abs(end - 3.0) < 1e-4)  # dotted half 0..3
                or (abs(start - 1.0) < 1e-4 and abs(end - 3.0) < 1e-4)  # classic syncopation 1..3
            )
            if not allowed_mid_crossing and start < 2.0 - 1e-4 and end > 2.0 + 1e-4:
                return _decompose_clean_durations(
                    2.0 - start, start, 4, False
                ) + _decompose_clean_durations(end - 2.0, 2.0, 4, False)
            frac = round((start - math.floor(start)) * 4.0) / 4.0
            next_beat = math.floor(start) + 1.0
            if frac > 1e-4 and rem >= 1.25 - 1e-4 and end > next_beat + 1e-4:
                return _decompose_clean_durations(
                    next_beat - start, start, 4, False
                ) + _decompose_clean_durations(end - next_beat, next_beat, 4, False)
    elif beats_per_bar == 3:
        if is_rest:
            if abs(start) < 1e-4 and abs(end - 3.0) < 1e-4:
                return [3.0]
            if abs(start - 1.0) < 1e-4 and abs(end - 3.0) < 1e-4:
                return [1.0, 1.0]
            frac = round((start - math.floor(start)) * 4.0) / 4.0
            next_beat = math.floor(start) + 1.0
            if frac > 1e-4 and end > next_beat + 1e-4:
                return _decompose_clean_durations(
                    next_beat - start, start, 3, True
                ) + _decompose_clean_durations(end - next_beat, next_beat, 3, True)
        else:
            frac = round((start - math.floor(start)) * 4.0) / 4.0
            next_beat = math.floor(start) + 1.0
            if frac > 1e-4 and rem > 1.0 + 1e-4 and end > next_beat + 1e-4:
                return _decompose_clean_durations(
                    next_beat - start, start, 3, False
                ) + _decompose_clean_durations(end - next_beat, next_beat, 3, False)

    parts: list[float] = []
    # In simple meters (2/4, 3/4, 4/4), Elaine Gould prohibits dotted rests (quarter., eighth.)
    # because they obscure internal beat boundaries; use pure binary rest units instead.
    pick_pool = (
        [4.0, 2.0, 1.0, 0.5, 0.25]
        if (is_rest and beats_per_bar in (2, 3, 4))
        else valid
    )
    for _ in range(6):
        if rem < 0.24:
            break
        pick = next((v for v in pick_pool if v <= rem + 1e-4), 0.25)
        parts.append(pick)
        rem = round((rem - pick) * 4.0) / 4.0
    return parts or [0.25]


def _expand_cross_bar_ties(
    hand_events: list[tuple[float, float, int, float]],
    beats_per_bar: int,
    measure_count: int,
    pedal_bars: set[int] | None = None,
) -> list[tuple[float, float, int, float, str | None]]:
    """Split sustained notes/chords that ring across barlines into tied bar-aligned segments."""
    if not hand_events:
        return []

    # Unify release durations across simultaneous chord tones so tied chords keep all voices intact
    by_onset_raw: dict[float, list[tuple[float, float, int, float]]] = defaultdict(list)
    for ev in hand_events:
        by_onset_raw[ev[0]].append(ev)

    unified_events: list[tuple[float, float, int, float]] = []
    for onset_q in sorted(by_onset_raw.keys()):
        grp = by_onset_raw[onset_q]
        if len(grp) >= 2:
            max_dur = max(x[1] for x in grp)
            for o_q, d_q, mv, vel in grp:
                eff_d = max_dur if d_q >= max_dur * 0.55 else d_q
                unified_events.append((o_q, eff_d, mv, vel))
        else:
            unified_events.extend(grp)

    unique_onsets = sorted(by_onset_raw.keys())
    max_total_q = float(measure_count * beats_per_bar)
    out: list[tuple[float, float, int, float, str | None]] = []

    for onset_q, dur_q, mv, vel in unified_events:
        if onset_q >= max_total_q:
            continue
        next_attack = None
        for uo in unique_onsets:
            if uo > onset_q + 0.01:
                next_attack = uo
                break
        eff_end = min(max_total_q, onset_q + dur_q)
        if next_attack is not None:
            eff_end = min(eff_end, next_attack)
            # Legato/pedal slot fill: if a sustained note reaches >= 62% of the way to the next attack
            # (within 2 bars), extend it cleanly to the next attack so we never leave fake gap rests!
            gap_to_next = next_attack - onset_q
            if gap_to_next <= beats_per_bar * 2 and (eff_end - onset_q) >= gap_to_next * 0.62:
                eff_end = min(max_total_q, next_attack)
        eff_dur = max(0.25, eff_end - onset_q)

        cur = onset_q
        rem = eff_dur
        segments: list[tuple[float, float]] = []
        while rem > 0.24 and cur < max_total_q - 0.01:
            bar_idx = int(cur // beats_per_bar)
            bar_end = float((bar_idx + 1) * beats_per_bar)
            take = min(rem, bar_end - cur)
            # Drop tiny <= 16th-note spillover tails crossing a barline (neural offset jitter)
            # instead of engraving noisy cross-bar 16th-note tie stubs.
            if segments and take <= 0.25 + 1e-4:
                break
            if take >= 0.25:
                segments.append((cur, take))
            cur = bar_end
            rem -= take

        if not segments:
            continue
        if len(segments) == 1:
            out.append((segments[0][0], segments[0][1], mv, vel, None))
        else:
            for s_idx, (seg_start, seg_dur) in enumerate(segments):
                t_type = (
                    "start"
                    if s_idx == 0
                    else ("stop" if s_idx == len(segments) - 1 else "continue")
                )
                out.append((seg_start, seg_dur, mv, vel, t_type))
    return out


def _append_pitched_element(
    m_obj: stream.Measure,
    spelled: list[pitch.Pitch],
    unique_midis: list[int],
    dur_q: float,
    tie_by_midi: dict[int, str],
    staccato: bool = False,
    accent: bool = False,
    arpeggio: bool = False,
) -> None:
    """Append a single Note or Chord with ties and expressive articulations onto a music21 Measure."""
    if len(spelled) == 1:
        el: note.Note | chord.Chord = note.Note(spelled[0], quarterLength=dur_q)
        tt = tie_by_midi.get(unique_midis[0])
        if tt:
            el.tie = tie.Tie(tt)
    else:
        el = chord.Chord(spelled, quarterLength=dur_q)
        for n_sub, mv in zip(el.notes, unique_midis, strict=False):
            tt = tie_by_midi.get(mv)
            if tt:
                n_sub.tie = tie.Tie(tt)
        if arpeggio and len(spelled) >= 3:
            el.expressions.append(expressions.ArpeggioMark("normal"))

    if staccato and not any(t in ("start", "continue", "stop") for t in tie_by_midi.values()):
        el.articulations.append(articulations.Staccato())
    if accent and not any(t in ("continue", "stop") for t in tie_by_midi.values()):
        el.articulations.append(articulations.Accent())

    m_obj.append(el)


def _fill_measure_part(
    events: list[tuple[float, float, int, float, str | None]],
    measure_start_q: float,
    beats_per_bar: int,
    k_obj: key.Key,
    m_obj: stream.Measure,
    is_right_hand: bool = True,
    is_pedaled_bar: bool = False,
    staccato_onsets: set[float] | None = None,
    accent_onsets: set[float] | None = None,
    arpeggio_onsets: set[float] | None = None,
) -> int:
    """Pack quantized onset events cleanly into a single music21 Measure with proper ties & legato durations."""
    by_local_onset: dict[float, list[tuple[float, int, float, str | None]]] = defaultdict(list)
    for onset_q, dur_q, midi_val, vel, tie_type in events:
        local_q = round((onset_q - measure_start_q) * 4.0) / 4.0
        if 0.0 <= local_q < beats_per_bar:
            by_local_onset[local_q].append((dur_q, midi_val, vel, tie_type))

    if not by_local_onset:
        m_obj.append(note.Rest(quarterLength=float(beats_per_bar)))
        return 0

    sorted_onsets = sorted(by_local_onset.keys())
    cursor = 0.0
    notes_written = 0

    for idx, loc in enumerate(sorted_onsets):
        if loc > cursor + 1e-4:
            gap = round((loc - cursor) * 4.0) / 4.0
            for r_part in _decompose_clean_durations(
                gap, cursor=cursor, beats_per_bar=beats_per_bar, is_rest=True
            ):
                m_obj.append(note.Rest(quarterLength=r_part))
            cursor = loc

        next_loc = (
            sorted_onsets[idx + 1] if idx + 1 < len(sorted_onsets) else float(beats_per_bar)
        )
        max_slot = max(0.25, round((next_loc - cursor) * 4.0) / 4.0)
        slot_items = by_local_onset[loc]
        desired_dur = statistics.median([d for d, _, _, _ in slot_items])
        tie_types = {tt for _, _, _, tt in slot_items if tt}
        ties_out = bool(tie_types & {"start", "continue"})

        # Decide target duration:
        # 1. If tying across the barline, ALWAYS fill the entire remaining slot to the barline (no broken ties!)
        # 2. If pedaled or legato (desired >= 45% of max_slot and max_slot <= 2.0), fill max_slot cleanly
        #    so we avoid artificial tiny finger-lift rests between chords/melody notes!
        if ties_out:
            target_dur = max_slot
        elif (is_pedaled_bar and desired_dur >= max_slot * 0.35) or (
            max_slot <= 2.0 and desired_dur >= max_slot * 0.48
        ):
            target_dur = max_slot
        else:
            allowed_durs = [4.0, 3.0, 2.0, 1.5, 1.0, 0.5, 0.25]
            target_dur = min(
                (d for d in allowed_durs if d <= max_slot + 1e-4),
                key=lambda d: abs(d - desired_dur),
                default=min(max_slot, 0.5),
            )
        # Never notate a quick finger-lift on an 8th-aligned slot with >= 0.5q room as a 16th + awkward dotted-8th rest
        if target_dur < 0.5 and max_slot >= 0.5 and abs((loc * 2.0) - round(loc * 2.0)) < 1e-3:
            target_dur = 0.5
        target_dur = max(0.25, min(max_slot, target_dur))

        unique_midis = _select_playable_chord_pitches(
            slot_items, is_right_hand=is_right_hand, max_voices=4, max_span=12
        )
        raw_tie_by_midi: dict[int, str] = {}
        for _, mv, _, tt in slot_items:
            if tt:
                raw_tie_by_midi[mv] = tt

        spelled = [_spell_pitch_for_key(mv, k_obj) for mv in unique_midis]
        dur_parts = _decompose_clean_durations(
            target_dur, cursor=cursor, beats_per_bar=beats_per_bar, is_rest=False
        )
        abs_onset_q = round((measure_start_q + loc) * 4.0) / 4.0
        has_stacc = (
            not is_pedaled_bar
            and target_dur <= 1.0
            and bool(staccato_onsets)
            and abs_onset_q in staccato_onsets
        )
        has_acc = bool(accent_onsets) and abs_onset_q in accent_onsets
        has_arp = len(spelled) >= 3 and bool(arpeggio_onsets) and abs_onset_q in arpeggio_onsets

        if len(dur_parts) == 1:
            # Strip invalid outgoing tie if we didn't actually reach the barline
            reaches_barline = (cursor + dur_parts[0]) >= (beats_per_bar - 1e-4)
            eff_ties: dict[int, str] = {}
            for mv, tt in raw_tie_by_midi.items():
                if tt in ("start", "continue") and not reaches_barline:
                    if tt == "continue":
                        eff_ties[mv] = "stop"
                else:
                    eff_ties[mv] = tt
            _append_pitched_element(
                m_obj,
                spelled,
                unique_midis,
                dur_parts[0],
                eff_ties,
                staccato=has_stacc,
                accent=has_acc,
                arpeggio=has_arp,
            )
        else:
            # Compound slot (e.g. 2.5q -> 2.0q tied to 0.5q) with clean internal + boundary ties!
            reaches_barline = (cursor + sum(dur_parts)) >= (beats_per_bar - 1e-4)
            for p_idx, part_q in enumerate(dur_parts):
                sub_ties: dict[int, str] = {}
                for mv in unique_midis:
                    orig_t = raw_tie_by_midi.get(mv)
                    if p_idx == 0:
                        sub_ties[mv] = "continue" if orig_t in ("stop", "continue") else "start"
                    elif p_idx == len(dur_parts) - 1:
                        if orig_t in ("start", "continue") and reaches_barline:
                            sub_ties[mv] = "continue"
                        else:
                            sub_ties[mv] = "stop"
                    else:
                        sub_ties[mv] = "continue"
                _append_pitched_element(
                    m_obj,
                    spelled,
                    unique_midis,
                    part_q,
                    sub_ties,
                    staccato=False,
                    accent=has_acc if p_idx == 0 else False,
                    arpeggio=has_arp if p_idx == 0 else False,
                )

        notes_written += len(spelled)
        cursor = round((cursor + sum(dur_parts)) * 4.0) / 4.0

    if cursor < beats_per_bar - 1e-4:
        rem = round((beats_per_bar - cursor) * 4.0) / 4.0
        for r_part in _decompose_clean_durations(
            rem, cursor=cursor, beats_per_bar=beats_per_bar, is_rest=True
        ):
            m_obj.append(note.Rest(quarterLength=r_part))

    return notes_written


def _track_beats_and_downbeats_dp(
    attack_groups: list[list[PerformedNote]],
    group_times: list[float],
    tempo_segments: list[tuple[float, float]],
    beats_per_bar: int,
    pedals: list[PerformedPedal] | None = None,
    fps: float = 100.0,
) -> list[float]:
    """Joint Beat & Downbeat Dynamic Programming tracker (Ellis 2007 + Krebs 2013 metrical states).

    Tracks rubato beats directly on symbolic piano note onsets with syncopated-pedal attribution
    and bass-register harmonic downbeat salience so expressive rubato never drifts off barlines.
    """
    if len(attack_groups) < 6 or not group_times:
        return []

    t_start = group_times[0]
    t_end = max(n.offset_sec for grp in attack_groups for n in grp)
    if (t_end - t_start) < 2.5:
        return []

    n_frames = int(math.ceil((t_end - t_start + 2.0) * fps))
    if n_frames > 45000:
        # Cap frame rate on very long (>7 min) recordings to keep DP sub-second
        fps = 50.0
        n_frames = int(math.ceil((t_end - t_start + 2.0) * fps))

    # Syncopated legato pedaling: attribute each pedal depression to the chord struck just before it
    pedal_boost = [0.0] * len(attack_groups)
    for p in pedals or []:
        if p.offset_sec - p.onset_sec < 0.35:
            continue
        best_i: int | None = None
        best_dist = 999.0
        for i, ct in enumerate(group_times):
            dt = p.onset_sec - ct
            if -0.08 <= dt <= 0.30 and abs(dt) < best_dist:
                best_dist = abs(dt)
                best_i = i
        if best_i is not None:
            pedal_boost[best_i] = max(pedal_boost[best_i], 1.0)

    init_bpm = tempo_segments[0][1] if tempo_segments else 96.0
    tau_frames = np.full(n_frames, (60.0 / max(45.0, init_bpm)) * fps, dtype=np.float64)
    for seg_t, seg_bpm in tempo_segments:
        f_idx = max(0, int(round((seg_t - t_start) * fps)))
        if f_idx < n_frames:
            tau_frames[f_idx:] = (60.0 / max(45.0, seg_bpm)) * fps

    onset_sal = np.zeros(n_frames, dtype=np.float64)
    downbeat_sal = np.zeros(n_frames, dtype=np.float64)
    sigma_f = 0.018 * fps
    rad = int(math.ceil(3.0 * sigma_f))
    kernel = np.exp(-0.5 * (np.arange(-rad, rad + 1) / sigma_f) ** 2)

    for i, grp in enumerate(attack_groups):
        ct = group_times[i]
        idx = int(round((ct - t_start) * fps))
        if 0 <= idx < n_frames:
            min_midi = min(x.midi for x in grp)
            prev_min = min(x.midi for x in attack_groups[i - 1]) if i > 0 else 72
            has_bass = min_midi < 60  # Below Middle C (C4)
            has_deep_bass = min_midi < 53
            bass_drop = has_bass and (min_midi <= prev_min - 4)
            vel_sum = sum(x.velocity / 127.0 for x in grp)
            prev_gap = (ct - group_times[i - 1]) if i > 0 else 4.0
            reentry = 1.0 if prev_gap >= 1.35 else 0.0

            w_onset = 1.2 + 0.45 * min(3.0, vel_sum) + (0.6 if has_bass else 0.0)
            w_down = (
                (1.4 if has_bass else 0.0)
                + (0.7 if has_deep_bass else 0.0)
                + (1.4 if bass_drop else 0.0)
                + 2.2 * pedal_boost[i]
                + 2.0 * reentry
            )
            lo = max(0, idx - rad)
            hi = min(n_frames, idx + rad + 1)
            k_sl = kernel[(lo - (idx - rad)) : (hi - (idx - rad))]
            onset_sal[lo:hi] = np.maximum(onset_sal[lo:hi], w_onset * k_sl)
            downbeat_sal[lo:hi] = np.maximum(downbeat_sal[lo:hi], w_down * k_sl)

    pos = onset_sal[onset_sal > 0.2]
    p80 = float(np.percentile(pos, 80)) if len(pos) > 0 else 1.0
    if p80 > 0:
        onset_sal = np.clip(onset_sal / p80 * 2.2, 0.0, 4.2)

    # Gentle empty-space penalty prevents hallucinating phantom beats inside rubato quarter notes
    beat_score = np.where(onset_sal > 0.25, onset_sal, -0.75)

    m_states = max(2, beats_per_bar)
    state_score = np.tile(beat_score, (m_states, 1))
    state_score[0] += downbeat_sal * 1.45
    if m_states == 4:
        state_score[2] += downbeat_sal * 0.22

    dp = np.full((m_states, n_frames), -1e12, dtype=np.float64)
    back = np.full((m_states, n_frames), -1, dtype=np.int32)
    # Allow pieces to start either on a downbeat (state 0, gentle +4.0 prior) OR on a pickup/anacrusis
    # beat (states 1..m_states-1) when harmonic bass drops & pedals consistently land on another phase.
    dp[0, 0] = state_score[0, 0] + 4.0
    for s_init in range(1, m_states):
        dp[s_init, 0] = state_score[s_init, 0]

    # Precompute prefix sum of attack group frames so DP can distinguish a genuine rubato beat
    # (0 or 1 interior attack) from mistakenly stretching 1 beat across >=2 interior 8th-note attacks.
    attack_counts = np.zeros(n_frames + 1, dtype=np.int32)
    for ct in group_times:
        idx = int(round((ct - t_start) * fps))
        if 0 <= idx < n_frames:
            attack_counts[idx + 1] += 1
    cum_attacks = np.cumsum(attack_counts)

    # Asymmetric tempo elasticity: human pianists stretch beats for expressive rubato (up to 1.68*tau),
    # but rarely compress a beat by >18% (< 0.82*tau) — resisting sudden speed-ups prevents DP from
    # jumping onto 16th-note ornaments or syncopated off-beats and creating spurious dotted-8th artifacts.
    for t in range(1, n_frames):
        tau = tau_frames[t]
        d_min = max(10, int(round(tau * 0.82)))
        d_max = int(round(tau * 1.68))
        hi = t - d_min
        if hi < 0:
            continue
        lo = max(0, t - d_max)
        ds = np.arange(t - lo, t - hi - 1, -1, dtype=np.float64)
        log_r = np.log(ds / tau)
        tight = np.where(ds < tau, 46.0, 16.0)
        pen = -tight * (log_r**2)
        # Penalize stretching > 1.20*tau across >= 2 interior attacks (e.g. cramming 3 even 8ths into 1 beat)
        margin = max(4, int(round(0.14 * tau)))
        prev_idxs = np.arange(lo, hi + 1, dtype=np.int32)
        hi_inner = np.maximum(0, t - margin)
        lo_inner = np.minimum(n_frames, prev_idxs + margin + 1)
        interior = np.maximum(0, cum_attacks[hi_inner] - cum_attacks[lo_inner])
        pen -= np.where((ds > 1.20 * tau) & (interior >= 2), 5.5 * (interior - 1), 0.0)
        for m in range(m_states):
            cand = dp[(m - 1) % m_states, lo : hi + 1] + pen
            br = int(np.argmax(cand))
            dp[m, t] = state_score[m, t] + cand[br]
            back[m, t] = lo + br

    last_f = min(n_frames - 1, int(round((group_times[-1] - t_start) * fps)))
    tau_end = tau_frames[last_f]
    win_lo = max(0, last_f - int(round(tau_end * 0.5)))
    win_hi = min(n_frames, last_f + int(round(tau_end * 1.5)))
    sub = dp[:, win_lo:win_hi]
    if sub.size == 0:
        return []
    bf = int(np.argmax(sub))
    cm = bf // sub.shape[1]
    ct_f = win_lo + (bf % sub.shape[1])

    beats_out: list[float] = []
    start_state = 0
    while ct_f >= 0:
        beats_out.append(t_start + ct_f / fps)
        start_state = cm
        ct_f = int(back[cm, ct_f])
        cm = (cm - 1) % m_states
    beats_out.reverse()
    # If the piece opens with a pickup/anacrusis (start_state > 0), prepend virtual leading beats
    # for Measure 1 so the first true harmonic downbeat lands squarely on Measure 2 Beat 1.
    if start_state > 0 and len(beats_out) >= 2:
        lead_dt = max(0.25, min(1.5, beats_out[1] - beats_out[0]))
        prefix = [beats_out[0] - (start_state - k) * lead_dt for k in range(start_state)]
        beats_out = prefix + beats_out
    return beats_out


def _sec_to_beat_coord(sec: float, beats: list[float], fallback_beat_sec: float) -> float:
    """Piecewise-linearly warp wall-clock seconds into continuous beat coordinates."""
    if not beats:
        return 0.0
    if sec <= beats[0]:
        return max(0.0, (sec - beats[0]) / max(0.15, fallback_beat_sec))
    if sec >= beats[-1]:
        tail_dt = (beats[-1] - beats[-2]) if len(beats) >= 2 else fallback_beat_sec
        return (len(beats) - 1) + (sec - beats[-1]) / max(0.15, tail_dt)
    lo, hi = 0, len(beats) - 1
    while lo + 1 < hi:
        mid = (lo + hi) // 2
        if beats[mid] <= sec:
            lo = mid
        else:
            hi = mid
    return lo + (sec - beats[lo]) / max(1e-4, beats[hi] - beats[lo])


def _derive_section_tempos(
    beats: list[float],
    beats_per_bar: int,
    fallback_bpm: float,
) -> tuple[float, dict[int, float]]:
    """Derive stable opening BPM and genuine section tempo changes from tracked beats."""
    n_bars = max(0, (len(beats) - 1) // beats_per_bar)
    if n_bars < 2:
        return round(fallback_bpm), {}

    bar_bpms: list[float] = []
    for b_idx in range(n_bars):
        dt = beats[(b_idx + 1) * beats_per_bar] - beats[b_idx * beats_per_bar]
        if dt > 0.4:
            bar_bpms.append((60.0 * beats_per_bar) / dt)
        else:
            bar_bpms.append(fallback_bpm)

    # Opening tempo from the first 4–8 bars (captures intro tempo accurately without later bleed)
    intro_slice = bar_bpms[: min(8, len(bar_bpms))]
    initial_bpm = float(max(52.0, min(168.0, round(statistics.median(intro_slice)))))

    tempo_changes: dict[int, float] = {}
    if len(bar_bpms) < 12:
        return initial_bpm, tempo_changes

    # Check 4-bar blocks for genuine structural section tempo shifts held across 8 bars.
    # On short single-movement pieces (< 42 bars), require a stronger shift (>= 26%) so natural
    # intro rubato doesn't emit distracting mid-page metronome marks.
    cur_bpm = initial_bpm
    block = 4
    up_thresh = 1.26 if len(bar_bpms) < 42 else 1.18
    down_thresh = 0.78 if len(bar_bpms) < 42 else 0.84
    for start_bar in range(block, max(block, len(bar_bpms) - block * 2 + 1), block):
        blk_med = float(round(statistics.median(bar_bpms[start_bar : start_bar + block])))
        nxt_med = float(
            round(statistics.median(bar_bpms[start_bar + block : start_bar + block * 2]))
        )
        if abs(nxt_med - blk_med) > 0.08 * blk_med:
            continue
        combined_med = float(round(0.5 * (blk_med + nxt_med)))
        ratio = combined_med / max(1.0, cur_bpm)
        if (up_thresh <= ratio <= 1.42) or (0.68 <= ratio <= down_thresh):
            tempo_changes[start_bar + 1] = float(max(52.0, min(168.0, combined_med)))
            cur_bpm = tempo_changes[start_bar + 1]

    return initial_bpm, tempo_changes


def _quantize_notes_adaptive(
    notes: list[PerformedNote],
    t0: float,
    tempo_segments: list[tuple[float, float]],
    beats_per_bar: int,
    pedals: list[PerformedPedal] | None = None,
) -> tuple[
    list[tuple[float, float, int, float]],
    float,
    dict[int, float],
    list[float],
]:
    """Quantize notes using Joint Beat/Downbeat DP warping, local 8th/16th grid, and pedal-extended sustain.

    Returns:
      - quantized events: (onset_q, dur_q, midi, vel)
      - refined initial BPM
      - tempo_changes_by_bar: {bar_num: bpm}
      - tracked beat timestamps (seconds)
    """
    ordered = sorted(notes, key=lambda n: (n.onset_sec, n.midi))

    # Group simultaneous & rolled chord attacks (within 68ms of group start, or ascending roll <=42ms/step up to 115ms)
    attack_groups: list[list[PerformedNote]] = []
    for n in ordered:
        if attack_groups:
            grp = attack_groups[-1]
            dt_start = n.onset_sec - grp[0].onset_sec
            dt_prev = n.onset_sec - grp[-1].onset_sec
            is_rolled_step = (
                dt_start <= 0.115
                and dt_prev <= 0.042
                and n.midi > grp[-1].midi
                and (n.midi - grp[-1].midi) <= 12
            )
            if dt_start <= 0.068 or is_rolled_step:
                grp.append(n)
                continue
        attack_groups.append([n])
    group_times = [statistics.median(x.onset_sec for x in grp) for grp in attack_groups]

    init_bpm = tempo_segments[0][1] if tempo_segments else 96.0
    fallback_beat_sec = 60.0 / max(45.0, init_bpm)

    beats = _track_beats_and_downbeats_dp(
        attack_groups, group_times, tempo_segments, beats_per_bar, pedals=pedals
    )

    if len(beats) >= 4:
        refined_bpm, tempo_changes_by_bar = _derive_section_tempos(beats, beats_per_bar, init_bpm)
        raw_group_beats = [_sec_to_beat_coord(gt, beats, fallback_beat_sec) for gt in group_times]
    else:
        refined_bpm = init_bpm
        tempo_changes_by_bar = {}
        raw_group_beats = [max(0.0, (gt - t0) / fallback_beat_sec) for gt in group_times]

    # Pre-detect genuine rapid 16th-note runs requiring BOTH warped beat interval AND wall-clock speed
    # (prevents steady 8th-note passages from ever collapsing into false 16th-note syncopation during rubato).
    def _seg_beat_sec(sec: float) -> float:
        b_val = init_bpm
        for st, sb in tempo_segments:
            if sec >= st - 0.01:
                b_val = sb
            else:
                break
        return 60.0 / max(45.0, b_val)

    is_fast_run = [False] * len(raw_group_beats)
    for i in range(len(raw_group_beats)):
        fast_neighbors = 0
        for j in range(max(0, i - 2), min(len(raw_group_beats) - 1, i + 2)):
            dq = raw_group_beats[j + 1] - raw_group_beats[j]
            dt_wall = group_times[j + 1] - group_times[j]
            local_b_sec = _seg_beat_sec(group_times[j])
            if 0.14 <= dq <= 0.37 and 0.10 * local_b_sec <= dt_wall <= 0.38 * local_b_sec:
                fast_neighbors += 1
        if fast_neighbors >= 2:
            is_fast_run[i] = True

    active_pedals = [p for p in (pedals or []) if p.offset_sec - p.onset_sec >= 0.35]
    max_sustain_q = float(beats_per_bar * 2)
    quantized: list[tuple[float, float, int, float]] = []

    for g_idx, grp in enumerate(attack_groups):
        grid = 4.0 if is_fast_run[g_idx] else 2.0
        raw_q = max(0.0, raw_group_beats[g_idx])
        snapped_q = round(raw_q * grid) / grid

        for n in grp:
            # Piano physics: an active damper pedal sustains the note acoustically until pedal lift
            # (clipped at the next attack in the same hand during _expand_cross_bar_ties).
            acoustic_off = n.offset_sec
            for p in active_pedals:
                if (p.onset_sec - 0.30) <= n.onset_sec <= (p.offset_sec - 0.12):
                    if p.offset_sec > acoustic_off:
                        acoustic_off = p.offset_sec
                    break
            if len(beats) >= 4:
                end_q = _sec_to_beat_coord(acoustic_off, beats, fallback_beat_sec)
            else:
                end_q = max(0.0, (acoustic_off - t0) / fallback_beat_sec)
            raw_dur_q = max(0.25, end_q - raw_q)
            dur_q = max(1.0 / grid, min(max_sustain_q, round(raw_dur_q * grid) / grid))
            quantized.append((snapped_q, dur_q, n.midi, n.velocity))

    return quantized, refined_bpm, tempo_changes_by_bar, beats


def _extract_expressive_markings(
    notes: list[PerformedNote],
    pedals: list[PerformedPedal],
    tracked_beats: list[float],
    beat_sec: float,
    t0: float,
    rh_raw: list[tuple[float, float, int, float]],
    lh_raw: list[tuple[float, float, int, float]],
    beats_per_bar: int,
) -> tuple[set[float], set[float], set[float], set[float], set[float], set[float]]:
    """Derive staccato, accent, and rolled-chord (arpeggio) onset sets directly from raw audio timings & velocities."""
    # Include quick syncopated half-pedals (>= 0.12s) when guarding against false staccato marks:
    # a note struck while the damper pedal is down rings legato even if the finger lifts early.
    active_pedals = [p for p in pedals if p.offset_sec - p.onset_sec >= 0.12]

    def _is_pedaled(sec: float) -> bool:
        return any((p.onset_sec - 0.20) <= sec <= (p.offset_sec - 0.06) for p in active_pedals)

    # Map raw PerformedNotes onto (snapped_q, midi) buckets so we know true finger durations & roll spreads
    raw_by_key: dict[tuple[float, int], list[PerformedNote]] = defaultdict(list)
    all_vels = [n.velocity for n in notes]
    vel_spread = (max(all_vels) - min(all_vels)) if all_vels else 0.0
    global_med_dur = (
        statistics.median([max(0.02, n.offset_sec - n.onset_sec) for n in notes])
        if notes
        else 0.25
    )

    for n in notes:
        if len(tracked_beats) >= 4:
            bq = _sec_to_beat_coord(n.onset_sec, tracked_beats, beat_sec)
        else:
            bq = max(0.0, (n.onset_sec - t0) / max(0.15, beat_sec))
        sq = round(bq * 4.0) / 4.0
        raw_by_key[(sq, n.midi)].append(n)

    def _analyze_hand(
        hand_events: list[tuple[float, float, int, float]],
    ) -> tuple[set[float], set[float], set[float]]:
        stacc: set[float] = set()
        acc: set[float] = set()
        arp: set[float] = set()
        if not hand_events:
            return stacc, acc, arp

        by_q: dict[float, list[tuple[float, float, int, float]]] = defaultdict(list)
        bar_vels: dict[int, list[float]] = defaultdict(list)
        for ev in hand_events:
            q_key = round(ev[0] * 4.0) / 4.0
            by_q[q_key].append(ev)
            bar_vels[int(q_key // beats_per_bar) + 1].append(ev[3])

        sorted_qs = sorted(by_q.keys())
        for idx, q_key in enumerate(sorted_qs):
            evs = by_q[q_key]
            slot_q = (sorted_qs[idx + 1] - q_key) if idx + 1 < len(sorted_qs) else 1.0
            slot_sec = max(0.12, min(1.5, slot_q * beat_sec))

            matched_raw: list[PerformedNote] = []
            for _, _, mv, _ in evs:
                # Look at exact quantized slot or +/- 0.25q neighbor for rolled chord notes
                for dq in (0.0, -0.25, 0.25):
                    cand = raw_by_key.get((round((q_key + dq) * 4.0) / 4.0, mv))
                    if cand:
                        matched_raw.extend(cand)
                        break

            if matched_raw:
                durs = [max(0.02, r.offset_sec - r.onset_sec) for r in matched_raw]
                med_dur = statistics.median(durs)
                med_onset = statistics.median(r.onset_sec for r in matched_raw)
                # Crisp detached staccato: genuinely short dry release relative to both the slot
                # and the recording's own baseline key-release duration (prevents staccato floods
                # on recordings where neural key-off estimates are uniformly brief under half-pedaling).
                stacc_thresh = min(0.11, slot_sec * 0.28, max(0.045, global_med_dur * 0.65))
                if not _is_pedaled(med_onset) and med_dur <= stacc_thresh and slot_q >= 0.5:
                    stacc.add(q_key)

                # Rolled chord (arpeggiate): >=3 distinct pitches with >=26ms monotonic onset spread
                if len({r.midi for r in matched_raw}) >= 3:
                    by_pitch = sorted(matched_raw, key=lambda r: r.midi)
                    spread = max(r.onset_sec for r in by_pitch) - min(r.onset_sec for r in by_pitch)
                    if 0.026 <= spread <= 0.13 and by_pitch[-1].onset_sec > by_pitch[0].onset_sec + 0.02:
                        arp.add(q_key)

            # Expressive accent: clear velocity peak above local 3-bar neighborhood median
            if vel_spread >= 20.0:
                b_num = int(q_key // beats_per_bar) + 1
                hood_vels: list[float] = []
                for nb in (b_num - 1, b_num, b_num + 1):
                    hood_vels.extend(bar_vels.get(nb, []))
                local_med = statistics.median(hood_vels) if hood_vels else 65.0
                peak_vel = max(ev[3] for ev in evs)
                if peak_vel >= max(82.0, local_med + 17.0):
                    acc.add(q_key)

        return stacc, acc, arp

    rh_s, rh_a, rh_r = _analyze_hand(rh_raw)
    lh_s, lh_a, lh_r = _analyze_hand(lh_raw)
    return rh_s, lh_s, rh_a, lh_a, rh_r, lh_r


def _inject_musicxml_pedals(
    xml_bytes: bytes,
    pedal_spans_q: list[tuple[float, float]],
    beats_per_bar: int,
    measure_count: int,
    tap_pedals_q: list[float] | None = None,
) -> bytes:
    """Inject authentic MusicXML <pedal> brackets (sustained) and standalone Ped. taps into the LH part."""
    if not pedal_spans_q and not tap_pedals_q:
        return xml_bytes

    try:
        root = ET.fromstring(xml_bytes)
    except Exception:
        return xml_bytes

    parts = root.findall("part")
    if not parts:
        return xml_bytes
    lh_part = parts[-1]  # Left hand / bass staff part (or single 2-staff grand-staff Piano part)
    is_two_staff = (lh_part.findtext(".//attributes/staves") or "").strip() == "2"

    # The supplied spans/taps are the authoritative pedal plan: strip any pre-existing <pedal> markings
    # from the target part first so re-injection is idempotent and never stacks duplicate or nested
    # brackets on top of an earlier pass (e.g. pedals already engraved by the drafting pipeline).
    for m_el in lh_part.findall("measure"):
        for d_el in list(m_el.findall("direction")):
            touched = False
            for dt_el in list(d_el.findall("direction-type")):
                if dt_el.find("pedal") is not None:
                    touched = True
                    for p_el in list(dt_el.findall("pedal")):
                        dt_el.remove(p_el)
                    if len(dt_el) == 0:
                        d_el.remove(dt_el)
            if touched and d_el.find("direction-type") is None:
                m_el.remove(d_el)

    # First scan each LH measure's non-chord note onset positions so pedal starts/stops never create
    # zero-width stubs on whole-note measures or dangle after the last note of a bar.
    bar_onsets: dict[int, list[float]] = {}
    divisions_scan = 4.0
    for m_el in lh_part.findall("measure"):
        attr_el = m_el.find("attributes")
        if attr_el is not None:
            div_el = attr_el.find("divisions")
            if div_el is not None and div_el.text:
                try:
                    divisions_scan = max(1.0, float(div_el.text))
                except ValueError:
                    pass
        try:
            m_num = int(m_el.attrib.get("number", "0"))
        except ValueError:
            continue
        cur_q = 0.0
        onsets: list[float] = []
        for ch in m_el:
            tag = ch.tag.split("}")[-1]
            if tag == "backup":
                dur_el = ch.find("duration")
                if dur_el is not None and dur_el.text:
                    try:
                        cur_q = max(0.0, cur_q - float(dur_el.text) / divisions_scan)
                    except ValueError:
                        pass
            elif tag == "forward":
                dur_el = ch.find("duration")
                if dur_el is not None and dur_el.text:
                    try:
                        cur_q += float(dur_el.text) / divisions_scan
                    except ValueError:
                        pass
            elif tag == "note" and ch.find("chord") is None:
                if not is_two_staff or (ch.findtext("staff") or "1").strip() == "2":
                    onsets.append(round(cur_q * 4.0) / 4.0)
                dur_el = ch.find("duration")
                if dur_el is not None and dur_el.text:
                    try:
                        cur_q += float(dur_el.text) / divisions_scan
                    except ValueError:
                        pass
        bar_onsets[m_num] = onsets

    # Resolve adjusted spans first and enforce strict non-overlap + minimum real span width
    # so MusicXML never gets nested <pedal type="start"> tags or 1-beat single-note stubs.
    resolved_spans: list[tuple[int, float, int, float]] = []
    max_total_q = float(measure_count * beats_per_bar)
    for start_q, end_q in pedal_spans_q:
        s_q = max(0.0, min(max_total_q - 0.5, start_q))
        e_q = max(s_q + 1.0, min(max_total_q, end_q))
        s_bar = int(s_q // beats_per_bar) + 1
        s_loc = round((s_q - (s_bar - 1) * beats_per_bar) * 4.0) / 4.0
        if abs(e_q % beats_per_bar) < 1e-4 and e_q > 0:
            e_bar = int(e_q // beats_per_bar)
            e_loc = float(beats_per_bar)
        else:
            e_bar = int(e_q // beats_per_bar) + 1
            e_loc = round((e_q - (e_bar - 1) * beats_per_bar) * 4.0) / 4.0

        # Never dump a pedal START after the last note onset of a measure (e.g., on a whole-note/whole-rest bar):
        # if the span continues into the next bar, start cleanly at beat 0 of the next bar instead.
        s_onsets = bar_onsets.get(s_bar, [0.0])
        last_s_onset = s_onsets[-1] if s_onsets else 0.0
        if s_loc > last_s_onset + 0.05:
            if e_bar > s_bar and s_bar + 1 <= measure_count:
                s_bar += 1
                s_loc = 0.0
            else:
                s_loc = last_s_onset
        else:
            # Find the actual XML note onset >= s_loc where this <pedal start> will be emitted
            actual_s = next((o for o in s_onsets if o >= s_loc - 0.05), last_s_onset)
            s_loc = actual_s

        # Prevent OSMD short-stub brackets: when a pedal STOP lands inside a measure with no later note onset
        # (e.g. a single whole-note/whole-rest bar, or on the exact same onset as START), extend STOP to the
        # right barline (beats_per_bar) so OSMD sets EndsStave=true and draws full width across the bar.
        e_onsets = bar_onsets.get(e_bar, [0.0])
        has_onset_at_or_after_stop = any(o >= e_loc - 0.05 and o > 0.05 for o in e_onsets)
        if e_loc < float(beats_per_bar) - 0.05:
            if (len(e_onsets) <= 1) or (not has_onset_at_or_after_stop) or (e_bar == s_bar and e_loc <= s_loc + 0.5):
                e_loc = float(beats_per_bar)
        # Also if crossing a barline and ending mid-bar in e_bar while s_bar only has 1 note (whole note/rest),
        # extending e_loc to bar end ensures OSMD sets EndsStave=true on the outgoing system segment too.
        if e_bar > s_bar and len(bar_onsets.get(s_bar, [0.0])) <= 1 and e_loc < float(beats_per_bar) - 0.05:
            e_loc = float(beats_per_bar)

        if not (1 <= s_bar <= measure_count and 1 <= e_bar <= measure_count):
            continue

        # Enforce strict monotonicity against the previous resolved span (no nested starts!)
        if resolved_spans:
            _, _, prev_eb, prev_el = resolved_spans[-1]
            if (s_bar, s_loc) < (prev_eb, prev_el):
                if prev_el >= float(beats_per_bar) - 0.05:
                    s_bar = prev_eb + 1
                    s_loc = 0.0
                else:
                    s_bar, s_loc = prev_eb, prev_el
                if s_bar > measure_count:
                    continue
                s_onsets2 = bar_onsets.get(s_bar, [0.0])
                s_loc = next((o for o in s_onsets2 if o >= s_loc - 0.05), s_onsets2[-1] if s_onsets2 else 0.0)

        abs_s = (s_bar - 1) * beats_per_bar + s_loc
        abs_e = (e_bar - 1) * beats_per_bar + e_loc
        if abs_e - abs_s < 1.5 - 1e-4:
            continue
        resolved_spans.append((s_bar, s_loc, e_bar, e_loc))

    # Index start & stop events by (measure_num, local_beat_q, p_type, with_line)
    events_by_bar: dict[int, list[tuple[float, str, bool]]] = defaultdict(list)
    for s_bar, s_loc, e_bar, e_loc in resolved_spans:
        events_by_bar[s_bar].append((s_loc, "start", True))
        events_by_bar[e_bar].append((e_loc, "stop", True))

    for tap_q in tap_pedals_q or []:
        if 0.0 <= tap_q < max_total_q - 0.5:
            t_bar = int(tap_q // beats_per_bar) + 1
            t_loc = round((tap_q - (t_bar - 1) * beats_per_bar) * 4.0) / 4.0
            if 1 <= t_bar <= measure_count:
                events_by_bar[t_bar].append((t_loc, "start", False))
                events_by_bar[t_bar].append((min(float(beats_per_bar), t_loc + 0.5), "stop", False))

    def _make_ped_direction(p_type: str, with_line: bool) -> ET.Element:
        d_el = ET.Element("direction", {"placement": "below"})
        dt_el = ET.SubElement(d_el, "direction-type")
        attrs = {"type": p_type, "line": "yes" if with_line else "no"}
        if p_type == "start":
            attrs["sign"] = "yes"
        elif not with_line:
            attrs["sign"] = "no"
        ET.SubElement(dt_el, "pedal", attrs)
        if is_two_staff:
            st_el = ET.SubElement(d_el, "staff")
            st_el.text = "2"
        return d_el

    divisions = 4.0
    for m_el in lh_part.findall("measure"):
        attr_el = m_el.find("attributes")
        if attr_el is not None:
            div_el = attr_el.find("divisions")
            if div_el is not None and div_el.text:
                try:
                    divisions = max(1.0, float(div_el.text))
                except ValueError:
                    pass
        try:
            m_num = int(m_el.attrib.get("number", "0"))
        except ValueError:
            continue
        bar_evs = events_by_bar.get(m_num)
        if not bar_evs:
            continue

        # Sort: at identical offset, emit 'stop' before 'start' (clean re-pedal!)
        bar_evs.sort(key=lambda x: (x[0], 0 if x[1] == "stop" else 1))

        # Walk children to find exact XML insertion indices corresponding to beat cursor
        children = list(m_el)
        cursor_q = 0.0
        ev_idx = 0
        new_children: list[ET.Element] = []
        for child in children:
            tag = child.tag.split("}")[-1]
            is_target_note = (
                tag == "note"
                and child.find("chord") is None
                and (not is_two_staff or (child.findtext("staff") or "1").strip() == "2")
            )
            if is_target_note:
                while ev_idx < len(bar_evs) and bar_evs[ev_idx][0] <= cursor_q + 0.05:
                    new_children.append(_make_ped_direction(bar_evs[ev_idx][1], bar_evs[ev_idx][2]))
                    ev_idx += 1
            new_children.append(child)
            if tag == "backup":
                dur_el = child.find("duration")
                if dur_el is not None and dur_el.text:
                    try:
                        cursor_q = max(0.0, cursor_q - float(dur_el.text) / divisions)
                    except ValueError:
                        pass
            elif tag == "forward":
                dur_el = child.find("duration")
                if dur_el is not None and dur_el.text:
                    try:
                        cursor_q += float(dur_el.text) / divisions
                    except ValueError:
                        pass
            elif tag == "note" and child.find("chord") is None:
                dur_el = child.find("duration")
                if dur_el is not None and dur_el.text:
                    try:
                        cursor_q += float(dur_el.text) / divisions
                    except ValueError:
                        pass
            elif tag == "barline":
                if new_children and new_children[-1] is child:
                    new_children.pop()
                    while ev_idx < len(bar_evs):
                        new_children.append(_make_ped_direction(bar_evs[ev_idx][1], bar_evs[ev_idx][2]))
                        ev_idx += 1
                    new_children.append(child)

        while ev_idx < len(bar_evs):
            new_children.append(_make_ped_direction(bar_evs[ev_idx][1], bar_evs[ev_idx][2]))
            ev_idx += 1

        m_el[:] = new_children

    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


def _merge_rh_lh_to_piano_grand_staff(xml_bytes: bytes) -> bytes:
    """Convert a 2-part (RH + LH) MusicXML export into a canonical single-part 2-staff Piano Grand Staff.

    Standard piano MusicXML uses ONE <part> with <staves>2</staves>, <clef number="1|2">,
    <staff>1|2</staff>, and <backup> between staves — which engraving engines (OSMD, MuseScore,
    Dorico, Sibelius) render with the authentic curly piano brace '{' instead of an ensemble bracket '['.
    """
    try:
        root = ET.fromstring(xml_bytes)
    except Exception:
        return xml_bytes

    parts = root.findall("part")
    if len(parts) != 2:
        return xml_bytes

    rh_part_el, lh_part_el = parts[0], parts[1]
    rh_measures = rh_part_el.findall("measure")
    lh_measures = lh_part_el.findall("measure")
    if not rh_measures or len(rh_measures) != len(lh_measures):
        return xml_bytes

    # 1. Replace <part-list> with a single canonical Piano <score-part id="P1">
    part_list = root.find("part-list")
    if part_list is not None:
        part_list.clear()
        sp = ET.SubElement(part_list, "score-part", {"id": "P1"})
        pn = ET.SubElement(sp, "part-name")
        pn.text = "Piano"
        pa = ET.SubElement(sp, "part-abbreviation")
        pa.text = "Pno."

    def _tag_name(el: ET.Element) -> str:
        return el.tag.split("}")[-1]

    def _set_note_voice_and_staff(note_el: ET.Element, voice_str: str, staff_str: str, scale: int) -> None:
        if scale != 1:
            dur_el = note_el.find("duration")
            if dur_el is not None and dur_el.text:
                try:
                    dur_el.text = str(int(round(float(dur_el.text) * scale)))
                except ValueError:
                    pass

        # Remove existing voice/staff so we insert them in strict MusicXML DTD order
        for old_tag in ("voice", "staff"):
            old_el = note_el.find(old_tag)
            if old_el is not None:
                note_el.remove(old_el)

        # Insert <voice> right before <type>/<dot>/<accidental>/<stem>/<beam>/<notations>
        voice_el = ET.Element("voice")
        voice_el.text = voice_str
        voice_before = {"type", "dot", "accidental", "time-modification", "stem", "notehead", "beam", "notations", "lyric"}
        v_idx = len(note_el)
        for i, ch in enumerate(note_el):
            if _tag_name(ch) in voice_before:
                v_idx = i
                break
        note_el.insert(v_idx, voice_el)

        # Insert <staff> right before <beam>/<notations>/<lyric>
        staff_el = ET.Element("staff")
        staff_el.text = staff_str
        staff_before = {"beam", "notations", "lyric"}
        s_idx = len(note_el)
        for i, ch in enumerate(note_el):
            if _tag_name(ch) in staff_before:
                s_idx = i
                break
        note_el.insert(s_idx, staff_el)

    def _set_direction_staff(dir_el: ET.Element, staff_str: str) -> None:
        old_st = dir_el.find("staff")
        if old_st is not None:
            dir_el.remove(old_st)
        st_el = ET.Element("staff")
        st_el.text = staff_str
        s_idx = len(dir_el)
        for i, ch in enumerate(dir_el):
            if _tag_name(ch) == "sound":
                s_idx = i
                break
        dir_el.insert(s_idx, st_el)

    def _measure_divisions(m_el: ET.Element, fallback: int) -> int:
        attr = m_el.find("attributes")
        if attr is not None:
            d = attr.findtext("divisions")
            if d:
                try:
                    val = int(round(float(d)))
                    if val > 0:
                        return val
                except ValueError:
                    pass
        return fallback

    merged_part = ET.Element("part", {"id": "P1"})
    rh_div = 1
    lh_div = 1
    last_out_div = 0

    for m_idx, (m_rh, m_lh) in enumerate(zip(rh_measures, lh_measures, strict=True)):
        rh_div = _measure_divisions(m_rh, rh_div)
        lh_div = _measure_divisions(m_lh, lh_div)
        out_div = math.lcm(rh_div, lh_div)
        rh_scale = out_div // rh_div
        lh_scale = out_div // lh_div

        new_m = ET.Element("measure", dict(m_rh.attrib))

        # Build unified <attributes> (preserving key, time, staves=2 on m.1, and numbered clefs 1/2)
        rh_attr = m_rh.find("attributes")
        lh_attr = m_lh.find("attributes")
        need_attr = m_idx == 0 or out_div != last_out_div or rh_attr is not None or lh_attr is not None
        if need_attr:
            new_attr = ET.Element("attributes")
            if m_idx == 0 or out_div != last_out_div:
                d_el = ET.SubElement(new_attr, "divisions")
                d_el.text = str(out_div)
                last_out_div = out_div
            if rh_attr is not None:
                for tag_k in ("key", "time"):
                    el_k = rh_attr.find(tag_k)
                    if el_k is not None:
                        new_attr.append(copy.deepcopy(el_k))
            if m_idx == 0:
                st_cnt = ET.SubElement(new_attr, "staves")
                st_cnt.text = "2"
            # Staff 1 (RH) clef
            if rh_attr is not None:
                for cl in rh_attr.findall("clef"):
                    cl_copy = copy.deepcopy(cl)
                    cl_copy.attrib["number"] = "1"
                    new_attr.append(cl_copy)
            # Staff 2 (LH) clef (opening clef + any mid-piece dynamic clef switches)
            if lh_attr is not None:
                for cl in lh_attr.findall("clef"):
                    cl_copy = copy.deepcopy(cl)
                    cl_copy.attrib["number"] = "2"
                    new_attr.append(cl_copy)
            if len(new_attr) > 0:
                new_m.append(new_attr)

        # Emit Staff 1 (RH) musical content and measure total duration for <backup>
        rh_total_dur = 0
        barlines: list[ET.Element] = []
        for ch in m_rh:
            t = _tag_name(ch)
            if t == "attributes":
                continue
            if t == "barline":
                barlines.append(copy.deepcopy(ch))
                continue
            el_c = copy.deepcopy(ch)
            if t == "note":
                _set_note_voice_and_staff(el_c, "1", "1", rh_scale)
                if el_c.find("chord") is None:
                    d_txt = el_c.findtext("duration")
                    if d_txt:
                        try:
                            rh_total_dur += int(round(float(d_txt)))
                        except ValueError:
                            pass
            elif t == "direction":
                _set_direction_staff(el_c, "1")
                if el_c.find(".//dynamics") is not None:
                    el_c.attrib["placement"] = "below"
            elif t in ("forward", "backup") and rh_scale != 1:
                d_el = el_c.find("duration")
                if d_el is not None and d_el.text:
                    d_el.text = str(int(round(float(d_el.text) * rh_scale)))
            new_m.append(el_c)

        if rh_total_dur > 0:
            bk = ET.SubElement(new_m, "backup")
            bk_d = ET.SubElement(bk, "duration")
            bk_d.text = str(rh_total_dur)

        # Emit Staff 2 (LH) musical content (including injected <pedal> directions)
        for ch in m_lh:
            t = _tag_name(ch)
            if t in ("attributes", "barline"):
                continue
            el_c = copy.deepcopy(ch)
            if t == "note":
                _set_note_voice_and_staff(el_c, "2", "2", lh_scale)
            elif t == "direction":
                _set_direction_staff(el_c, "2")
            elif t in ("forward", "backup") and lh_scale != 1:
                d_el = el_c.find("duration")
                if d_el is not None and d_el.text:
                    d_el.text = str(int(round(float(d_el.text) * lh_scale)))
            new_m.append(el_c)

        for bl in barlines:
            new_m.append(bl)

        merged_part.append(new_m)

    root.remove(rh_part_el)
    root.remove(lh_part_el)
    root.append(merged_part)
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


def _plan_lh_clefs(
    lh_events: list[tuple[float, float, int, float, str | None]],
    beats_per_bar: int,
    measure_count: int,
) -> tuple[bool, dict[int, bool]]:
    """Plan human-readable Left-Hand clef assignments (Treble vs Bass) at the phrase level.

    Engraving rules (Elaine Gould / conservatory piano standard):
    1. Never switch clef on a measure whose opening event is a tied continuation from the previous bar
       (avoids diagonal ties slashing across a clef sign).
    2. Avoid clef whiplash: do not switch Bass -> Treble for brief 1–2 bar excursions around D4–A4
       (<= 3 ledger lines above bass clef). Require either a sustained high-register phrase (>= 3 bars)
       or genuinely extreme bass-clef ledger lines (>= C5 / D5).
    3. Return Treble -> Bass cleanly on the first untied bar that drops below Bb3 (58) or C4 (60) with low median.

    Returns:
      - initial_is_treble: whether measure 1 opens in Treble Clef
      - switches: {measure_num: new_is_treble} for measures > 1 where clef changes
    """
    bar_pitches: dict[int, list[int]] = {}
    bar_starts_tied: dict[int, bool] = {}

    for m_num in range(1, measure_count + 1):
        m_start = float((m_num - 1) * beats_per_bar)
        m_end = float(m_num * beats_per_bar)
        evs = [ev for ev in lh_events if m_start <= ev[0] < m_end]
        if not evs:
            continue
        bar_pitches[m_num] = [ev[2] for ev in evs]
        first_onset = min(ev[0] for ev in evs)
        bar_starts_tied[m_num] = any(
            ev[4] in ("stop", "continue") for ev in evs if abs(ev[0] - first_onset) <= 0.05
        )

    non_empty_bars = sorted(bar_pitches.keys())
    if not non_empty_bars:
        return False, {}

    def _is_comfortable_treble_bar(m_num: int) -> bool:
        ps = bar_pitches[m_num]
        # Elaine Gould p. 306: Treble clef is comfortable down to G3 (55) when the chord/phrase
        # sits around B3/C4 or higher (median >= B3, top >= F#4) rather than stacking ledger lines above bass.
        return (min(ps) >= 60 and max(ps) >= 67) or (
            min(ps) >= 55 and statistics.median(ps) >= 59 and max(ps) >= 66
        )

    def _is_extreme_bass_ledger_bar(m_num: int) -> bool:
        ps = bar_pitches[m_num]
        return min(ps) >= 67 and max(ps) >= 72

    def _needs_bass_return(m_num: int) -> bool:
        ps = bar_pitches[m_num]
        # Stay cleanly in Treble Clef across G3/A3 chords (<= 2 ledger lines below treble);
        # return to Bass Clef once notes genuinely dip below E3 (52) or below G3 with low median (< B3).
        return min(ps) < 52 or (min(ps) < 55 and statistics.median(ps) < 59)

    # 1. Opening clef: open in Treble only if the initial non-empty phrase genuinely lives in treble register
    first_idx = 0
    open_treble_run = 0
    for idx in range(first_idx, min(len(non_empty_bars), first_idx + 4)):
        if _is_comfortable_treble_bar(non_empty_bars[idx]):
            open_treble_run += 1
        else:
            break
    initial_is_treble = (open_treble_run >= 2) or _is_extreme_bass_ledger_bar(non_empty_bars[0])

    switches: dict[int, bool] = {}
    cur_treble = initial_is_treble
    bars_since_switch = 99

    for idx, m_num in enumerate(non_empty_bars):
        if m_num == 1:
            bars_since_switch += 1
            continue
        bars_since_switch += 1

        # Never switch clef mid-tie across a barline!
        if bar_starts_tied.get(m_num, False):
            continue

        ps = bar_pitches[m_num]
        lo_p = min(ps)
        hi_p = max(ps)

        if not cur_treble:
            # Count consecutive upcoming non-empty bars comfortably in treble register
            run_len = 0
            run_max = 0
            extreme_run = 0
            for j in range(idx, min(len(non_empty_bars), idx + 4)):
                mj = non_empty_bars[j]
                pj = bar_pitches[mj]
                if min(pj) >= 62 and max(pj) >= 67:
                    run_len += 1
                    run_max = max(run_max, max(pj))
                    if min(pj) >= 65 and max(pj) >= 72:
                        extreme_run += 1
                else:
                    break

            sustained_high_phrase = run_len >= 3 and run_max >= 70
            sustained_extreme = extreme_run >= 2
            single_unreadable = (lo_p >= 69 and hi_p >= 74) or (
                lo_p >= 60 and hi_p >= 76
            )  # 5+ ledger lines above bass clef (>= A4..D5, or >= C4..E5)

            if (bars_since_switch >= 2 or single_unreadable) and (
                sustained_high_phrase or sustained_extreme or single_unreadable
            ):
                switches[m_num] = True
                cur_treble = True
                bars_since_switch = 0
        else:
            # Currently in Treble Clef: return to Bass when notes drop into bass register.
            # Avoid 1-bar Treble->Bass->Treble clef sandwiches when the bar only dips to D3..F#3 (>= 50)
            # and the very next non-empty bar returns to comfortable treble register.
            next_back_to_treble = (
                idx + 1 < len(non_empty_bars)
                and _is_comfortable_treble_bar(non_empty_bars[idx + 1])
                and lo_p >= 50
            )
            if (
                _needs_bass_return(m_num)
                and not next_back_to_treble
                and (bars_since_switch >= 2 or lo_p < 55)
            ):
                switches[m_num] = False
                cur_treble = False
                bars_since_switch = 0

    return initial_is_treble, switches


_DYNAMIC_SCALE = ("pp", "p", "mp", "mf", "f", "ff")


def _plan_bar_dynamics(
    vels_by_bar: dict[int, list[float]],
    measure_count: int,
) -> dict[int, str]:
    """Plan musical phrase-level dynamics without bar-by-bar dynamic chatter (Elaine Gould p. 102).

    - Always emits the initial dynamic on the opening non-empty measure.
    - Requires either a dramatic contrast (>= 2 levels, e.g. p -> mf) after >= 2 bars,
      or a sustained 1-level shift held for >= 2 consecutive non-empty bars after >= 4 bars.
    """
    non_empty = [m for m in range(1, measure_count + 1) if m in vels_by_bar and vels_by_bar[m]]
    if not non_empty:
        return {}

    raw_dyn: dict[int, str] = {
        m: _norm_to_dynamic(statistics.mean(vels_by_bar[m])) for m in non_empty
    }
    level_idx = {name: i for i, name in enumerate(_DYNAMIC_SCALE)}

    planned: dict[int, str] = {}
    first_m = non_empty[0]
    cur_dyn = raw_dyn[first_m]
    planned[first_m] = cur_dyn
    last_emitted_m = first_m

    for i in range(1, len(non_empty)):
        m_num = non_empty[i]
        cand = raw_dyn[m_num]
        if cand == cur_dyn:
            continue
        cur_i = level_idx.get(cur_dyn, 2)
        cand_i = level_idx.get(cand, 2)
        jump = abs(cand_i - cur_i)
        bars_elapsed = m_num - last_emitted_m

        if jump >= 2 and bars_elapsed >= 2:
            planned[m_num] = cand
            cur_dyn = cand
            last_emitted_m = m_num
        elif bars_elapsed >= 4 and i + 1 < len(non_empty):
            nxt_cand = raw_dyn[non_empty[i + 1]]
            nxt_i = level_idx.get(nxt_cand, 2)
            # Confirm next non-empty bar stays on the same side of the previous dynamic level
            if (cand_i > cur_i and nxt_i >= cand_i) or (cand_i < cur_i and nxt_i <= cand_i):
                planned[m_num] = cand
                cur_dyn = cand
                last_emitted_m = m_num

    return planned


def _plan_rh_ottava(
    rh_events: list[tuple[float, float, int, float, str | None]],
    beats_per_bar: int,
    measure_count: int,
) -> list[tuple[int, int]]:
    """Plan phrase-level Right-Hand 8va spans for sustained high treble passages (Gould pp. 28-31).

    Returns list of inclusive (start_bar, end_bar) spans.
    - Never opens or closes an 8va bracket mid-tie across a barline.
    - Requires either >= 2 consecutive bars comfortably in the 8va register (min >= D5, max >= D6,
      peak >= F#6 / 4 ledger lines) or a single bar entirely >= C6 peaking >= A6 (5 ledger lines).
    """
    bar_pitches: dict[int, list[int]] = {}
    bar_starts_tied: dict[int, bool] = {}

    for m_num in range(1, measure_count + 1):
        m_start = float((m_num - 1) * beats_per_bar)
        m_end = float(m_num * beats_per_bar)
        evs = [ev for ev in rh_events if m_start <= ev[0] < m_end]
        if not evs:
            continue
        bar_pitches[m_num] = [ev[2] for ev in evs]
        first_onset = min(ev[0] for ev in evs)
        bar_starts_tied[m_num] = any(
            ev[4] in ("stop", "continue") for ev in evs if abs(ev[0] - first_onset) <= 0.05
        )

    non_empty = sorted(bar_pitches.keys())
    if not non_empty:
        return []

    spans: list[tuple[int, int]] = []
    idx = 0
    while idx < len(non_empty):
        m_start = non_empty[idx]
        if bar_starts_tied.get(m_start, False):
            idx += 1
            continue

        ps = bar_pitches[m_start]
        if not (min(ps) >= 72 and max(ps) >= 86):
            idx += 1
            continue

        # Measure how long the high treble passage sustains without dropping below C5 (72)
        end_idx = idx
        peak = max(ps)
        while end_idx + 1 < len(non_empty):
            nxt_m = non_empty[end_idx + 1]
            if nxt_m - non_empty[end_idx] > 2:
                break
            nps = bar_pitches[nxt_m]
            # Never keep 8va active over a bar containing notes < C5 (72), even on a tied release,
            # because notes below C5 under 8va are engraved on unreadable low ledger lines below treble.
            if min(nps) >= 72 and (bar_starts_tied.get(nxt_m, False) or max(nps) >= 81):
                end_idx += 1
                peak = max(peak, max(nps))
            else:
                break

        run_len = end_idx - idx + 1
        qualifies_multi = run_len >= 2 and peak >= 90  # >= F#6 (4+ ledger lines above treble)
        qualifies_single = run_len == 1 and min(ps) >= 84 and max(ps) >= 93  # all >= C6, peak >= A6
        if qualifies_multi or qualifies_single:
            spans.append((non_empty[idx], non_empty[end_idx]))
            idx = end_idx + 1
        else:
            idx += 1

    return spans


def _inject_musicxml_ottava(xml_bytes: bytes, ottava_spans: list[tuple[int, int]]) -> bytes:
    """Inject MusicXML 8va <octave-shift> brackets on Staff 1 while keeping exact sounding <pitch>."""
    if not ottava_spans:
        return xml_bytes
    try:
        root = ET.fromstring(xml_bytes)
    except Exception:
        return xml_bytes

    parts = root.findall("part")
    if not parts:
        return xml_bytes
    target_part = parts[0]

    measures_by_num: dict[int, ET.Element] = {}
    for m_idx, m_el in enumerate(target_part.findall("measure")):
        try:
            m_num = int(m_el.attrib.get("number", str(m_idx + 1)))
        except ValueError:
            m_num = m_idx + 1
        measures_by_num[m_num] = m_el

    def _make_shift_dir(shift_type: str) -> ET.Element:
        d = ET.Element("direction", {"placement": "above"})
        dt = ET.SubElement(d, "direction-type")
        ET.SubElement(dt, "octave-shift", {"type": shift_type, "size": "8"})
        st = ET.SubElement(d, "staff")
        st.text = "1"
        return d

    for start_bar, end_bar in ottava_spans:
        m_start = measures_by_num.get(start_bar)
        m_end = measures_by_num.get(end_bar)
        if m_start is None or m_end is None:
            continue

        # Insert 8va start immediately before the first Staff-1 note in start_bar
        insert_idx = None
        for idx, ch in enumerate(list(m_start)):
            tag = ch.tag.split("}")[-1]
            if tag == "note" and (ch.findtext("staff") or "1").strip() == "1":
                insert_idx = idx
                break
        if insert_idx is None:
            continue
        m_start.insert(insert_idx, _make_shift_dir("down"))

        # Insert 8va stop immediately after the last Staff-1 note in end_bar (before <backup>)
        last_s1_idx = None
        for idx, ch in enumerate(list(m_end)):
            tag = ch.tag.split("}")[-1]
            if tag == "note" and (ch.findtext("staff") or "1").strip() == "1":
                last_s1_idx = idx
        if last_s1_idx is not None:
            m_end.insert(last_s1_idx + 1, _make_shift_dir("stop"))
        else:
            m_end.append(_make_shift_dir("stop"))

    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


_DIATONIC_STEP_IDX = {"C": 0, "D": 1, "E": 2, "F": 3, "G": 4, "A": 5, "B": 6}


def _apply_gould_stem_directions(
    part: stream.Part,
    initial_is_treble: bool = True,
    ottava_bars: set[int] | None = None,
) -> None:
    """Apply Elaine Gould's furthest-from-middle-line stem rule across single notes, chords, and beams.

    - Single notes / chords: furthest notehead from middle line (B4 in treble, D3 in bass) decides;
      notes on or equidistant around the middle line default to stem down.
    - Beamed groups: the note furthest from the middle line across the whole beam group decides,
      preventing music21's default heuristic from pushing high treble beams above the staff.
    - Inside 8va measures, uses exact written visual staff position (1 octave = 7 diatonic steps lower).
    """
    cur_mid = 34 if initial_is_treble else 22  # B4 = 4*7+6 = 34 (Treble), D3 = 3*7+1 = 22 (Bass)
    oct_bars = ottava_bars or set()

    def _diatonic_positions(el: note.Note | chord.Chord, shift_oct: int = 0) -> list[int]:
        pitches = [el.pitch] if isinstance(el, note.Note) else list(el.pitches)
        out: list[int] = []
        for p in pitches:
            step_i = _DIATONIC_STEP_IDX.get(p.step, 0)
            oct_i = (p.octave if p.octave is not None else 4) - shift_oct
            out.append(oct_i * 7 + step_i)
        return out

    def _choose_dir(
        elements: list[note.Note | chord.Chord], mid_line: int, shift_oct: int = 0
    ) -> str:
        positions: list[int] = []
        for el in elements:
            positions.extend(_diatonic_positions(el, shift_oct=shift_oct))
        if not positions:
            return "down"
        max_above = max(pos - mid_line for pos in positions)
        max_below = max(mid_line - pos for pos in positions)
        if max_above > max_below:
            return "down"
        if max_below > max_above:
            return "up"
        above_cnt = sum(1 for pos in positions if pos > mid_line)
        below_cnt = sum(1 for pos in positions if pos < mid_line)
        return "up" if below_cnt > above_cnt else "down"

    for m_obj in part.getElementsByClass(stream.Measure):
        for cl in m_obj.getElementsByClass(clef.Clef):
            if isinstance(cl, clef.TrebleClef):
                cur_mid = 34
            elif isinstance(cl, clef.BassClef):
                cur_mid = 22

        m_num = int(m_obj.number) if m_obj.number is not None else 0
        shift_oct = 1 if m_num in oct_bars else 0

        beam_grp: list[note.Note | chord.Chord] = []
        for el in m_obj.notesAndRests:
            if not isinstance(el, (note.Note, chord.Chord)):
                if beam_grp:
                    d_str = _choose_dir(beam_grp, cur_mid, shift_oct=shift_oct)
                    for b_el in beam_grp:
                        b_el.stemDirection = d_str
                    beam_grp = []
                continue

            if float(el.quarterLength) >= 4.0:
                if beam_grp:
                    d_str = _choose_dir(beam_grp, cur_mid, shift_oct=shift_oct)
                    for b_el in beam_grp:
                        b_el.stemDirection = d_str
                    beam_grp = []
                continue

            b1 = el.beams.getByNumber(1) if el.beams and len(el.beams.beamsList) > 0 else None
            b_type = b1.type if b1 is not None else None
            if b_type == "start":
                if beam_grp:
                    d_str = _choose_dir(beam_grp, cur_mid, shift_oct=shift_oct)
                    for b_el in beam_grp:
                        b_el.stemDirection = d_str
                beam_grp = [el]
            elif b_type == "continue" and beam_grp:
                beam_grp.append(el)
            elif b_type == "stop" and beam_grp:
                beam_grp.append(el)
                d_str = _choose_dir(beam_grp, cur_mid, shift_oct=shift_oct)
                for b_el in beam_grp:
                    b_el.stemDirection = d_str
                beam_grp = []
            else:
                if beam_grp:
                    d_str = _choose_dir(beam_grp, cur_mid, shift_oct=shift_oct)
                    for b_el in beam_grp:
                        b_el.stemDirection = d_str
                    beam_grp = []
                el.stemDirection = _choose_dir([el], cur_mid, shift_oct=shift_oct)

        if beam_grp:
            d_str = _choose_dir(beam_grp, cur_mid, shift_oct=shift_oct)
            for b_el in beam_grp:
                b_el.stemDirection = d_str


def _configure_concert_time_signature(ts_str: str) -> meter.TimeSignature:
    """Create a music21 TimeSignature with Elaine Gould concert beaming rules.

    - In 4/4: group 8th notes by half-bar (beats 1-2 | 3-4) and subdivide 16th-note secondary beams
      cleanly at every quarter-note beat; NEVER beam across the middle of the bar (beat 2 -> 3).
    - In 3/4: group beams cleanly by quarter-note beat (1 | 2 | 3).
    """
    ts_obj = meter.TimeSignature(ts_str)
    if ts_str == "4/4":
        ts_obj.beamSequence.partition(["1/2", "1/2"])
        ts_obj.beamSequence[0] = ts_obj.beamSequence[0].subdivide(2)
        ts_obj.beamSequence[1] = ts_obj.beamSequence[1].subdivide(2)
    elif ts_str == "3/4":
        ts_obj.beamSequence.partition(["1/4", "1/4", "1/4"])
    return ts_obj


def _trim_trailing_pedal_decay(
    quantized: list[tuple[float, float, int, float]],
    beats_per_bar: int,
) -> tuple[list[tuple[float, float, int, float]], int]:
    """Prevent final sustain-pedal decay tails from inventing phantom trailing bars of tied whole notes.

    When a pianist holds the final note/chord with the sustain pedal down into silence (final fermata /
    laissez vibrer), standard piano engraving closes cleanly at the end of the final struck measure rather
    than appending 2-3 empty trailing bars of tied whole notes.
    """
    if not quantized:
        return quantized, 1
    last_onset_q = max(o for o, _, _, _ in quantized)
    last_onset_bar = int(last_onset_q // beats_per_bar) + 1
    bar_end_q = float(last_onset_bar * beats_per_bar)

    # Allow 1 extra resolution bar only if the final attack starts on the very last beat of the bar
    # (anacrusis/pickup) and genuinely sustains >= 2.5 beats across the barline.
    local_last = last_onset_q - float((last_onset_bar - 1) * beats_per_bar)
    max_tail_end = max(o + d for o, d, _, _ in quantized)
    if local_last >= float(beats_per_bar) - 1.0 - 1e-4 and (max_tail_end - bar_end_q) >= 2.5:
        cap_q = bar_end_q + float(beats_per_bar)
        raw_measure_count = last_onset_bar + 1
    else:
        cap_q = bar_end_q
        raw_measure_count = last_onset_bar

    trimmed = [
        (o, max(0.25, min(d, cap_q - o)), mv, vel)
        for o, d, mv, vel in quantized
        if o < cap_q - 1e-4
    ]
    return trimmed, max(1, raw_measure_count)


def draft_score_from_audio(
    raw_bytes: bytes,
    filename: str,
    title: str = "",
    composer: str = "",
    time_signature_hint: str | None = None,
    on_progress: Callable[[dict[str, Any]], None] | None = None,
    allow_low_confidence: bool = False,
) -> AudioDraftResult:
    """Draft a clean, grand-staff canonical MusicXML score directly from solo piano audio or MIDI."""
    lower = filename.lower()
    diagnostics: list[str] = []
    decoded_audio: np.ndarray | None = None
    decoded_sr: int = 0
    confidence_dict: dict | None = None

    def _emit(payload: dict[str, Any]) -> None:
        if on_progress is not None:
            try:
                on_progress(payload)
            except Exception:
                pass

    if lower.endswith((".mid", ".midi")):
        notes, pedals, duration_sec = transcribe_midi_bytes(raw_bytes)
        diagnostics.append(
            f"Transcribed {len(notes)} exact MIDI notes and {len(pedals)} pedal "
            f"{'span' if len(pedals) == 1 else 'spans'}."
        )
    else:
        # Fast (<150ms) solo-piano acoustic pre-screen before running neural transcription
        try:
            decoded_audio, decoded_sr = decode_audio_bytes(raw_bytes, filename)
        except Exception:
            decoded_audio, decoded_sr = None, 0

        if decoded_audio is not None and decoded_sr > 0:
            pre_conf = assess_audio_precheck(decoded_audio, decoded_sr)
            if pre_conf.should_reject and not allow_low_confidence:
                raise LowConfidenceExtractionError(pre_conf)
            if pre_conf.level == "medium":
                _emit({"type": "confidence", "confidence": pre_conf.to_dict()})

        if on_progress is not None:
            def _handle_chunk(chunk_info: dict[str, Any]) -> None:
                _emit({"type": "chunk", **chunk_info})

            try:
                neural_res = transcribe_audio_neural(raw_bytes, filename, on_chunk=_handle_chunk)
            except TypeError:
                neural_res = transcribe_audio_neural(raw_bytes, filename)
        else:
            neural_res = transcribe_audio_neural(raw_bytes, filename)
        if neural_res is not None:
            notes, pedals, duration_sec, engine_label = neural_res
            diagnostics.append(
                f"{engine_label} neural transcriber extracted {len(notes)} piano notes and "
                f"{len(pedals)} sustain pedal {'span' if len(pedals) == 1 else 'spans'}."
            )
        else:
            notes, pedals, duration_sec = transcribe_audio_bytes(raw_bytes, filename)
            diagnostics.append(
                f"Polyphonic audio transcriber extracted {len(notes)} note events and "
                f"{len(pedals)} sustain pedal {'span' if len(pedals) == 1 else 'spans'}."
            )

        if decoded_audio is not None and decoded_sr > 0 and notes:
            post_conf = assess_transcription_confidence(
                notes,
                duration_sec,
                audio=decoded_audio,
                sr=decoded_sr,
                symbolic_signals_calibrated=neural_res is not None,
            )
            confidence_dict = post_conf.to_dict()
            _emit({"type": "confidence", "confidence": confidence_dict})
            if post_conf.should_reject and not allow_low_confidence:
                raise LowConfidenceExtractionError(post_conf)
            if post_conf.level != "high":
                diagnostics.append(post_conf.summary)

    if not notes:
        raise ValueError("No pitched piano notes were detected in the uploaded audio.")

    _emit({"type": "stage", "stage": "analyzing", "label": "Detecting key, meter & beat grid...", "progress": 0.85})
    bpm, t0, tempo_segments = _build_tempo_segments(notes, pedals=pedals)
    beat_sec = 60.0 / bpm
    ts_str, beats_per_bar = _estimate_time_signature(
        notes, beat_sec, hint=time_signature_hint, pedals=pedals
    )
    k_obj = _estimate_key_signature(notes)
    diagnostics.append(f"Estimated tempo {round(bpm)} BPM, meter {ts_str}, key {k_obj.name}.")

    quantized, bpm, tempo_changes_by_bar, tracked_beats = _quantize_notes_adaptive(
        notes, t0, tempo_segments, beats_per_bar, pedals=pedals
    )
    beat_sec = 60.0 / max(45.0, bpm)
    diagnostics[-1] = f"Estimated tempo {round(bpm)} BPM, meter {ts_str}, key {k_obj.name}."

    quantized, raw_measure_count = _trim_trailing_pedal_decay(quantized, beats_per_bar)
    measure_count = min(200, raw_measure_count)
    _emit(
        {
            "type": "stats",
            "stage": "engraving",
            "label": "Engraving grand-staff sheet...",
            "progress": 0.92,
            "estimatedKey": k_obj.name,
            "estimatedBpm": round(bpm),
            "estimatedTimeSignature": ts_str,
            "measuresDrafted": measure_count,
            "notesTotal": len(notes),
        }
    )
    if raw_measure_count > 200:
        diagnostics.append(
            f"Recording spanned {raw_measure_count} estimated measures; drafted the first 200 measures."
        )

    # Map detected sustain pedals cleanly into beat-warped harmonic spans.
    # Filter out <0.55s / <1.5-beat micro-blips (which neural models often trigger on loud dry staccato notes),
    # and snap sustained brackets cleanly onto harmonic bar / half-bar boundaries.
    pedal_bars: set[int] = set()
    pedal_spans_q: list[tuple[float, float]] = []
    tap_pedals_q: list[float] = []
    max_total_q = float(measure_count * beats_per_bar)
    half_bar_step = 2.0 if beats_per_bar == 4 else float(beats_per_bar)

    def _snap_pedal_boundary(val_q: float) -> float:
        nearest_bar = round(val_q / beats_per_bar) * beats_per_bar
        if abs(val_q - nearest_bar) <= 0.65:
            return float(nearest_bar)
        nearest_half = round(val_q / half_bar_step) * half_bar_step
        if abs(val_q - nearest_half) <= 0.55:
            return float(nearest_half)
        return float(round(val_q))

    for ped in pedals:
        p_dur = ped.offset_sec - ped.onset_sec
        if p_dur < 0.55:
            continue
        if len(tracked_beats) >= 4:
            s_q = _sec_to_beat_coord(ped.onset_sec, tracked_beats, beat_sec)
            e_q = _sec_to_beat_coord(ped.offset_sec, tracked_beats, beat_sec)
        else:
            s_q = max(0.0, (ped.onset_sec - t0) / beat_sec)
            e_q = max(s_q + 0.5, (ped.offset_sec - t0) / beat_sec)

        if (e_q - s_q) < 1.35:
            continue

        s_q = _snap_pedal_boundary(s_q)
        e_q = _snap_pedal_boundary(e_q)
        if e_q <= s_q:
            e_q = s_q + half_bar_step
        if s_q >= max_total_q:
            continue
        e_q = min(max_total_q, e_q)
        if e_q - s_q >= 1.5:
            # Skip pedal spans that cover no sounding notes in either hand
            has_notes_in_span = any(s_q - 0.5 <= o_q < e_q - 0.05 for o_q, _, _, _ in quantized)
            if not has_notes_in_span:
                continue
            if pedal_spans_q and s_q < pedal_spans_q[-1][1]:
                # Trim overlap cleanly so re-pedals never collide or produce tiny stubs
                prev_s, _ = pedal_spans_q[-1]
                if s_q - prev_s >= 1.5:
                    pedal_spans_q[-1] = (prev_s, s_q)
                else:
                    # Merge closely overlapping short re-pedals into one clean span
                    pedal_spans_q[-1] = (prev_s, max(pedal_spans_q[-1][1], e_q))
                    continue
            pedal_spans_q.append((s_q, e_q))
            b_lo = int(s_q // beats_per_bar) + 1
            b_hi = int(max(s_q, e_q - 0.01) // beats_per_bar) + 1
            for bm in range(b_lo, min(measure_count, b_hi) + 1):
                pedal_bars.add(bm)

    rh_raw, lh_raw = _split_hands_continuity(quantized)
    # Prevent physically impossible same-beat identical-MIDI key collisions across RH & LH
    rh_keys = {(round(o * 4.0) / 4.0, mv): vel for o, _, mv, vel in rh_raw}
    lh_keys = {(round(o * 4.0) / 4.0, mv): vel for o, _, mv, vel in lh_raw}
    shared_keys = set(rh_keys.keys()) & set(lh_keys.keys())
    if shared_keys:
        keep_in_rh = {k for k in shared_keys if k[1] >= 60}
        rh_raw = [
            ev for ev in rh_raw if (round(ev[0] * 4.0) / 4.0, ev[2]) not in (shared_keys - keep_in_rh)
        ]
        lh_raw = [
            ev for ev in lh_raw if (round(ev[0] * 4.0) / 4.0, ev[2]) not in keep_in_rh
        ]
    rh_stacc, lh_stacc, rh_acc, lh_acc, rh_arp, lh_arp = _extract_expressive_markings(
        notes, pedals, tracked_beats, beat_sec, t0, rh_raw, lh_raw, beats_per_bar
    )
    rh_events = _expand_cross_bar_ties(rh_raw, beats_per_bar, measure_count, pedal_bars=pedal_bars)
    lh_events = _expand_cross_bar_ties(lh_raw, beats_per_bar, measure_count, pedal_bars=pedal_bars)
    diagnostics.append(
        f"Hand separation assigned {len(rh_raw)} right-hand and {len(lh_raw)} left-hand events."
    )

    all_vels = [v for _, _, _, v in quantized]
    if all_vels:
        p05 = float(np.percentile(all_vels, 5))
        p95 = float(np.percentile(all_vels, 95))
        # Anchor dynamic normalization with physical MIDI bounds so a gentle piece (p95 ~ 75)
        # doesn't get stretched to 'f'/'ff' and a single ghost note (vel ~ 12) doesn't skew the floor.
        vel_lo = max(20.0, min(p05, 36.0))
        vel_hi = max(96.0, p95)
    else:
        vel_lo, vel_hi = 36.0, 96.0
    vels_by_bar: dict[int, list[float]] = defaultdict(list)
    for o_q, _, _, vel in quantized:
        m_idx = int(o_q // beats_per_bar) + 1
        vels_by_bar[m_idx].append(_normalize_velocity(vel, vel_lo, vel_hi))

    rh_ottava_spans = _plan_rh_ottava(rh_events, beats_per_bar, measure_count)
    rh_ottava_bars = {m for s, e in rh_ottava_spans for m in range(s, e + 1)}
    # Never place a mid-piece metronome mark inside an active 8va span where it collides with the 8va line
    tempo_changes_by_bar = {
        m_k: t_v for m_k, t_v in tempo_changes_by_bar.items() if m_k not in rh_ottava_bars
    }

    sc = stream.Score()
    sc.metadata = metadata.Metadata()
    sc.metadata.title = title.strip() or f"Audio Draft — {filename.rsplit('.', 1)[0]}"
    sc.metadata.composer = composer.strip() or "Transcribed by Musix"

    rh_part = stream.Part(id="RH")
    lh_part = stream.Part(id="LH")
    rh_part.append(clef.TrebleClef())

    # Plan phrase-level Left-Hand clef assignments (never mid-tie, no 1-bar clef whiplash)
    lh_initial_treble, lh_clef_switches = _plan_lh_clefs(lh_events, beats_per_bar, measure_count)
    lh_part.append(clef.TrebleClef() if lh_initial_treble else clef.BassClef())

    notes_written = 0
    bar_dynamics = _plan_bar_dynamics(vels_by_bar, measure_count)
    for m_num in range(1, measure_count + 1):
        m_start_q = float((m_num - 1) * beats_per_bar)
        m_end_q = float(m_num * beats_per_bar)

        m_rh = stream.Measure(number=m_num)
        m_lh = stream.Measure(number=m_num)
        if m_num == 1:
            m_rh.append(key.Key(k_obj.tonic, k_obj.mode))
            m_lh.append(key.Key(k_obj.tonic, k_obj.mode))
            m_rh.append(_configure_concert_time_signature(ts_str))
            m_lh.append(_configure_concert_time_signature(ts_str))
            m_rh.append(tempo.MetronomeMark(number=bpm))
        elif m_num in tempo_changes_by_bar:
            m_rh.append(tempo.MetronomeMark(number=tempo_changes_by_bar[m_num]))

        if m_num in bar_dynamics:
            m_rh.append(dynamics.Dynamic(bar_dynamics[m_num]))

        bar_rh = [ev for ev in rh_events if m_start_q <= ev[0] < m_end_q]
        bar_lh = [ev for ev in lh_events if m_start_q <= ev[0] < m_end_q]
        is_ped = m_num in pedal_bars

        if m_num in lh_clef_switches:
            m_lh.append(clef.TrebleClef() if lh_clef_switches[m_num] else clef.BassClef())

        notes_written += _fill_measure_part(
            bar_rh,
            m_start_q,
            beats_per_bar,
            k_obj,
            m_rh,
            is_right_hand=True,
            is_pedaled_bar=is_ped,
            staccato_onsets=rh_stacc,
            accent_onsets=rh_acc,
            arpeggio_onsets=rh_arp,
        )
        notes_written += _fill_measure_part(
            bar_lh,
            m_start_q,
            beats_per_bar,
            k_obj,
            m_lh,
            is_right_hand=False,
            is_pedaled_bar=is_ped,
            staccato_onsets=lh_stacc,
            accent_onsets=lh_acc,
            arpeggio_onsets=lh_arp,
        )

        if m_num == measure_count:
            m_rh.rightBarline = bar.Barline("final")
            m_lh.rightBarline = bar.Barline("final")

        rh_part.append(m_rh)
        lh_part.append(m_lh)

    for p_beam, init_tr, oct_b in (
        (rh_part, True, rh_ottava_bars),
        (lh_part, lh_initial_treble, None),
    ):
        try:
            p_beam.makeBeams(inPlace=True, setStemDirections=False)
            _apply_gould_stem_directions(p_beam, initial_is_treble=init_tr, ottava_bars=oct_b)
        except Exception:
            pass

    sc.insert(0, rh_part)
    sc.insert(0, lh_part)
    sc.insert(
        0,
        layout.StaffGroup(
            [rh_part, lh_part],
            name="Piano",
            abbreviation="Pno.",
            symbol="brace",
            barTogether=True,
        ),
    )
    xml_bytes = m21ToXml.GeneralObjectExporter(sc).parse()
    xml_bytes = _inject_musicxml_pedals(
        xml_bytes, pedal_spans_q, beats_per_bar, measure_count, tap_pedals_q=tap_pedals_q
    )
    xml_bytes = _merge_rh_lh_to_piano_grand_staff(xml_bytes)
    xml_bytes = _inject_musicxml_ottava(xml_bytes, rh_ottava_spans)

    parsed = parse_score_bytes(xml_bytes, f"{sc.metadata.title}.musicxml")
    quality_report = judge_sheet_quality(
        parsed,
        reference_notes=notes,
        reference_pedals=pedals,
        reference_duration_sec=duration_sec,
    )

    return AudioDraftResult(
        musicxml_bytes=xml_bytes,
        estimated_bpm=bpm,
        estimated_key=k_obj.name,
        estimated_time_signature=ts_str,
        notes_drafted=notes_written,
        measures_drafted=measure_count,
        quality_report=quality_report,
        diagnostics=diagnostics,
        extraction_confidence=confidence_dict,
    )
