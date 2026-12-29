from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import dataclass

import numpy as np

from .models import ParsedScore, PerformedNote, PerformedPedal
from .score_refiner import DYNAMIC_TO_NORM
from .synth_test_utils import audio_to_wav_bytes, midi_to_hz


@dataclass
class MeasureTiming:
    measure: int
    start_sec: float
    end_sec: float
    expected_dynamic: str | None
    pedal_active: bool
    harmony_label: str
    bpm: float

    def to_dict(self) -> dict:
        return {
            "measure": self.measure,
            "startSec": round(self.start_sec, 3),
            "endSec": round(self.end_sec, 3),
            "expectedDynamic": self.expected_dynamic,
            "pedalActive": self.pedal_active,
            "harmonyLabel": self.harmony_label,
            "bpm": round(self.bpm, 1),
        }


@dataclass
class PreviewPlan:
    notes: list[PerformedNote]
    pedals: list[PerformedPedal]
    measure_timings: list[MeasureTiming]
    duration_sec: float
    used_overlay_pedals: int
    used_overlay_dynamics: int
    used_overlay_tempos: int


def build_preview_plan(
    score: ParsedScore,
    overlays: list[dict] | None = None,
    hands: str = "both",
    apply_overlays: bool = True,
    genre_profile: str = "classical",
) -> PreviewPlan:
    """Build an expressive preview timeline (notes, pedals, and exact bar timings) with optional overlay audition."""
    overlays = overlays or []
    base_bpm = max(40.0, min(220.0, float(score.tempo_bpm or 96.0)))
    valid_measures = {m.measure for m in score.measures}

    # Collect active overlay annotations (visible & not rejected) — supports multiple pedals per bar!
    overlay_dyn_by_m: dict[int, str] = {}
    overlay_ped_beats: dict[int, list[float]] = defaultdict(list)
    overlay_tempo_by_m: dict[int, tuple[float | None, str]] = {}

    if apply_overlays:
        for ov in overlays:
            if not ov.get("visible", True):
                continue
            l_type = ov.get("layerType") or ov.get("layer_type")
            items = ov.get("items") or []
            for item in items:
                if item.get("status") == "rejected":
                    continue
                m_num = int(item.get("measure") or 0)
                if m_num not in valid_measures:
                    continue
                label = str(item.get("label") or "").strip()
                if l_type == "reference_dynamics" and label in DYNAMIC_TO_NORM:
                    overlay_dyn_by_m[m_num] = label
                elif l_type == "ai_pedal":
                    beat_val = max(1.0, float(item.get("beat") or 1.0))
                    if all(abs(beat_val - b) >= 0.45 for b in overlay_ped_beats[m_num]):
                        overlay_ped_beats[m_num].append(beat_val)
                elif l_type == "reference_tempo":
                    val = item.get("value")
                    bpm_num = (
                        float(val) if isinstance(val, (int, float)) and 35 <= val <= 220 else None
                    )
                    overlay_tempo_by_m[m_num] = (bpm_num, label.lower())

    # Compute per-measure tempo curve (persisting explicit a-tempo/BPM updates while keeping rit./accel. local)
    lead_in_sec = 0.14
    measure_starts_sec: dict[int, float] = {}
    measure_ends_sec: dict[int, float] = {}
    measure_bpms: dict[int, float] = {}
    measure_dyn_effective: dict[int, str] = {}
    measure_has_overlay_dyn: set[int] = set()

    cursor_sec = lead_in_sec
    running_dyn = "mf"
    running_base_bpm = base_bpm
    total_measures = max(1, len(score.measures))

    for idx, m in enumerate(score.measures):
        if m.measure in overlay_dyn_by_m:
            running_dyn = overlay_dyn_by_m[m.measure]
            measure_has_overlay_dyn.add(m.measure)
        elif m.expected_dynamic in DYNAMIC_TO_NORM:
            running_dyn = m.expected_dynamic  # type: ignore[assignment]
        measure_dyn_effective[m.measure] = running_dyn

        m_bpm = running_base_bpm
        if m.measure in overlay_tempo_by_m:
            bpm_val, tag = overlay_tempo_by_m[m.measure]
            if "rit." in tag:
                m_bpm = bpm_val if bpm_val is not None else running_base_bpm * 0.86
            elif "accel." in tag:
                m_bpm = bpm_val if bpm_val is not None else running_base_bpm * 1.08
            elif bpm_val is not None:
                running_base_bpm = bpm_val
                m_bpm = running_base_bpm
        elif (
            apply_overlays
            and genre_profile in ("pop_acg", "classical")
            and idx == total_measures - 1
            and total_measures >= 4
        ):
            m_bpm = running_base_bpm * 0.90

        sec_per_q = 60.0 / max(36.0, m_bpm)
        bar_q = max(0.5, float(m.expected_quarters or 4.0))
        bar_dur = bar_q * sec_per_q

        measure_starts_sec[m.measure] = cursor_sec
        measure_ends_sec[m.measure] = cursor_sec + bar_dur
        measure_bpms[m.measure] = m_bpm
        cursor_sec += bar_dur

    measure_by_num = {m.measure: m for m in score.measures}

    def _quarter_to_sec(m_num: int, offset_q: float) -> float:
        m = measure_by_num.get(m_num)
        if m is None:
            return lead_in_sec + offset_q * (60.0 / base_bpm)
        rel_q = max(0.0, offset_q - m.start_quarters)
        sec_per_q = 60.0 / max(36.0, measure_bpms.get(m_num, base_bpm))
        return measure_starts_sec.get(m_num, lead_in_sec) + rel_q * sec_per_q

    # Build expressive note events preserving mid-bar explicit dynamics, crescendo wedges, and melody voicing
    cresc_spans = [
        d for d in score.dynamics if d.marking in ("cresc.", "dim.") and d.end_offset_quarters
    ]
    perf_notes: list[PerformedNote] = []
    for n in score.notes:
        if hands == "right" and n.hand != "right":
            continue
        if hands == "left" and n.hand != "left":
            continue

        onset = _quarter_to_sec(n.measure, n.offset_quarters)
        sec_per_q = 60.0 / max(36.0, measure_bpms.get(n.measure, base_bpm))
        art_scale = (
            0.46
            if "staccato" in n.articulations
            else (0.98 if "legato" in n.articulations or "tenuto" in n.articulations else 0.88)
        )
        dur = max(0.07, n.duration_quarters * sec_per_q * art_scale)

        # If an overlay overrides this measure's dynamic use it; otherwise respect note-level expected dynamic!
        if n.measure in measure_has_overlay_dyn:
            base_norm = DYNAMIC_TO_NORM.get(measure_dyn_effective[n.measure], n.expected_velocity_norm)
        elif n.expected_dynamic in DYNAMIC_TO_NORM:
            base_norm = n.expected_velocity_norm
        else:
            base_norm = DYNAMIC_TO_NORM.get(measure_dyn_effective.get(n.measure, "mf"), 0.58)

        for w in cresc_spans:
            if (
                w.end_offset_quarters
                and w.offset_quarters <= n.offset_quarters <= w.end_offset_quarters
            ):
                span = max(0.5, w.end_offset_quarters - w.offset_quarters)
                prog = max(0.0, min(1.0, (n.offset_quarters - w.offset_quarters) / span))
                base_norm += (0.20 * prog) if w.marking == "cresc." else (-0.18 * prog)

        melody_lift = 11.0 if n.is_melody else (-5.0 if n.hand == "left" else 0.0)
        accent_lift = (
            10.0 if "accent" in n.articulations else (3.0 if abs(n.beat - 1.0) < 0.1 else 0.0)
        )
        vel = 30.0 + max(0.05, min(1.0, base_norm)) * 72.0 + melody_lift + accent_lift
        vel = max(20.0, min(122.0, vel))

        perf_notes.append(
            PerformedNote(midi=n.midi, onset_sec=onset, offset_sec=onset + dur, velocity=vel)
        )

    # Combine explicit score pedals (honoring mid-bar offset_end_quarters) + multi-beat overlay AI pedals
    pedals: list[PerformedPedal] = []
    pedaled_measures: set[int] = set()

    for pm in score.pedal_marks:
        m_s = pm.measure_start
        m_e = pm.measure_end
        p_on = _quarter_to_sec(m_s, pm.offset_start_quarters) + 0.03
        end_from_q = _quarter_to_sec(m_e, pm.offset_end_quarters)
        bar_end_cap = measure_ends_sec.get(m_e, end_from_q) - 0.05
        p_off = max(p_on + 0.25, min(end_from_q, bar_end_cap) if end_from_q > p_on + 0.1 else bar_end_cap)
        pedals.append(PerformedPedal(onset_sec=p_on, offset_sec=p_off, depth=0.92))
        for m_i in range(m_s, m_e + 1):
            pedaled_measures.add(m_i)

    used_ov_pedals = 0
    if apply_overlays:
        for m_num in sorted(overlay_ped_beats.keys()):
            if m_num in pedaled_measures or m_num not in measure_starts_sec:
                continue
            beats = sorted(overlay_ped_beats[m_num])
            sec_per_q = 60.0 / max(36.0, measure_bpms.get(m_num, base_bpm))
            m_start_s = measure_starts_sec[m_num]
            m_end_s = measure_ends_sec[m_num]
            for b_idx, beat_pos in enumerate(beats):
                p_on = m_start_s + max(0.0, beat_pos - 1.0) * sec_per_q + 0.03
                if b_idx + 1 < len(beats):
                    next_onset = m_start_s + max(0.0, beats[b_idx + 1] - 1.0) * sec_per_q
                    p_off = max(p_on + 0.22, next_onset - 0.04)
                else:
                    p_off = max(p_on + 0.22, m_end_s - 0.05)
                pedals.append(PerformedPedal(onset_sec=p_on, offset_sec=p_off, depth=0.90))
                used_ov_pedals += 1
            pedaled_measures.add(m_num)

    timings: list[MeasureTiming] = []
    for m in score.measures:
        timings.append(
            MeasureTiming(
                measure=m.measure,
                start_sec=measure_starts_sec.get(m.measure, lead_in_sec),
                end_sec=measure_ends_sec.get(m.measure, lead_in_sec + 2.0),
                expected_dynamic=measure_dyn_effective.get(m.measure),
                pedal_active=m.measure in pedaled_measures,
                harmony_label=m.harmony_label,
                bpm=measure_bpms.get(m.measure, base_bpm),
            )
        )

    duration_sec = max(
        cursor_sec + 0.75, max((n.offset_sec for n in perf_notes), default=1.0) + 0.75
    )
    return PreviewPlan(
        notes=perf_notes,
        pedals=pedals,
        measure_timings=timings,
        duration_sec=duration_sec,
        used_overlay_pedals=used_ov_pedals,
        used_overlay_dynamics=len(overlay_dyn_by_m),
        used_overlay_tempos=len(overlay_tempo_by_m),
    )


def synthesize_expressive_piano_wav(
    plan: PreviewPlan,
    sample_rate: int = 22050,
) -> bytes:
    """Render warm concert-piano preview WAV with velocity brightness, string inharmonicity, pedal resonance, and fast 6-tap room air."""
    notes = plan.notes
    pedals = plan.pedals
    if not notes:
        return audio_to_wav_bytes(np.zeros(sample_rate, dtype=np.float32), sample_rate)

    tail_sec = 1.15
    max_end = max(plan.duration_sec, max(n.offset_sec for n in notes))
    if pedals:
        max_end = max(max_end, max(p.offset_sec for p in pedals))
    total_samples = max(sample_rate, int((max_end + tail_sec) * sample_rate))
    audio = np.zeros(total_samples, dtype=np.float64)

    for n in notes:
        freq = midi_to_hz(n.midi)
        start_idx = max(0, int(n.onset_sec * sample_rate))

        # Proper interval overlap check: any pedal depressed while the note is sounding catches its strings!
        effective_end = n.offset_sec
        is_pedaled = False
        for p in pedals:
            if n.onset_sec <= p.offset_sec and n.offset_sec >= p.onset_sec:
                effective_end = max(effective_end, p.offset_sec)
                is_pedaled = True

        dur_sec = max(0.06, effective_end - n.onset_sec)
        release_sec = 0.24 if is_pedaled else 0.08
        render_len = min(total_samples - start_idx, int((dur_sec + release_sec) * sample_rate))
        if render_len <= 16:
            continue

        t = np.arange(render_len, dtype=np.float64) / sample_rate
        vel_norm = max(0.05, min(1.0, n.velocity / 127.0))
        amp = (vel_norm ** 1.45) * (0.92 if n.midi >= 60 else 1.0)

        register_scale = 0.55 + 1.15 * max(0.0, min(1.0, (n.midi - 24) / 72.0))
        if is_pedaled:
            register_scale *= 0.72

        inharm_b = 0.00018 * (1.0 + max(0.0, (n.midi - 48) / 40.0))
        brightness = 0.35 + 0.95 * vel_norm
        partials = [
            (1, 1.00, 1.35 * register_scale),
            (2, 0.46 * brightness, 2.30 * register_scale),
            (3, 0.22 * brightness, 3.60 * register_scale),
            (4, 0.11 * (brightness ** 1.2), 5.20 * register_scale),
            (5, 0.055 * (brightness ** 1.4), 7.00 * register_scale),
            (6, 0.025 * (brightness ** 1.5), 9.20 * register_scale),
        ]

        sig = np.zeros(render_len, dtype=np.float64)
        for h_idx, h_amp, h_decay in partials:
            h_freq = freq * h_idx * math.sqrt(1.0 + inharm_b * (h_idx * h_idx))
            if h_freq >= sample_rate * 0.44:
                continue
            if h_idx <= 2:
                sig += (
                    0.55 * h_amp * np.sin(2.0 * math.pi * h_freq * t)
                    + 0.45 * h_amp * np.sin(2.0 * math.pi * (h_freq * 1.0006) * t + 0.25)
                ) * np.exp(-h_decay * t)
            else:
                sig += h_amp * np.sin(2.0 * math.pi * h_freq * t) * np.exp(-h_decay * t)

        hammer_len = min(render_len, int(0.014 * sample_rate))
        if hammer_len > 4:
            ht = t[:hammer_len]
            hammer = (
                0.08
                * vel_norm
                * np.sin(2.0 * math.pi * min(1400.0, freq * 2.5) * ht)
                * np.exp(-260.0 * ht)
            )
            sig[:hammer_len] += hammer

        attack_samples = min(render_len, max(1, int(0.0045 * sample_rate)))
        env = np.ones(render_len, dtype=np.float64)
        env[:attack_samples] = np.linspace(0.0, 1.0, attack_samples) ** 0.7
        rel_start = min(render_len, int(dur_sec * sample_rate))
        if rel_start < render_len:
            env[rel_start:] = np.linspace(1.0, 0.0, render_len - rel_start) ** 2.2

        audio[start_idx : start_idx + render_len] += amp * sig * env

    # Fast O(6 * N) sparse early-reflection tap accumulation (exact match to 6-tap IR, ~1000x faster than np.convolve)
    wet = audio.copy()
    for delay_ms, gain in [(17, 0.14), (33, 0.10), (54, 0.07), (89, 0.045), (142, 0.025)]:
        idx = int(delay_ms * sample_rate / 1000.0)
        if 0 < idx < len(wet):
            wet[idx:] += gain * audio[:-idx]

    peak = float(np.max(np.abs(wet)))
    if peak > 1e-6:
        wet = np.tanh((wet / peak) * 1.15) * 0.88

    return audio_to_wav_bytes(wet.astype(np.float32), sample_rate)
