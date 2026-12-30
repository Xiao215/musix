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
        else:
            # Gentle concert rubato: subtle phrase breathing across 4-bar phrases & cadence tapering
            if genre_profile in ("classical", "pop_acg") and total_measures >= 4:
                if idx == total_measures - 1:
                    m_bpm = running_base_bpm * 0.86
                elif idx == total_measures - 2:
                    m_bpm = running_base_bpm * 0.94
                elif total_measures >= 8:
                    phrase_pos = idx % 4
                    # Subtle agogic swell in mid-phrase (bars 2-3), gentle breath at bar 4 cadence
                    phrase_scale = (0.985, 1.015, 1.01, 0.965)[phrase_pos]
                    m_bpm = running_base_bpm * phrase_scale

        sec_per_q = 60.0 / max(36.0, m_bpm)
        # Honor actual measure span (critical for pickup/anacrusis bars like Chopin Op. 9 No. 1 m.1!)
        if idx + 1 < total_measures:
            next_start = float(score.measures[idx + 1].start_quarters)
            span_q = next_start - float(m.start_quarters)
            bar_q = span_q if 0.25 <= span_q <= max(12.0, float(m.expected_quarters or 4.0) * 1.5) else max(0.5, float(m.expected_quarters or 4.0))
        else:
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

    # Build expressive note events preserving mid-bar explicit dynamics, crescendo wedges,
    # true concert piano hand voicing (singing RH melody, warm LH bass root, hushed LH inner arpeggios),
    # portato vs staccato articulation, and subtle melodic phrasing.
    cresc_spans = [
        d for d in score.dynamics if d.marking in ("cresc.", "dim.") and d.end_offset_quarters
    ]
    lh_bass_by_halfbar: dict[tuple[int, int], int] = {}
    for n in score.notes:
        if n.hand == "left":
            m_obj = measure_by_num.get(n.measure)
            half_len = max(1.5, (m_obj.expected_quarters if m_obj else 4.0) * 0.5)
            half_idx = int(max(0.0, n.beat - 1.0) // half_len)
            key_hb = (n.measure, half_idx)
            if key_hb not in lh_bass_by_halfbar or n.midi < lh_bass_by_halfbar[key_hb]:
                lh_bass_by_halfbar[key_hb] = n.midi

    melody_midis = [n.midi for n in score.notes if n.is_melody]
    melody_center = (sum(melody_midis) / len(melody_midis)) if melody_midis else 72.0

    # Pre-index consecutive grace notes preceding the same (hand, beat) so multi-note grace runs
    # flick cleanly one-by-one right before the principal beat instead of crashing onto the chord!
    grace_groups: dict[tuple[str, int], list[int]] = defaultdict(list)
    for idx_n, n in enumerate(score.notes):
        if "grace" in n.articulations:
            grace_groups[(n.hand, round(n.offset_quarters * 20))].append(idx_n)
    grace_pre_offset_sec: dict[int, float] = {}
    for idxs in grace_groups.values():
        count = len(idxs)
        step = 0.072 if count == 1 else 0.058
        for pos, note_idx in enumerate(idxs):
            grace_pre_offset_sec[note_idx] = (count - pos) * step

    perf_notes: list[PerformedNote] = []
    for idx_n, n in enumerate(score.notes):
        if hands == "right" and n.hand != "right":
            continue
        if hands == "left" and n.hand != "left":
            continue

        is_grace = "grace" in n.articulations
        onset = _quarter_to_sec(n.measure, n.offset_quarters)
        sec_per_q = 60.0 / max(36.0, measure_bpms.get(n.measure, base_bpm))

        if is_grace:
            pre_shift = grace_pre_offset_sec.get(idx_n, 0.072)
            onset = max(0.02, onset - pre_shift)
            dur = min(0.11, max(0.065, pre_shift * 1.15))
        else:
            has_stacc = "staccato" in n.articulations
            has_legato = "legato" in n.articulations or "tenuto" in n.articulations
            if has_stacc and has_legato:
                # Portato (dot under slur — e.g. Chopin Nocturne m.2): singing detached touch, not dry staccato
                art_scale = 0.80
            elif has_stacc:
                art_scale = 0.52
            elif has_legato:
                art_scale = 1.05
            else:
                art_scale = 0.95
            dur = max(0.08, n.duration_quarters * sec_per_q * art_scale)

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

        # Concert voicing: singing melody on top, warm bass anchor, velvet hushed inner accompaniment
        if is_grace:
            # Delicate ornamental flick slightly softer than the principal melody note it leads into
            voicing_shift = 4.0 if n.hand == "right" else -10.0
        elif n.is_melody:
            contour_shape = max(-4.0, min(6.0, (n.midi - melody_center) * 0.45))
            voicing_shift = 13.0 + contour_shape
            # Tiny expressive cantabile rubato breathing on lyrical melody notes (<= 10ms)
            if genre_profile == "classical" and n.duration_quarters >= 0.75:
                onset += 0.008
        elif n.hand == "left":
            m_obj = measure_by_num.get(n.measure)
            half_len = max(1.5, (m_obj.expected_quarters if m_obj else 4.0) * 0.5)
            half_idx = int(max(0.0, n.beat - 1.0) // half_len)
            is_bass_root = lh_bass_by_halfbar.get((n.measure, half_idx)) == n.midi
            voicing_shift = -5.0 if is_bass_root else -16.0
        else:
            # Right-hand inner chord tones tucked cleanly under melody
            voicing_shift = -6.0

        accent_lift = (
            10.0
            if "accent" in n.articulations
            else (
                2.5
                if not is_grace and abs(n.beat - 1.0) < 0.1 and (n.is_melody or n.hand == "left")
                else 0.0
            )
        )
        vel = 28.0 + max(0.05, min(1.0, base_norm)) * 70.0 + voicing_shift + accent_lift
        vel = max(18.0, min(120.0, vel))

        perf_notes.append(
            PerformedNote(midi=n.midi, onset_sec=onset, offset_sec=onset + dur, velocity=vel)
        )

    # Combine explicit score pedals (honoring exact mid-bar offset_start/end_quarters) + overlay AI pedals
    pedals: list[PerformedPedal] = []
    pedaled_measures: set[int] = set()

    for pm in score.pedal_marks:
        m_s = pm.measure_start
        m_e = pm.measure_end
        p_on = _quarter_to_sec(m_s, pm.offset_start_quarters) + 0.025
        end_from_q = _quarter_to_sec(m_e, pm.offset_end_quarters)
        bar_end_cap = measure_ends_sec.get(m_e, end_from_q) - 0.04
        p_off = max(p_on + 0.18, min(end_from_q - 0.03, bar_end_cap) if end_from_q > p_on + 0.1 else bar_end_cap)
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
        amp = (vel_norm ** 1.40) * (0.90 if n.midi >= 60 else 1.05)

        # Register-dependent decay & harmonic richness (bass strings sing longer with richer upper partials)
        reg_pos = max(0.0, min(1.0, (n.midi - 24) / 72.0))
        register_scale = 0.48 + 1.25 * reg_pos
        if is_pedaled:
            register_scale *= 0.68

        inharm_b = 0.00014 * (1.0 + max(0.0, (n.midi - 48) / 36.0))
        brightness = 0.30 + 0.95 * (vel_norm ** 0.9)
        max_partials = 10 if n.midi < 54 else (8 if n.midi < 72 else 5)

        sig = np.zeros(render_len, dtype=np.float64)
        for h_idx in range(1, max_partials + 1):
            h_freq = freq * h_idx * math.sqrt(1.0 + inharm_b * (h_idx * h_idx))
            if h_freq >= sample_rate * 0.43:
                break
            # Natural piano spectral rolloff: bass notes have a strong 2nd/3rd partial, treble is purer
            if h_idx == 1:
                h_amp = 0.85 if n.midi < 44 else 1.0
            else:
                h_amp = (brightness ** (0.7 + 0.22 * h_idx)) / (h_idx ** (1.35 + 0.35 * reg_pos))
            # Two-stage piano decay: fast prompt attack + slow warm singing aftersound
            fast_d = (1.6 + 1.45 * (h_idx - 1)) * register_scale
            slow_d = (0.38 + 0.48 * (h_idx - 1)) * register_scale
            decay_env = 0.58 * np.exp(-fast_d * t) + 0.42 * np.exp(-slow_d * t)

            if h_idx <= 3:
                # 3-string unison chorus detuning for warm concert-grand shimmer
                sig += (
                    0.46 * h_amp * np.sin(2.0 * math.pi * h_freq * t)
                    + 0.32 * h_amp * np.sin(2.0 * math.pi * (h_freq * 1.00045) * t + 0.31)
                    + 0.22 * h_amp * np.sin(2.0 * math.pi * (h_freq * 0.99962) * t + 0.77)
                ) * decay_env
            else:
                sig += h_amp * np.sin(2.0 * math.pi * h_freq * t + 0.19 * h_idx) * decay_env

        # Soft woody felt-hammer thump (deterministic low-passed noise burst instead of a metallic sine beep)
        hammer_len = min(render_len, int(0.016 * sample_rate))
        if hammer_len > 6:
            ht = t[:hammer_len]
            rng = np.random.default_rng(n.midi * 97 + start_idx)
            raw_noise = rng.standard_normal(hammer_len)
            # Smooth 5-point moving average acts as a warm low-pass felt filter
            felt = np.convolve(raw_noise, np.array([0.1, 0.2, 0.4, 0.2, 0.1]), mode="same")
            sig[:hammer_len] += 0.055 * vel_norm * felt * np.exp(-240.0 * ht)

        attack_samples = min(render_len, max(1, int(0.0055 * sample_rate)))
        env = np.ones(render_len, dtype=np.float64)
        env[:attack_samples] = np.linspace(0.0, 1.0, attack_samples) ** 0.75
        rel_start = min(render_len, int(dur_sec * sample_rate))
        if rel_start < render_len:
            env[rel_start:] = np.linspace(1.0, 0.0, render_len - rel_start) ** 2.4

        audio[start_idx : start_idx + render_len] += amp * sig * env

    # Lush multi-tap concert hall early + diffuse tail reflections
    wet = audio.copy()
    for delay_ms, gain in [
        (19, 0.13),
        (37, 0.10),
        (61, 0.075),
        (97, 0.055),
        (149, 0.038),
        (211, 0.024),
        (293, 0.014),
    ]:
        idx = int(delay_ms * sample_rate / 1000.0)
        if 0 < idx < len(wet):
            wet[idx:] += gain * audio[:-idx]

    peak = float(np.max(np.abs(wet)))
    if peak > 1e-6:
        wet = np.tanh((wet / peak) * 1.10) * 0.88

    return audio_to_wav_bytes(wet.astype(np.float32), sample_rate)
