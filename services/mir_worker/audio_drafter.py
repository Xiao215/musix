from __future__ import annotations

import math
import statistics
from collections import defaultdict
from dataclasses import dataclass

from music21 import (
    chord,
    clef,
    dynamics,
    expressions,
    key,
    metadata,
    meter,
    note,
    pitch,
    stream,
    tempo,
)
from music21.musicxml import m21ToXml

from .audio_transcriber import transcribe_audio_bytes, transcribe_midi_bytes
from .models import PerformedNote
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


def _estimate_tempo_bpm(notes: list[PerformedNote]) -> float:
    """Estimate quarter-note BPM from inter-onset intervals folded into a natural piano tempo band."""
    if len(notes) < 3:
        return 96.0
    onsets = sorted(n.onset_sec for n in notes)
    chord_onsets: list[float] = [onsets[0]]
    for t in onsets[1:]:
        if t - chord_onsets[-1] > 0.055:
            chord_onsets.append(t)

    if len(chord_onsets) < 3:
        return 96.0

    iois = [chord_onsets[i + 1] - chord_onsets[i] for i in range(len(chord_onsets) - 1)]
    valid_iois = [d for d in iois if 0.14 <= d <= 1.8]
    if not valid_iois:
        return 96.0

    folded: list[float] = []
    for d in valid_iois:
        x = d
        while x < 0.36:
            x *= 2.0
        while x > 0.98:
            x *= 0.5
        folded.append(x)

    bins: dict[int, list[float]] = defaultdict(list)
    for x in folded:
        b = int(round(x / 0.025))
        bins[b].append(x)
    best_bin = max(
        bins.keys(),
        key=lambda b: len(bins[b]) + 0.5 * len(bins.get(b - 1, [])) + 0.5 * len(bins.get(b + 1, [])),
    )
    cluster = bins[best_bin] + bins.get(best_bin - 1, []) + bins.get(best_bin + 1, [])
    beat_sec = statistics.median(cluster) if cluster else statistics.median(folded)
    bpm = round(60.0 / max(0.32, min(1.2, beat_sec)))
    return float(max(52, min(168, bpm)))


def _estimate_time_signature(
    notes: list[PerformedNote], beat_sec: float, hint: str | None = None
) -> tuple[str, int]:
    """Detect 3/4 waltz vs 4/4 common meter via downbeat bass/velocity periodicity."""
    if hint in ("3/4", "4/4", "6/8"):
        beats = 3 if hint == "3/4" else (4 if hint == "4/4" else 3)
        return hint, beats

    if len(notes) < 12:
        return "4/4", 4

    t0 = min(n.onset_sec for n in notes)
    beat_energy: dict[int, float] = defaultdict(float)
    for n in notes:
        b_idx = int(round((n.onset_sec - t0) / max(0.2, beat_sec)))
        bass_weight = 2.0 if n.midi < 55 else 1.0
        beat_energy[b_idx] += (n.velocity / 127.0) * bass_weight

    max_b = max(beat_energy.keys()) if beat_energy else 0
    if max_b < 8:
        return "4/4", 4

    score_3 = sum(beat_energy.get(b, 0.0) for b in range(0, max_b + 1, 3)) / max(
        1, (max_b // 3) + 1
    )
    score_4 = sum(beat_energy.get(b, 0.0) for b in range(0, max_b + 1, 4)) / max(
        1, (max_b // 4) + 1
    )

    if score_3 > score_4 * 1.12:
        return "3/4", 3
    return "4/4", 4


def _estimate_key_signature(notes: list[PerformedNote]) -> key.Key:
    """Use Krumhansl-Schmuckler pitch-class profile analysis for musical enharmonic spelling."""
    s = stream.Stream()
    for n in notes:
        dur = max(0.25, min(4.0, n.offset_sec - n.onset_sec))
        s.append(note.Note(n.midi, quarterLength=dur))
    try:
        analyzed = s.analyze("key")
        if isinstance(analyzed, key.Key):
            return analyzed
    except Exception:
        pass
    return key.Key("C")


def _spell_pitch_for_key(midi_val: int, k_obj: key.Key) -> pitch.Pitch:
    """Return a music21 Pitch with exact MIDI equality and enharmonic spelling matching k_obj."""
    scale_pcs = {p.pitchClass: p.name for p in k_obj.pitches}
    octave = (midi_val // 12) - 1
    pc = midi_val % 12
    if pc in scale_pcs:
        p_name = scale_pcs[pc]
    else:
        use_flats = k_obj.sharps < 0
        sharp_names = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"]
        flat_names = ["C", "D-", "D", "E-", "E", "F", "G-", "G", "A-", "A", "B-", "B"]
        p_name = (flat_names if use_flats else sharp_names)[pc]

    p = pitch.Pitch(f"{p_name}{octave}")
    # Guarantee exact MIDI pitch even for boundary enharmonics like B#3 (MIDI 60) or C-4 (MIDI 59)
    while p.midi > midi_val:
        p.octave = (p.octave or octave) - 1
    while p.midi < midi_val:
        p.octave = (p.octave or octave) + 1
    return p


def _split_hands_continuity(
    quantized_events: list[tuple[float, float, int, float]],
) -> tuple[list[tuple[float, float, int, float]], list[tuple[float, float, int, float]]]:
    """Assign each note to RH or LH using chord-aware register continuity around C4 (MIDI 60)."""
    by_onset: dict[float, list[tuple[float, float, int, float]]] = defaultdict(list)
    for ev in quantized_events:
        by_onset[ev[0]].append(ev)

    rh: list[tuple[float, float, int, float]] = []
    lh: list[tuple[float, float, int, float]] = []
    split_point = 60.0

    for onset in sorted(by_onset.keys()):
        group = sorted(by_onset[onset], key=lambda x: x[2])
        if len(group) == 1:
            ev = group[0]
            if ev[2] >= split_point:
                rh.append(ev)
                split_point = 0.85 * split_point + 0.15 * min(64.0, max(56.0, ev[2] - 5.0))
            else:
                lh.append(ev)
                split_point = 0.85 * split_point + 0.15 * min(64.0, max(56.0, ev[2] + 5.0))
        else:
            span = group[-1][2] - group[0][2]
            if span > 12:
                best_cut = 1
                best_score = -999.0
                for cut in range(1, len(group)):
                    gap = group[cut][2] - group[cut - 1][2]
                    mid = 0.5 * (group[cut][2] + group[cut - 1][2])
                    s_val = gap - 0.35 * abs(mid - split_point)
                    if s_val > best_score:
                        best_score = s_val
                        best_cut = cut
                lh.extend(group[:best_cut])
                rh.extend(group[best_cut:])
            else:
                for ev in group:
                    if ev[2] >= split_point:
                        rh.append(ev)
                    else:
                        lh.append(ev)

    return rh, lh


def _select_playable_chord_pitches(
    slot_items: list[tuple[float, int, float]],
    is_right_hand: bool,
    max_voices: int = 4,
    max_span: int = 12,
) -> list[int]:
    """Select up to max_voices simultaneous notes within a human-playable single-hand span (<=12 semitones)."""
    # Deduplicate by MIDI, keeping highest velocity for each pitch
    best_vel_by_midi: dict[int, float] = {}
    for _, mv, vel in slot_items:
        if mv not in best_vel_by_midi or vel > best_vel_by_midi[mv]:
            best_vel_by_midi[mv] = vel

    midis = sorted(best_vel_by_midi.keys())
    if len(midis) <= 1:
        return midis

    # Anchor on the highest prominent melody note (RH) or loudest pitch cluster (LH)
    if is_right_hand:
        max_v = max(best_vel_by_midi.values())
        prominent = [m for m in midis if best_vel_by_midi[m] >= max_v * 0.55]
        anchor = max(prominent) if prominent else midis[-1]
        in_span = [m for m in midis if 0 <= (anchor - m) <= max_span]
    else:
        # Pick the 12-semitone window with highest total velocity weight (drops isolated low sub-harmonic ghosts!)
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

    # Always retain lowest & highest notes in the playable cluster + loudest inner notes
    lo_n, hi_n = in_span[0], in_span[-1]
    inner = sorted(in_span[1:-1], key=lambda m: best_vel_by_midi[m], reverse=True)
    return sorted([lo_n, *inner[: max_voices - 2], hi_n])


def _fill_measure_part(
    events: list[tuple[float, float, int, float]],
    measure_start_q: float,
    beats_per_bar: int,
    k_obj: key.Key,
    m_obj: stream.Measure,
    is_right_hand: bool = True,
) -> int:
    """Pack quantized onset events cleanly into a single music21 Measure with rests and playable chords."""
    by_local_onset: dict[float, list[tuple[float, int, float]]] = defaultdict(list)
    for onset_q, dur_q, midi_val, vel in events:
        local_q = round((onset_q - measure_start_q) * 4.0) / 4.0
        if 0.0 <= local_q < beats_per_bar:
            by_local_onset[local_q].append((dur_q, midi_val, vel))

    if not by_local_onset:
        m_obj.append(note.Rest(quarterLength=float(beats_per_bar)))
        return 0

    sorted_onsets = sorted(by_local_onset.keys())
    cursor = 0.0
    notes_written = 0

    for idx, loc in enumerate(sorted_onsets):
        if loc > cursor + 1e-4:
            gap = round((loc - cursor) * 4.0) / 4.0
            if gap > 0:
                m_obj.append(note.Rest(quarterLength=gap))
                cursor = loc

        next_loc = (
            sorted_onsets[idx + 1] if idx + 1 < len(sorted_onsets) else float(beats_per_bar)
        )
        max_slot = max(0.25, round((next_loc - cursor) * 4.0) / 4.0)
        slot_items = by_local_onset[loc]
        desired_dur = statistics.median([d for d, _, _ in slot_items])
        allowed_durs = [4.0, 3.0, 2.0, 1.5, 1.0, 0.5, 0.25]
        chosen_dur = min(
            (d for d in allowed_durs if d <= max_slot + 1e-4),
            key=lambda d: abs(d - desired_dur),
            default=min(max_slot, 0.25),
        )
        chosen_dur = max(0.25, min(max_slot, chosen_dur))

        unique_midis = _select_playable_chord_pitches(
            slot_items, is_right_hand=is_right_hand, max_voices=4, max_span=12
        )
        spelled = [_spell_pitch_for_key(mv, k_obj) for mv in unique_midis]
        if len(spelled) == 1:
            m_obj.append(note.Note(spelled[0], quarterLength=chosen_dur))
        else:
            m_obj.append(chord.Chord(spelled, quarterLength=chosen_dur))
        notes_written += len(spelled)
        cursor = round((cursor + chosen_dur) * 4.0) / 4.0

    if cursor < beats_per_bar - 1e-4:
        rem = round((beats_per_bar - cursor) * 4.0) / 4.0
        if rem > 0:
            m_obj.append(note.Rest(quarterLength=rem))

    return notes_written


def draft_score_from_audio(
    raw_bytes: bytes,
    filename: str,
    title: str = "",
    composer: str = "",
    time_signature_hint: str | None = None,
) -> AudioDraftResult:
    """Draft a clean, grand-staff canonical MusicXML score directly from solo piano audio or MIDI."""
    lower = filename.lower()
    diagnostics: list[str] = []

    if lower.endswith((".mid", ".midi")):
        notes, pedals, duration_sec = transcribe_midi_bytes(raw_bytes)
        diagnostics.append(
            f"Transcribed {len(notes)} exact MIDI notes and {len(pedals)} pedal "
            f"{'span' if len(pedals) == 1 else 'spans'}."
        )
    else:
        notes, pedals, duration_sec = transcribe_audio_bytes(raw_bytes, filename)
        diagnostics.append(
            f"Polyphonic audio transcriber extracted {len(notes)} note events and "
            f"{len(pedals)} sustain pedal {'span' if len(pedals) == 1 else 'spans'}."
        )

    if not notes:
        raise ValueError("No pitched piano notes were detected in the uploaded audio.")

    bpm = _estimate_tempo_bpm(notes)
    beat_sec = 60.0 / bpm
    ts_str, beats_per_bar = _estimate_time_signature(notes, beat_sec, hint=time_signature_hint)
    k_obj = _estimate_key_signature(notes)
    diagnostics.append(f"Estimated tempo {round(bpm)} BPM, meter {ts_str}, key {k_obj.name}.")

    t0 = min(n.onset_sec for n in notes)
    quantized: list[tuple[float, float, int, float]] = []
    for n in notes:
        onset_q = max(0.0, round(((n.onset_sec - t0) / beat_sec) * 4.0) / 4.0)
        dur_q = max(
            0.25,
            min(float(beats_per_bar), round(((n.offset_sec - n.onset_sec) / beat_sec) * 4.0) / 4.0),
        )
        quantized.append((onset_q, dur_q, n.midi, n.velocity))

    max_q = max(o + d for o, d, _, _ in quantized)
    raw_measure_count = max(1, int(math.ceil(max_q / beats_per_bar)))
    measure_count = min(128, raw_measure_count)
    if raw_measure_count > 128:
        diagnostics.append(
            f"Recording spanned {raw_measure_count} estimated measures; drafted the first 128 measures."
        )

    rh_events, lh_events = _split_hands_continuity(quantized)
    diagnostics.append(
        f"Hand separation assigned {len(rh_events)} right-hand and {len(lh_events)} left-hand events."
    )

    # Device-invariant relative dynamics per measure (flat-velocity safe)
    all_vels = [v for _, _, _, v in quantized]
    vel_lo = min(all_vels) if all_vels else 40.0
    vel_hi = max(all_vels) if all_vels else 100.0
    vels_by_bar: dict[int, list[float]] = defaultdict(list)
    for o_q, _, _, vel in quantized:
        m_idx = int(o_q // beats_per_bar) + 1
        vels_by_bar[m_idx].append(_normalize_velocity(vel, vel_lo, vel_hi))

    # Map detected pedal intervals onto measures only where overlap >= 25% of a bar (avoids barline spill)
    pedal_bars: set[int] = set()
    bar_sec = beats_per_bar * beat_sec
    min_pedal_overlap = max(0.25, bar_sec * 0.25)
    for ped in pedals:
        if ped.offset_sec - ped.onset_sec < 0.25:
            continue
        for m_num in range(1, measure_count + 1):
            b_start = t0 + (m_num - 1) * bar_sec
            b_end = b_start + bar_sec
            ov = min(ped.offset_sec, b_end) - max(ped.onset_sec, b_start)
            if ov >= min_pedal_overlap:
                pedal_bars.add(m_num)

    sc = stream.Score()
    sc.metadata = metadata.Metadata()
    sc.metadata.title = title.strip() or f"Audio Draft — {filename.rsplit('.', 1)[0]}"
    sc.metadata.composer = composer.strip() or "Transcribed by Musix Audio Drafter"

    rh_part = stream.Part(id="RH")
    lh_part = stream.Part(id="LH")
    rh_part.append(clef.TrebleClef())
    lh_part.append(clef.BassClef())

    notes_written = 0
    last_dyn: str | None = None
    for m_num in range(1, measure_count + 1):
        m_start_q = float((m_num - 1) * beats_per_bar)
        m_end_q = float(m_num * beats_per_bar)

        m_rh = stream.Measure(number=m_num)
        m_lh = stream.Measure(number=m_num)
        if m_num == 1:
            m_rh.append(key.Key(k_obj.tonic, k_obj.mode))
            m_lh.append(key.Key(k_obj.tonic, k_obj.mode))
            m_rh.append(meter.TimeSignature(ts_str))
            m_lh.append(meter.TimeSignature(ts_str))
            m_rh.append(tempo.MetronomeMark(number=bpm))

        if m_num in vels_by_bar:
            bar_dyn = _norm_to_dynamic(statistics.mean(vels_by_bar[m_num]))
            if bar_dyn != last_dyn:
                m_rh.append(dynamics.Dynamic(bar_dyn))
                last_dyn = bar_dyn

        bar_rh = [ev for ev in rh_events if m_start_q <= ev[0] < m_end_q]
        bar_lh = [ev for ev in lh_events if m_start_q <= ev[0] < m_end_q]

        notes_written += _fill_measure_part(
            bar_rh, m_start_q, beats_per_bar, k_obj, m_rh, is_right_hand=True
        )
        notes_written += _fill_measure_part(
            bar_lh, m_start_q, beats_per_bar, k_obj, m_lh, is_right_hand=False
        )

        if m_num in pedal_bars:
            m_lh.insert(0.0, expressions.TextExpression("Ped."))
            m_lh.insert(max(0.5, float(beats_per_bar) - 0.5), expressions.TextExpression("*"))

        rh_part.append(m_rh)
        lh_part.append(m_lh)

    sc.insert(0, rh_part)
    sc.insert(0, lh_part)
    xml_bytes = m21ToXml.GeneralObjectExporter(sc).parse()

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
    )
