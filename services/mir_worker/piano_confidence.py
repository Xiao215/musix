from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np

from .models import PerformedNote


@dataclass
class PianoConfidenceReport:
    score: float  # 0..100
    level: str  # "high" | "medium" | "low"
    should_reject: bool
    summary: str
    reasons: list[str] = field(default_factory=list)
    metrics: dict[str, float] = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {
            "score": round(self.score, 1),
            "level": self.level,
            "shouldReject": self.should_reject,
            "summary": self.summary,
            "reasons": list(self.reasons),
            "metrics": {k: round(v, 4) for k, v in self.metrics.items()},
        }


class LowConfidenceExtractionError(ValueError):
    """Raised when an audio track is too far from solo piano to produce a reliable sheet."""

    def __init__(self, report: PianoConfidenceReport):
        super().__init__(report.summary)
        self.report = report


def _compute_audio_acoustic_metrics(audio: np.ndarray, sr: int) -> dict[str, float]:
    """Compute broadband spectral flatness, HF (>4 kHz) energy ratio, dynamic range, and active fraction."""
    if sr <= 0 or len(audio) < max(512, int(0.25 * sr)):
        return {
            "flat_med": 0.0,
            "flat_p90": 0.0,
            "hf_med": 0.0,
            "hf_p90": 0.0,
            "dyn_ratio": 3.5,
            "active_frac": 0.0,
            "p95_rms": 0.0,
        }

    mono = audio[:, 0] if audio.ndim == 2 else audio
    mono = mono.astype(np.float32, copy=False)
    win = max(256, int(0.05 * sr))
    total_frames = len(mono) // win
    if total_frames < 2:
        return {
            "flat_med": 0.0,
            "flat_p90": 0.0,
            "hf_med": 0.0,
            "hf_p90": 0.0,
            "dyn_ratio": 3.5,
            "active_frac": 0.0,
            "p95_rms": 0.0,
        }

    # Subsample uniformly up to 2,400 frames (~2 minutes of 50ms windows) for O(1) latency
    if total_frames > 2400:
        idx = np.linspace(0, total_frames - 1, 2400, dtype=np.int64)
        frames = np.stack([mono[i * win : (i + 1) * win] for i in idx], axis=0)
    else:
        frames = mono[: total_frames * win].reshape(total_frames, win)

    rms = np.sqrt(np.mean(frames**2, axis=1))
    p95 = float(np.percentile(rms, 95))
    if p95 < 1e-5:
        return {
            "flat_med": 1.0,
            "flat_p90": 1.0,
            "hf_med": 0.0,
            "hf_p90": 0.0,
            "dyn_ratio": 1.0,
            "active_frac": 0.0,
            "p95_rms": p95,
        }

    active_mask = rms > (p95 * 0.12)
    active = frames[active_mask]
    if len(active) == 0:
        return {
            "flat_med": 1.0,
            "flat_p90": 1.0,
            "hf_med": 0.0,
            "hf_p90": 0.0,
            "dyn_ratio": 1.0,
            "active_frac": 0.0,
            "p95_rms": p95,
        }

    hann = np.hanning(win).astype(np.float32)
    spec = np.abs(np.fft.rfft(active * hann, axis=1)) + 1e-10
    freqs = np.fft.rfftfreq(win, 1.0 / sr)

    flat = np.exp(np.mean(np.log(spec), axis=1)) / np.mean(spec, axis=1)
    power = spec**2
    total_pow = np.sum(power, axis=1) + 1e-12
    hf_mask = freqs >= 4000.0
    hf_ratio = (
        np.sum(power[:, hf_mask], axis=1) / total_pow
        if np.any(hf_mask)
        else np.zeros(len(active), dtype=np.float32)
    )
    act_rms = rms[active_mask]
    dyn_ratio = float(np.percentile(act_rms, 95) / max(1e-6, np.percentile(act_rms, 25)))

    return {
        "flat_med": float(np.median(flat)),
        "flat_p90": float(np.percentile(flat, 90)),
        "hf_med": float(np.median(hf_ratio)),
        "hf_p90": float(np.percentile(hf_ratio, 90)),
        "dyn_ratio": dyn_ratio,
        "active_frac": float(len(active) / max(1, len(frames))),
        "p95_rms": p95,
    }


def assess_audio_precheck(audio: np.ndarray, sr: int) -> PianoConfidenceReport:
    """Fast (<150ms) acoustic pre-screen before running neural piano transcription.

    Only rejects tracks that are unmistakably non-piano (silence, heavy percussion/drums,
    full compressed pop/EDM/orchestral wall-of-sound, or broadband noise/speech) so real
    solo piano recordings—even phone mics or bright concert halls—always pass cleanly.
    """
    m = _compute_audio_acoustic_metrics(audio, sr)
    score = 100.0
    reasons: list[str] = []

    if m["p95_rms"] < 1e-4 or m["active_frac"] < 0.04:
        return PianoConfidenceReport(
            score=0.0,
            level="low",
            should_reject=True,
            summary="No audible music signal was detected in this audio track.",
            reasons=["Audio track appears silent or near-silent."],
            metrics=m,
        )

    # Real solo piano stays well below 0.003 hf_p90 and 0.03 flat_p90;
    # full mixes with drums, cymbals, vocal sibilance, or orchestral brass/strings exceed these dramatically.
    if m["hf_p90"] >= 0.045:
        score -= 48.0
        reasons.append(
            "Strong high-frequency percussion, vocal sibilance, or dense multi-instrument mix detected."
        )
    elif m["hf_p90"] >= 0.018:
        score -= 22.0
        reasons.append("Elevated high-frequency energy suggests accompaniment, drums, or non-piano instruments.")

    if m["flat_med"] >= 0.085 or m["flat_p90"] >= 0.16:
        score -= 44.0
        reasons.append("High broadband spectral noise/flatness typical of drums, speech, or full band audio.")
    elif m["flat_med"] >= 0.045 or m["flat_p90"] >= 0.085:
        score -= 18.0
        reasons.append("Spectral texture is noisier than a clean solo piano recording.")

    if m["dyn_ratio"] < 1.85 and m["hf_p90"] >= 0.015:
        score -= 16.0
        reasons.append("Heavily compressed wall-of-sound dynamics typical of a produced soundtrack mix.")

    score = max(0.0, min(100.0, score))
    should_reject = score < 45.0
    level = "high" if score >= 70.0 else ("medium" if score >= 45.0 else "low")
    if should_reject:
        summary = (
            f"Low solo-piano confidence ({round(score)}%). This track appears to be a full mix, "
            "orchestral soundtrack, or non-piano audio rather than solo piano. "
            "Try a solo piano cover link instead."
        )
    elif level == "medium":
        summary = (
            f"Moderate solo-piano confidence ({round(score)}%). Accompaniment or non-piano "
            "instruments may reduce transcription accuracy."
        )
    else:
        summary = f"High solo-piano confidence ({round(score)}%)."

    return PianoConfidenceReport(
        score=score,
        level=level,
        should_reject=should_reject,
        summary=summary,
        reasons=reasons,
        metrics=m,
    )


def assess_transcription_confidence(
    notes: list[PerformedNote],
    duration_sec: float,
    audio: np.ndarray | None = None,
    sr: int = 0,
    symbolic_signals_calibrated: bool = True,
) -> PianoConfidenceReport:
    """Evaluate overall solo-piano extraction confidence combining acoustic & symbolic transcription signals.

    ``symbolic_signals_calibrated`` must be False when ``notes`` come from a transcriber whose output
    statistics the symbolic thresholds were not calibrated on (the DSP fallback transcriber); the
    acoustic pre-screen, note-count and active-audio coverage checks still apply in that case.
    """
    pre = (
        assess_audio_precheck(audio, sr)
        if audio is not None and sr > 0
        else PianoConfidenceReport(score=100.0, level="high", should_reject=False, summary="")
    )
    score = pre.score
    reasons = list(pre.reasons)
    metrics = dict(pre.metrics)

    n_cnt = len(notes)
    eff_dur = max(1.0, float(duration_sec))
    nps = n_cnt / eff_dur
    metrics["notes_per_sec"] = nps

    if n_cnt < 4:
        return PianoConfidenceReport(
            score=5.0,
            level="low",
            should_reject=True,
            summary="Too few piano notes were detected to transcribe a reliable piano sheet.",
            reasons=[*reasons, f"Only {n_cnt} note(s) detected across {round(eff_dur)}s of audio."],
            metrics=metrics,
        )

    # 1. Active-audio piano coverage: what fraction of loud 1s windows actually produced piano notes?
    if audio is not None and sr > 0 and len(audio) >= sr:
        mono = audio[:, 0] if audio.ndim == 2 else audio
        n_sec = max(1, int(len(mono) // sr))
        sec_rms = np.array(
            [float(np.sqrt(np.mean(mono[s * sr : (s + 1) * sr] ** 2))) for s in range(n_sec)],
            dtype=np.float32,
        )
        p90_s = float(np.percentile(sec_rms, 90))
        active_secs = [s for s in range(n_sec) if sec_rms[s] > p90_s * 0.18]
        if len(active_secs) >= 4:
            note_secs = {int(n.onset_sec) for n in notes}
            # Allow +-1s tolerance for held whole-note chords
            covered = sum(
                1 for s in active_secs if (s in note_secs or (s - 1) in note_secs or (s + 1) in note_secs)
            )
            coverage = covered / len(active_secs)
            metrics["active_note_coverage"] = coverage
            if coverage < 0.45:
                score -= 42.0
                reasons.append(
                    f"Only {round(coverage * 100)}% of active audio contained recognizable piano notes."
                )
            elif coverage < 0.68:
                score -= 18.0
                reasons.append(
                    f"Large non-piano sections detected ({round(coverage * 100)}% piano coverage)."
                )

    # Symbolic note-statistics signals (2-4) are calibrated against the neural (TransKun) transcriber's
    # output. The DSP fallback transcriber emits harmonic/partial ghost notes that inflate faint-note,
    # semitone-clash and pitch-scatter rates even on clean solo piano, so those penalties only count
    # when the notes come from a calibrated transcriber (see `symbolic_signals_calibrated`).
    sym_penalty = 0.0
    sym_reasons: list[str] = []

    # 2. Low-velocity ghost note fraction (real solo piano is <= 3%; non-piano mixes often > 22%)
    low_vel_frac = sum(1 for n in notes if n.velocity < 34.0) / n_cnt
    metrics["low_vel_frac"] = low_vel_frac
    if low_vel_frac >= 0.30:
        sym_penalty += 34.0
        sym_reasons.append("High share of faint, uncertain detections typical of non-piano bleed.")
    elif low_vel_frac >= 0.16:
        sym_penalty += 14.0
        sym_reasons.append("Noticeable low-confidence background detections.")

    # 3. Chromatic semitone clash rate within 60ms attack clusters
    ordered = sorted(notes, key=lambda n: n.onset_sec)
    clashes = 0
    clusters = 0
    max_cluster_size = 0
    i = 0
    while i < n_cnt:
        j = i + 1
        ps = [ordered[i].midi]
        while j < n_cnt and ordered[j].onset_sec - ordered[i].onset_sec <= 0.06:
            ps.append(ordered[j].midi)
            j += 1
        uniq = sorted(set(ps))
        clusters += 1
        max_cluster_size = max(max_cluster_size, len(uniq))
        if any(b - a == 1 for a, b in zip(uniq, uniq[1:], strict=False)):
            clashes += 1
        i = j

    clash_rate = clashes / max(1, clusters)
    metrics["clash_rate"] = clash_rate
    metrics["max_cluster_size"] = float(max_cluster_size)
    if clash_rate >= 0.12:
        sym_penalty += 32.0
        sym_reasons.append("Frequent chromatic semitone clusters indicate non-piano orchestral/band interference.")
    elif clash_rate >= 0.05:
        sym_penalty += 14.0
        sym_reasons.append("Elevated chromatic note clashes suggest overlapping non-piano instruments.")

    # 4. Pitch-class diatonic concentration (top-7 pitch classes)
    pc_weights = np.zeros(12, dtype=np.float64)
    for n in notes:
        pc_weights[n.midi % 12] += max(0.05, n.offset_sec - n.onset_sec)
    top7_pc = float(np.sort(pc_weights)[-7:].sum() / max(1e-6, pc_weights.sum()))
    metrics["top7_pc"] = top7_pc
    if n_cnt >= 40 and top7_pc < 0.72:
        sym_penalty += 22.0
        sym_reasons.append("Pitch distribution is unusually scattered across all 12 pitch classes.")

    metrics["symbolic_penalty"] = sym_penalty
    if symbolic_signals_calibrated:
        score -= sym_penalty
        reasons.extend(sym_reasons)

    score = max(0.0, min(100.0, score))
    should_reject = score < 45.0
    level = "high" if score >= 70.0 else ("medium" if score >= 45.0 else "low")
    if should_reject:
        summary = (
            f"Extraction rejected — low solo-piano confidence ({round(score)}%). "
            "This audio appears to contain full orchestral, band, vocal, or non-piano instrumentation. "
            "Musix transcribes solo piano recordings best; try a solo piano cover link instead."
        )
    elif level == "medium":
        summary = (
            f"Moderate extraction confidence ({round(score)}%). "
            "Some non-piano instruments or heavy backing layers were detected, so parts of the sheet may need review."
        )
    else:
        summary = f"High solo-piano confidence ({round(score)}%)."

    return PianoConfidenceReport(
        score=score,
        level=level,
        should_reject=should_reject,
        summary=summary,
        reasons=reasons,
        metrics=metrics,
    )
