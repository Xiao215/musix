from __future__ import annotations

from collections import defaultdict
from datetime import UTC, datetime

import numpy as np

from .models import (
    AlignmentResult,
    GenreProfile,
    ParsedScore,
    PerformedNote,
    PerformedPedal,
    ScoreNote,
)

PITCH_CLASSES = ["C", "C#", "D", "Eb", "E", "F", "F#", "G", "Ab", "A", "Bb", "B"]

GENRE_WEIGHTS: dict[GenreProfile, dict[str, float]] = {
    "classical": {
        "pitch": 0.28,
        "rhythm": 0.20,
        "dynamics": 0.22,
        "pedal": 0.14,
        "articulation": 0.09,
        "voicing": 0.07,
    },
    "pop_acg": {
        "pitch": 0.28,
        "rhythm": 0.28,
        "dynamics": 0.16,
        "pedal": 0.12,
        "articulation": 0.06,
        "voicing": 0.10,
    },
    "jazz": {
        "pitch": 0.20,
        "rhythm": 0.28,
        "dynamics": 0.18,
        "pedal": 0.10,
        "articulation": 0.12,
        "voicing": 0.12,
    },
    "contemporary": {
        "pitch": 0.25,
        "rhythm": 0.20,
        "dynamics": 0.22,
        "pedal": 0.17,
        "articulation": 0.08,
        "voicing": 0.08,
    },
}


def _midi_name(midi: int) -> str:
    octave = (midi // 12) - 1
    return f"{PITCH_CLASSES[midi % 12]}{octave}"


def _clamp(val: float, lo: float = 0.0, hi: float = 100.0) -> float:
    return round(max(lo, min(hi, val)), 1)


def grade_performance(
    session_id: str,
    edition_id: str,
    score: ParsedScore,
    alignment: AlignmentResult,
    performed_notes: list[PerformedNote],
    pedals: list[PerformedPedal],
    duration_sec: float,
    genre_profile: GenreProfile = "classical",
    input_source: str = "audio_mic",
    strictness: str = "balanced",
) -> dict:
    """Compute 6-axis, genre-aware, device-invariant musical grading and grounded coaching."""
    strict_mult = {"encouraging": 0.85, "balanced": 1.0, "conservatory": 1.2}.get(strictness, 1.0)
    m_start = alignment.aligned_measure_start
    m_end = alignment.aligned_measure_end

    played_score_notes = [n for n in score.notes if m_start <= n.measure <= m_end]
    if not played_score_notes:
        played_score_notes = score.notes

    matched_by_measure: dict[int, list[tuple[ScoreNote, PerformedNote]]] = defaultdict(list)
    wrong_by_measure: dict[int, list[tuple[ScoreNote, PerformedNote]]] = defaultdict(list)
    missed_by_measure: dict[int, list[ScoreNote]] = defaultdict(list)

    for sn, pn in alignment.matched_pairs:
        matched_by_measure[sn.measure].append((sn, pn))
    for sn, pn in alignment.wrong_notes:
        wrong_by_measure[sn.measure].append((sn, pn))
    for sn in alignment.missed_notes:
        missed_by_measure[sn.measure].append(sn)

    issues: list[dict] = []
    issue_seq = 0

    def add_issue(
        measure: int,
        category: str,
        severity: str,
        title: str,
        detail: str,
        beat: float | None = None,
        time_sec: float | None = None,
        expected: str | None = None,
        actual: str | None = None,
    ) -> None:
        nonlocal issue_seq
        issue_seq += 1
        issues.append(
            {
                "id": f"iss-{issue_seq}",
                "measure": measure,
                "beat": round(beat, 2) if beat is not None else None,
                "timeSec": round(time_sec, 3) if time_sec is not None else None,
                "category": category,
                "severity": severity,
                "title": title,
                "detail": detail,
                "expected": expected,
                "actual": actual,
            }
        )

    # ------------------------------------------------------------------
    # 1. Pitch & Voice Accuracy
    # ------------------------------------------------------------------
    weighted_total = 0.0
    weighted_hits = 0.0
    for sn in played_score_notes:
        w = 1.6 if sn.is_melody else 1.0
        weighted_total += w
    for sn, _pn in alignment.matched_pairs:
        if m_start <= sn.measure <= m_end:
            weighted_hits += 1.6 if sn.is_melody else 1.0

    extra_penalty = min(15.0, len(alignment.extra_notes) * 1.2 * strict_mult)
    pitch_score = _clamp(
        (weighted_hits / max(1e-6, weighted_total)) * 100.0 - extra_penalty * 0.4
    )

    for sn, pn in alignment.wrong_notes[:12]:
        add_issue(
            measure=sn.measure,
            beat=sn.beat,
            time_sec=pn.onset_sec,
            category="pitch",
            severity="critical" if sn.is_melody else "warning",
            title=f"Wrong pitch in m.{sn.measure}",
            detail=(
                f"Played {_midi_name(pn.midi)} instead of {_midi_name(sn.midi)}"
                f"{' (melody voice)' if sn.is_melody else ''}."
            ),
            expected=_midi_name(sn.midi),
            actual=_midi_name(pn.midi),
        )
    for sn in alignment.missed_notes[:8]:
        add_issue(
            measure=sn.measure,
            beat=sn.beat,
            category="pitch",
            severity="warning" if sn.is_melody else "info",
            title=f"Missed note in m.{sn.measure}",
            detail=f"Omitted {_midi_name(sn.midi)} on beat {sn.beat:.1f}.",
            expected=_midi_name(sn.midi),
            actual="omitted",
        )

    # ------------------------------------------------------------------
    # 2. Rhythm, Tempo Curve & Hand Asynchrony
    # ------------------------------------------------------------------
    pairs_sorted = sorted(alignment.matched_pairs, key=lambda pair: pair[0].offset_quarters)
    local_bpms: list[float] = []
    measure_bpms: dict[int, list[float]] = defaultdict(list)

    # Group matched pairs by score onset cluster to measure inter-onset BPM
    onset_clusters: list[tuple[float, float, int]] = []
    for sn, pn in pairs_sorted:
        if onset_clusters and abs(sn.offset_quarters - onset_clusters[-1][0]) < 0.05:
            continue
        onset_clusters.append((sn.offset_quarters, pn.onset_sec, sn.measure))

    hesitation_measures: list[int] = []
    for (q1, t1, m1), (q2, t2, _m2) in zip(onset_clusters, onset_clusters[1:], strict=False):
        dq = q2 - q1
        dt = t2 - t1
        if dq >= 0.25 and dt >= 0.06:
            bpm = (dq / dt) * 60.0
            if 25.0 <= bpm <= 260.0:
                local_bpms.append(bpm)
                measure_bpms[m1].append(bpm)
            elif dt > 1.35:
                hesitation_measures.append(m1)

    median_bpm = float(np.median(local_bpms)) if local_bpms else score.tempo_bpm
    # Filter isolated practice pauses (< 52% of median BPM) from tempo-stability calculation
    steady_bpms = [b for b in local_bpms if b >= median_bpm * 0.52]
    if len(steady_bpms) >= 3:
        # Robust MAD-based spread (1.4826 * MAD approximates std without blowing up on single hesitations)
        mad_bpm = float(np.median(np.abs(np.array(steady_bpms) - median_bpm))) * 1.4826
        cv_bpm = mad_bpm / (median_bpm + 1e-6)
        rubato_allowance = 0.09 if genre_profile in ("classical", "contemporary") else 0.05
        excess_var = max(0.0, cv_bpm - rubato_allowance)
        pause_penalty = min(12.0, len(hesitation_measures) * 3.0)
        stability_pct = _clamp(100.0 - excess_var * 240.0 * strict_mult - pause_penalty)
    else:
        stability_pct = 88.0 if alignment.matched_pairs else 50.0

    for hm in hesitation_measures[:3]:
        add_issue(
            measure=hm,
            category="rhythm",
            severity="info",
            title=f"Practice pause near m.{hm}",
            detail=f"Detected an extended hesitation after m.{hm}; tempo stability was evaluated independently of this pause.",
        )

    # Hand asynchrony: compare left & right hand onset times at simultaneous score offsets
    by_score_onset: dict[int, list[tuple[ScoreNote, PerformedNote]]] = defaultdict(list)
    for sn, pn in alignment.matched_pairs:
        by_score_onset[round(sn.offset_quarters * 16)].append((sn, pn))
    async_deltas_ms: list[float] = []
    for grp in by_score_onset.values():
        rh = [pn.onset_sec for sn, pn in grp if sn.hand == "right"]
        lh = [pn.onset_sec for sn, pn in grp if sn.hand == "left"]
        if rh and lh:
            async_deltas_ms.append(abs(float(np.mean(rh)) - float(np.mean(lh))) * 1000.0)
    hand_async_ms = round(float(np.median(async_deltas_ms)), 1) if async_deltas_ms else 12.0
    async_penalty = max(0.0, (hand_async_ms - 38.0) * 0.25)
    rhythm_score = _clamp(stability_pct - async_penalty)

    for m_num, bpms in sorted(measure_bpms.items()):
        m_bpm = float(np.median(bpms))
        drift_pct = (m_bpm - median_bpm) / max(1.0, median_bpm)
        if abs(drift_pct) > 0.20:
            verb = "Rushing" if drift_pct > 0 else "Dragging"
            add_issue(
                measure=m_num,
                category="rhythm",
                severity="warning",
                title=f"{verb} in m.{m_num}",
                detail=f"Tempo shifted to {m_bpm:.0f} BPM (piece median {median_bpm:.0f} BPM).",
                expected=f"{median_bpm:.0f} BPM",
                actual=f"{m_bpm:.0f} BPM",
            )

    # ------------------------------------------------------------------
    # 3. Device-Invariant Relative Dynamics & Voicing
    # ------------------------------------------------------------------
    all_vels = np.array([pn.velocity for _sn, pn in alignment.matched_pairs], dtype=np.float64)
    if len(all_vels) >= 3:
        v_p5 = float(np.percentile(all_vels, 5))
        v_p95 = float(np.percentile(all_vels, 95))
        raw_spread = (v_p95 - v_p5) / 127.0
    else:
        raw_spread = 0.0

    # Normalize within each hand/register separately so a microphone's bass-vs-treble EQ tilt
    # (e.g. phone mic bass rolloff) cancels out mathematically over time.
    norm_vel_map: dict[int, float] = {}
    for hand_key in ("right", "left"):
        hand_pairs = [(sn, pn) for sn, pn in alignment.matched_pairs if sn.hand == hand_key]
        if not hand_pairs:
            continue
        h_vels = np.array([pn.velocity for _sn, pn in hand_pairs], dtype=np.float64)
        hp5 = float(np.percentile(h_vels, 5))
        hp95 = float(np.percentile(h_vels, 95))
        if hp95 - hp5 < 6.0:
            for _sn, pn in hand_pairs:
                norm_vel_map[id(pn)] = 0.5
        else:
            for _sn, pn in hand_pairs:
                norm_vel_map[id(pn)] = max(0.0, min(1.0, (pn.velocity - hp5) / (hp95 - hp5)))
    for _sn, pn in alignment.matched_pairs:
        norm_vel_map.setdefault(id(pn), 0.5)

    # Rescale piece's own expected dynamic targets to [0, 1] so a p..mp piece isn't penalized vs pp..ff
    piece_exp_vals = [sn.expected_velocity_norm for sn, _ in alignment.matched_pairs]
    exp_min = min(piece_exp_vals) if piece_exp_vals else 0.3
    exp_max = max(piece_exp_vals) if piece_exp_vals else 0.8
    exp_span = exp_max - exp_min

    # Evaluate dynamic level contrast across ALL dynamic markings (pp->mf, mp->ff, p->f, etc.)
    hand_deltas: list[float] = []
    hand_corrs: list[float] = []
    for hand_key in ("right", "left"):
        hand_pairs = [(sn, pn) for sn, pn in alignment.matched_pairs if sn.hand == hand_key]
        if len(hand_pairs) >= 4 and exp_span >= 0.10:
            exp_arr = np.array([sn.expected_velocity_norm for sn, _ in hand_pairs], dtype=np.float64)
            act_arr = np.array([norm_vel_map[id(pn)] for _, pn in hand_pairs], dtype=np.float64)
            if np.std(exp_arr) > 0.02 and np.std(act_arr) > 0.02:
                c = float(np.corrcoef(exp_arr, act_arr)[0, 1])
                if not np.isnan(c):
                    hand_corrs.append(c)
            # Split into piece's quieter half vs louder half of marked dynamics
            mid_exp = (exp_min + exp_max) / 2.0
            h_soft = [norm_vel_map[id(pn)] for sn, pn in hand_pairs if sn.expected_velocity_norm < mid_exp - 0.03]
            h_loud = [norm_vel_map[id(pn)] for sn, pn in hand_pairs if sn.expected_velocity_norm > mid_exp + 0.03]
            if h_soft and h_loud:
                hand_deltas.append(float(np.mean(h_loud)) - float(np.mean(h_soft)))

    contrast_compliance = 85.0
    if hand_deltas:
        delta = float(np.mean(hand_deltas))
        corr_bonus = float(np.mean(hand_corrs)) * 8.0 if hand_corrs else 0.0
        if raw_spread < 0.08:
            contrast_compliance = 35.0
            add_issue(
                measure=m_start,
                category="dynamics",
                severity="critical",
                title="Flat dynamic range",
                detail="Dynamic contrast between softer and louder marked passages is nearly flat.",
                expected="Clear dynamic contrast",
                actual="Uniform touch",
            )
        elif delta >= 0.20:
            contrast_compliance = _clamp(84.0 + min(16.0, (delta - 0.20) * 55.0) + max(0.0, corr_bonus * 0.4))
        elif delta > 0.05:
            contrast_compliance = _clamp(55.0 + (delta / 0.20) * 29.0)
            add_issue(
                measure=m_start,
                category="dynamics",
                severity="warning",
                title="Understated dynamic contrast",
                detail="Louder marked passages are only slightly stronger than softer passages; widen your dynamic range.",
            )
        else:
            contrast_compliance = 40.0
            add_issue(
                measure=m_start,
                category="dynamics",
                severity="critical",
                title="Inverted or missing dynamic contrast",
                detail="Louder marked passages were not played stronger than softer marked passages.",
            )
    elif len(all_vels) >= 6:
        if raw_spread < 0.06:
            contrast_compliance = 52.0
            add_issue(
                measure=m_start,
                category="dynamics",
                severity="warning",
                title="Uniform dynamics throughout",
                detail="All notes were played at nearly identical velocity; shape phrases with gentle dynamic arcs.",
            )
        else:
            contrast_compliance = _clamp(76.0 + min(20.0, raw_spread * 40.0))

    # Evaluate crescendo / diminuendo hairpin monotonic trends
    cresc_scores: list[float] = []
    for dyn in score.dynamics:
        if dyn.marking not in ("cresc.", "dim.") or dyn.end_offset_quarters is None:
            continue
        span_pairs = [
            (sn.offset_quarters, norm_vel_map[id(pn)])
            for sn, pn in alignment.matched_pairs
            if dyn.offset_quarters - 0.1 <= sn.offset_quarters <= dyn.end_offset_quarters + 0.1
        ]
        if len(span_pairs) >= 3:
            xs = np.array([x for x, _ in span_pairs], dtype=np.float64)
            ys = np.array([y for _, y in span_pairs], dtype=np.float64)
            if np.std(ys) < 0.02:
                cresc_scores.append(35.0)
                add_issue(
                    measure=dyn.measure,
                    category="dynamics",
                    severity="warning",
                    title=f"Missed {dyn.marking} in m.{dyn.measure}",
                    detail=f"Expected gradual {'build' if dyn.marking == 'cresc.' else 'taper'} across m.{dyn.measure}–{dyn.end_measure or dyn.measure}.",
                    expected=dyn.marking,
                    actual="flat",
                )
            else:
                corr = float(np.corrcoef(xs, ys)[0, 1])
                if np.isnan(corr):
                    corr = 0.0
                signed = corr if dyn.marking == "cresc." else -corr
                score_val = _clamp(50.0 + signed * 50.0)
                cresc_scores.append(score_val)
                if signed < 0.25:
                    add_issue(
                        measure=dyn.measure,
                        category="dynamics",
                        severity="warning",
                        title=f"Weak {dyn.marking} shaping in m.{dyn.measure}",
                        detail=f"Volume trajectory did not consistently {'rise' if dyn.marking == 'cresc.' else 'fall'} through m.{dyn.measure}–{dyn.end_measure or dyn.measure}.",
                    )

    cresc_compliance = float(np.mean(cresc_scores)) if cresc_scores else contrast_compliance
    dynamics_score = _clamp(0.65 * contrast_compliance + 0.35 * cresc_compliance)

    # Device-Invariant Voicing Balance (compare simultaneous onset clusters using normalized values for audio)
    is_midi_input = input_source in ("midi_live", "midi_upload")
    simul_deltas: list[float] = []
    for grp in by_score_onset.values():
        mel_grp = [pn for sn, pn in grp if sn.is_melody]
        acc_grp = [pn for sn, pn in grp if not sn.is_melody]
        if not (mel_grp and acc_grp):
            continue
        if is_midi_input:
            ratio = (float(np.mean([p.velocity for p in mel_grp])) + 1.0) / (
                float(np.mean([p.velocity for p in acc_grp])) + 1.0
            )
            simul_deltas.append(20.0 * float(np.log10(max(0.25, ratio))))
        else:
            # For microphone audio, use within-hand normalized velocity difference so bass/treble mic EQ cancels
            mel_norm = float(np.mean([norm_vel_map[id(p)] for p in mel_grp]))
            acc_norm = float(np.mean([norm_vel_map[id(p)] for p in acc_grp]))
            simul_deltas.append((mel_norm - acc_norm) * 6.0)

    if simul_deltas:
        voicing_db = round(float(np.median(simul_deltas)), 2)
        voicing_score = _clamp(84.0 + voicing_db * 4.5)
        if voicing_db < -1.0:
            add_issue(
                measure=m_start,
                category="voicing",
                severity="warning",
                title="Accompaniment overpowering melody",
                detail="Accompaniment notes project stronger than simultaneous melody attacks; lighten the accompaniment touch.",
            )
    else:
        voicing_db = 1.5
        voicing_score = 86.0

    # ------------------------------------------------------------------
    # 4. Sustain Pedal Artistry (Blur, Syncopated Clean Lift, Dry Gaps)
    # ------------------------------------------------------------------
    blur_events = 0
    dry_gap_events = 0
    syncopated_clean_events = 0
    blur_measures: set[int] = set()
    measure_by_num = {m.measure: m for m in score.measures}

    for m_num in range(m_start, m_end + 1):
        m_info = measure_by_num.get(m_num)
        bounds = alignment.measure_time_bounds.get(m_num)
        if not m_info or not bounds:
            continue
        t_start, t_end = bounds

        # Check harmony-change pedal clearing (blur vs. syncopated legato lift)
        if m_info.is_harmony_change and pedals:
            spanning = [
                p for p in pedals if p.onset_sec < t_start - 0.12 and p.offset_sec > t_start + 0.18
            ]
            syncopated = [
                p for p in pedals if p.onset_sec < t_start - 0.08 and t_start + 0.01 <= p.offset_sec <= t_start + 0.18
            ]
            if syncopated:
                syncopated_clean_events += 1
            elif spanning:
                blur_events += 1
                blur_measures.add(m_num)
                prev_m = measure_by_num.get(m_num - 1)
                harm_phrase = (
                    f" ({prev_m.harmony_label} -> {m_info.harmony_label})"
                    if prev_m and prev_m.harmony_label and m_info.harmony_label and prev_m.harmony_label != m_info.harmony_label
                    else (f" ({m_info.harmony_label})" if m_info.harmony_label else "")
                )
                add_issue(
                    measure=m_num,
                    time_sec=t_start,
                    category="pedal",
                    severity="warning",
                    title=f"Harmonic pedal blur at m.{m_num}{harm_phrase}",
                    detail=(
                        f"Sustain pedal remained held across the harmony change{harm_phrase} entering m.{m_num}; "
                        "lift right as beat 1 lands (syncopated pedal)."
                    ),
                    expected="Clean lift on harmony change",
                    actual="Pedal held through barline",
                )

        # Check explicit Ped. passages for dry gaps
        if m_info.pedal_expected:
            m_dur = max(0.2, t_end - t_start)
            covered = 0.0
            for p in pedals:
                ov = min(p.offset_sec, t_end) - max(p.onset_sec, t_start)
                if ov > 0:
                    covered += ov
            if covered / m_dur < 0.25:
                dry_gap_events += 1
                add_issue(
                    measure=m_num,
                    time_sec=t_start,
                    category="pedal",
                    severity="warning",
                    title=f"Missing sustain pedal in m.{m_num}",
                    detail=f"Score marks Ped. in m.{m_num}, but little or no sustain resonance was detected.",
                    expected="Ped. active",
                    actual="Dry",
                )

    # Scale per-event pedal penalty proportionally for concert-length pieces (>8 bars)
    # so 8-bar grading is unchanged while 24–64-bar pieces don't collapse to 0 on a few slips.
    evaluated_bars = max(8, m_end - m_start + 1)
    length_scale = min(1.0, (8.0 / float(evaluated_bars)) ** 0.65)
    pedal_score = _clamp(
        92.0
        + min(8.0, syncopated_clean_events * 2.5)
        - blur_events * 14.0 * length_scale * strict_mult
        - dry_gap_events * 14.0 * length_scale * strict_mult
    )

    # ------------------------------------------------------------------
    # 5. Articulation (staccato, legato, tenuto)
    # ------------------------------------------------------------------
    art_hits = 0
    art_total = 0
    sec_per_quarter = 60.0 / max(30.0, median_bpm)
    for sn, pn in alignment.matched_pairs:
        expected_dur_sec = max(0.08, sn.duration_quarters * sec_per_quarter)
        ratio = (pn.offset_sec - pn.onset_sec) / expected_dur_sec
        if "staccato" in sn.articulations:
            art_total += 1
            if ratio <= 0.62:
                art_hits += 1
            else:
                add_issue(
                    measure=sn.measure,
                    beat=sn.beat,
                    time_sec=pn.onset_sec,
                    category="articulation",
                    severity="info",
                    title=f"Heavy staccato in m.{sn.measure}",
                    detail=f"Note {_midi_name(sn.midi)} held too long for a staccato marking.",
                )
        elif "legato" in sn.articulations or "tenuto" in sn.articulations:
            art_total += 1
            if ratio >= 0.72:
                art_hits += 1

    articulation_score = _clamp((art_hits / art_total) * 100.0) if art_total > 0 else 87.0

    # ------------------------------------------------------------------
    # 6. Weighted Overall & Per-Measure Breakdown
    # ------------------------------------------------------------------
    weights = GENRE_WEIGHTS.get(genre_profile, GENRE_WEIGHTS["classical"])
    overall = _clamp(
        pitch_score * weights["pitch"]
        + rhythm_score * weights["rhythm"]
        + dynamics_score * weights["dynamics"]
        + pedal_score * weights["pedal"]
        + articulation_score * weights["articulation"]
        + voicing_score * weights["voicing"]
    )

    measure_breakdown: list[dict] = []
    issues_by_measure: dict[int, list[dict]] = defaultdict(list)
    for iss in issues:
        issues_by_measure[iss["measure"]].append(iss)

    for m_num in range(m_start, m_end + 1):
        m_matched = matched_by_measure.get(m_num, [])
        m_wrong = wrong_by_measure.get(m_num, [])
        m_missed = missed_by_measure.get(m_num, [])
        m_total = len(m_matched) + len(m_wrong) + len(m_missed)
        m_pitch = _clamp((len(m_matched) / max(1, m_total)) * 100.0) if m_total else 90.0

        m_bpm_list = measure_bpms.get(m_num, [])
        m_bpm = round(float(np.median(m_bpm_list)), 1) if m_bpm_list else round(median_bpm, 1)
        bpm_dev = abs(m_bpm - median_bpm) / max(1.0, median_bpm)
        m_rhythm = _clamp(100.0 - max(0.0, bpm_dev - 0.06) * 200.0)

        m_rel_vel = (
            round(float(np.mean([norm_vel_map[id(pn)] for _, pn in m_matched])), 3)
            if m_matched
            else 0.5
        )
        m_info = measure_by_num.get(m_num)
        m_dyn_score = dynamics_score
        if m_info and m_info.expected_dynamic and m_matched:
            raw_target = m_matched[0][0].expected_velocity_norm
            target = (raw_target - exp_min) / exp_span if exp_span >= 0.08 else 0.5
            m_dyn_score = _clamp(100.0 - abs(m_rel_vel - target) * 95.0)

        t_s, t_e = alignment.measure_time_bounds.get(m_num, (0.0, 0.0))
        m_dur = max(0.1, t_e - t_s)
        ped_cov = 0.0
        for p in pedals:
            ov = min(p.offset_sec, t_e) - max(p.onset_sec, t_s)
            if ov > 0:
                ped_cov += ov
        ped_cov_ratio = round(min(1.0, ped_cov / m_dur), 2) if t_e > t_s else 0.0
        m_blur = m_num in blur_measures
        m_pedal = _clamp(58.0 if m_blur else (92.0 if not (m_info and m_info.pedal_expected and ped_cov_ratio < 0.25) else 55.0))
        m_art = articulation_score
        m_overall = _clamp(
            0.35 * m_pitch + 0.22 * m_rhythm + 0.23 * m_dyn_score + 0.12 * m_pedal + 0.08 * m_art
        )

        measure_breakdown.append(
            {
                "measure": m_num,
                "startSec": round(t_s, 3),
                "endSec": round(t_e, 3),
                "pitchAccuracy": m_pitch,
                "rhythmAccuracy": m_rhythm,
                "dynamicsScore": m_dyn_score,
                "pedalScore": m_pedal,
                "articulationScore": m_art,
                "overallScore": m_overall,
                "measuredBpm": m_bpm,
                "relativeVelocity": m_rel_vel,
                "expectedDynamic": m_info.expected_dynamic if m_info else None,
                "pedalCoverage": ped_cov_ratio,
                "pedalBlurDetected": m_blur,
                "issueCount": len(issues_by_measure.get(m_num, [])),
            }
        )

    # Identify weakest contiguous 4-bar section for Section Drill
    win_size = min(4, max(1, len(measure_breakdown)))
    weak_start = m_start
    weak_end = m_end
    weak_avg = overall
    if measure_breakdown:
        best_idx = 0
        best_val = 999.0
        for idx in range(len(measure_breakdown) - win_size + 1):
            avg = sum(x["overallScore"] for x in measure_breakdown[idx : idx + win_size]) / win_size
            if avg < best_val:
                best_val = avg
                best_idx = idx
        weak_start = measure_breakdown[best_idx]["measure"]
        weak_end = measure_breakdown[best_idx + win_size - 1]["measure"]
        weak_avg = round(best_val, 1)

    axis_map = {
        "pitch": pitch_score,
        "rhythm": rhythm_score,
        "dynamics": dynamics_score,
        "pedal": pedal_score,
        "articulation": articulation_score,
        "voicing": voicing_score,
    }
    primary_weak_cat = min(axis_map, key=lambda k: axis_map[k])

    coach = _build_deterministic_coach(
        work_title=score.title,
        overall=overall,
        axis_map=axis_map,
        weak_start=weak_start,
        weak_end=weak_end,
        median_bpm=median_bpm,
        issues=issues,
        blur_events=blur_events,
    )

    return {
        "sessionId": session_id,
        "editionId": edition_id,
        "workTitle": score.title,
        "genreProfile": genre_profile,
        "inputSource": input_source,
        "analyzedAt": datetime.now(UTC).isoformat(),
        "durationSec": round(duration_sec, 2),
        "alignedMeasureStart": m_start,
        "alignedMeasureEnd": m_end,
        "totalScoreMeasures": score.measure_count,
        "scores": {
            "overall": overall,
            "pitch": pitch_score,
            "rhythm": rhythm_score,
            "dynamics": dynamics_score,
            "pedal": pedal_score,
            "articulation": articulation_score,
            "voicing": voicing_score,
        },
        "tempoStats": {
            "targetBpm": round(score.tempo_bpm, 1),
            "medianBpm": round(median_bpm, 1),
            "stabilityPct": stability_pct,
            "handAsynchronyMs": hand_async_ms,
        },
        "dynamicsStats": {
            "dynamicRangeSpread": round(raw_spread, 3),
            "contrastCompliancePct": round(contrast_compliance, 1),
            "crescendoTrendCompliancePct": round(cresc_compliance, 1),
            "voicingSeparationDb": voicing_db,
            "deviceInvariantNormalized": True,
        },
        "pedalStats": {
            "detectedEvents": len(pedals),
            "blurEvents": blur_events,
            "dryGapEvents": dry_gap_events,
            "syncopatedCleanEvents": syncopated_clean_events,
            "pedalIntervals": [p.to_dict() for p in pedals],
        },
        "measureBreakdown": measure_breakdown,
        "issues": issues,
        "weakestSection": {
            "startMeasure": weak_start,
            "endMeasure": weak_end,
            "averageScore": weak_avg,
            "primaryCategory": primary_weak_cat,
        },
        "coach": coach,
    }


def _build_deterministic_coach(
    work_title: str,
    overall: float,
    axis_map: dict[str, float],
    weak_start: int,
    weak_end: int,
    median_bpm: float,
    issues: list[dict],
    blur_events: int,
) -> dict:
    sorted_axes = sorted(axis_map.items(), key=lambda kv: kv[1])
    top_strengths = [
        f"Strong {k} control ({v:.0f}/100)" for k, v in reversed(sorted_axes[-2:]) if v >= 75
    ] or ["Consistent musical flow across aligned measures"]

    weak_cat, weak_score = sorted_axes[0]
    summary = (
        f"Analyzed {work_title} ({overall:.0f}/100 overall). "
        f"Highest priority for your next repetition is {weak_cat} ({weak_score:.0f}/100), "
        f"especially around m.{weak_start}–{weak_end}."
    )

    how_map = {
        "pitch": "Practice hands separately at 70% tempo, pausing before the target chord to locate fingerings.",
        "rhythm": "Loop the passage with a subdivided metronome before reintroducing natural rubato.",
        "dynamics": "Exaggerate soft passages (p/pp) using lighter arm weight so forte climaxes open up cleanly.",
        "pedal": "Use syncopated pedaling: depress the new harmony first, lift cleanly, then re-depress immediately.",
        "articulation": "Practice the phrase completely dry (no pedal) so finger release defines staccato vs. legato.",
        "voicing": "Ghost the accompaniment silently on the key surface while projecting the top melody voice.",
    }

    priority_fixes = []
    seen_cats: set[str] = set()
    used_indices: set[int] = set()
    # Pass 1: prioritize one high-impact issue per distinct musical category
    for idx, iss in enumerate(issues):
        cat = iss["category"]
        if cat in seen_cats:
            continue
        seen_cats.add(cat)
        used_indices.add(idx)
        priority_fixes.append(
            {
                "measureRange": f"m.{iss['measure']}",
                "category": cat,
                "issue": iss["detail"],
                "howToPractice": how_map.get(cat, "Isolate slowly for three clean repetitions."),
            }
        )
        if len(priority_fixes) >= 3:
            break
    # Pass 2: if fewer than 3 categories exist, fill remaining slots with additional issues
    if len(priority_fixes) < 3:
        for idx, iss in enumerate(issues):
            if idx in used_indices:
                continue
            cat = iss["category"]
            priority_fixes.append(
                {
                    "measureRange": f"m.{iss['measure']}",
                    "category": cat,
                    "issue": iss["detail"],
                    "howToPractice": how_map.get(cat, "Isolate slowly for three clean repetitions."),
                }
            )
            if len(priority_fixes) >= 3:
                break

    drill_bpm = max(48, int(round(median_bpm * 0.72)))
    drills = [
        {
            "title": f"Focused Section Loop (m.{weak_start}–{weak_end})",
            "measureRange": f"m.{weak_start}–{weak_end}",
            "targetBpm": drill_bpm,
            "focus": weak_cat,
            "steps": [
                f"Play m.{weak_start}–{weak_end} at {drill_bpm} BPM with no pedal to lock in notes and pulse.",
                "Add exaggerated dynamic shaping (softest p vs. full f) while keeping melody voiced above chords.",
                (
                    "Reintroduce clean syncopated pedal lifts right after each harmonic change."
                    if blur_events > 0
                    else "Return to performance tempo once three consecutive runs feel effortless."
                ),
            ],
        }
    ]

    return {
        "source": "deterministic",
        "summary": summary,
        "strengths": top_strengths,
        "priorityFixes": priority_fixes,
        "drills": drills,
    }
