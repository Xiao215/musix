from __future__ import annotations

import importlib.resources
import inspect
import math
import os
import threading
import warnings
from collections import defaultdict
from collections.abc import Callable
from typing import Any

import numpy as np

from .audio_transcriber import decode_audio_bytes
from .models import PerformedNote, PerformedPedal

_MODEL_LOCK = threading.Lock()
_CACHED_MODEL: Any | None = None
_CACHED_DEVICE: str = "cpu"
_LOAD_FAILED: bool = False


def is_neural_transcriber_enabled() -> bool:
    """Allow disabling neural inference explicitly via env var (e.g., constrained CI)."""
    if os.environ.get("MUSIX_DISABLE_NEURAL_TRANSCRIBER", "").strip() in ("1", "true", "yes"):
        return False
    return not _LOAD_FAILED


def _get_transkun_model() -> tuple[Any, str] | None:
    """Lazy-load and cache the singleton TransKun v2 neural piano transcription model."""
    global _CACHED_MODEL, _CACHED_DEVICE, _LOAD_FAILED
    if _CACHED_MODEL is not None:
        return _CACHED_MODEL, _CACHED_DEVICE
    if not is_neural_transcriber_enabled():
        return None

    with _MODEL_LOCK:
        if _CACHED_MODEL is not None:
            return _CACHED_MODEL, _CACHED_DEVICE
        if _LOAD_FAILED:
            return None
        try:
            import moduleconf
            import torch

            # PyTorch 2.16+ removed the public torch.jit.script alias used by transkun's CRF decorator
            if not hasattr(torch.jit, "script"):
                torch.jit.script = lambda fn=None, *a, **k: (  # type: ignore[attr-defined]
                    fn if fn is not None else (lambda f: f)
                )

            pkg_dir = importlib.resources.files("transkun")
            conf_path = str(pkg_dir / "pretrained" / "2.0.conf")
            weight_path = str(pkg_dir / "pretrained" / "2.0.pt")

            device = (
                "mps"
                if (hasattr(torch.backends, "mps") and torch.backends.mps.is_available())
                else ("cuda" if torch.cuda.is_available() else "cpu")
            )
            cm = moduleconf.parseFromFile(conf_path)
            transkun_cls = cm["Model"].module.TransKun
            conf = cm["Model"].config
            ckpt = torch.load(weight_path, map_location=device, weights_only=False)
            model = transkun_cls(conf=conf).to(device)
            state = ckpt.get("best_state_dict") or ckpt.get("state_dict")
            model.load_state_dict(state, strict=False)
            model.eval()

            _CACHED_MODEL = model
            _CACHED_DEVICE = device
            return _CACHED_MODEL, _CACHED_DEVICE
        except Exception:
            _LOAD_FAILED = True
            return None


def _filter_silence_hallucinations(
    notes: list[PerformedNote],
    mono_audio: np.ndarray,
    sr: int,
) -> list[PerformedNote]:
    """Filter neural CRF ghost hallucinations occurring in ultra-quiet (< -38 dB) pedal-decay tails.

    A physically struck piano key—even an ultra-soft ppp bell note—either sits above -38 dB relative
    to the piece's active RMS (95th percentile) OR produces a clear broadband/fundamental onset transient
    over the preceding 80 ms. Ghost notes emitted during silent decay tails fail both checks.
    """
    if not notes or sr <= 0 or len(mono_audio) < int(0.2 * sr):
        return notes

    hop = max(1, int(0.1 * sr))
    n_frames = len(mono_audio) // hop
    if n_frames < 2:
        return notes
    frames = mono_audio[: n_frames * hop].reshape(n_frames, hop)
    p95_rms = float(np.percentile(np.sqrt(np.mean(frames**2, axis=1)), 95))
    if p95_rms < 1e-6:
        return notes

    silence_rms_thresh = p95_rms * (10.0 ** (-38.0 / 20.0))
    win = max(256, int(0.08 * sr))
    hann = np.hanning(win).astype(np.float32)
    freqs = np.fft.rfftfreq(win, 1.0 / sr)

    def _band_peak(sig: np.ndarray, f0: float) -> float:
        if len(sig) < win:
            padded = np.zeros(win, dtype=np.float32)
            padded[: len(sig)] = sig
            sig = padded
        spec = np.abs(np.fft.rfft(sig[:win] * hann))
        mask = (freqs >= f0 * 0.94) & (freqs <= f0 * 1.06)
        return float(np.max(spec[mask])) if np.any(mask) else 0.0

    filtered: list[PerformedNote] = []
    n_samples = len(mono_audio)
    for n in notes:
        i0 = max(0, min(n_samples - 1, int(round(n.onset_sec * sr))))
        i1 = min(n_samples, i0 + win)
        post = mono_audio[i0:i1]
        if len(post) < 32:
            continue
        post_rms = float(np.sqrt(np.mean(post**2)))
        if post_rms >= silence_rms_thresh:
            filtered.append(n)
            continue

        # Below -38 dB: keep only if there is a genuine acoustic attack transient
        pre = mono_audio[max(0, i0 - win) : i0]
        pre_rms = float(np.sqrt(np.mean(pre**2))) if len(pre) >= 32 else 1e-9
        rms_jump = post_rms / max(1e-9, pre_rms)
        if rms_jump >= 1.8:
            filtered.append(n)
            continue

        f0 = 440.0 * (2.0 ** ((n.midi - 69) / 12.0))
        b_post = _band_peak(post, f0)
        b_pre = _band_peak(pre, f0) if len(pre) >= 32 else 0.0
        if b_post / max(1e-9, b_pre) >= 6.0 and b_post >= p95_rms * 0.5:
            filtered.append(n)

    return filtered or notes


def _transcribe_model_with_progress(
    model: Any,
    x: Any,
    duration_sec: float,
    on_chunk: Callable[[dict[str, Any]], None] | None,
    sync_mps: bool = False,
) -> list[Any]:
    """Run TransKun chunk-by-chunk with exact merge parity while emitting live per-chunk note updates.

    On Apple Silicon MPS (`sync_mps=True`), synchronizing after each chunk keeps every Metal command
    buffer short and prevents macOS `kIOGPUCommandBufferCallbackErrorImpactingInteractivity` timeouts.
    """
    if on_chunk is None and not sync_mps:
        return list(model.transcribe(x, discardSecondHalf=False) or [])

    import torch
    import torch.nn.functional as F

    mod = inspect.getmodule(type(model))
    make_frame = getattr(mod, "makeFrame", None)
    resolve_overlapping = getattr(mod, "resolveOverlapping", None)
    if make_frame is None or resolve_overlapping is None:
        return list(model.transcribe(x, discardSecondHalf=False) or [])

    step_in_sec = float(model.segmentHopSizeInSecond)
    seg_in_sec = float(model.segmentSizeInSecond)
    fs = int(model.fs)
    hop_size = int(model.hopSize)
    win_size = int(model.windowSize)

    x_t = x.transpose(-1, -2)
    pad_time_begin = seg_in_sec - step_in_sec
    x_pad = F.pad(x_t, (math.ceil(pad_time_begin * fs), math.ceil(fs * pad_time_begin)))
    n_sample = int(x_pad.shape[-1])

    events_by_type: dict[int, list[Any]] = defaultdict(list)
    start_frame_idx = math.floor(pad_time_begin * fs / hop_size)
    start_pos = [start_frame_idx] * len(model.targetMIDIPitch)

    step_size = math.ceil(step_in_sec * fs / hop_size) * hop_size
    segment_size = math.ceil(seg_in_sec * fs)
    chunk_starts = list(range(0, n_sample, step_size))
    total_chunks = max(1, len(chunk_starts))
    last_frame_idx = round(segment_size / hop_size)
    emitted_count = 0

    for chunk_idx, i in enumerate(chunk_starts):
        j = min(i + segment_size, n_sample)
        begin_time = i / fs - pad_time_begin

        cur_slice = x_pad[:, i:j]
        if cur_slice.shape[-1] < segment_size:
            cur_slice = F.pad(cur_slice, (0, segment_size - cur_slice.shape[-1]))

        cur_frames = make_frame(cur_slice, hop_size, win_size)
        cur_events_batch, last_p = model.transcribeFrames(
            cur_frames.unsqueeze(0),
            forcedStartPos=start_pos,
            velocityCriteron="hamming",
            onsetBound=None,
            lastFrameIdx=last_frame_idx,
        )
        if sync_mps and hasattr(torch, "mps") and hasattr(torch.mps, "synchronize"):
            torch.mps.synchronize()
        cur_events = cur_events_batch[0]

        start_pos = [max(k - int(step_size / hop_size), 0) for k in last_p]

        chunk_live_notes: list[list[float | int]] = []
        for e in cur_events:
            e.start = max(float(e.start) + begin_time, 0.0)
            e.end = max(float(e.end) + begin_time, e.start)

            merged = False
            if len(events_by_type[e.pitch]) > 0:
                last_e = events_by_type[e.pitch][-1]
                if e.start < last_e.end:
                    if e.hasOnset:
                        events_by_type[e.pitch][-1] = e
                    else:
                        events_by_type[e.pitch][-1].hasOffset = e.hasOffset
                        events_by_type[e.pitch][-1].end = max(e.end, last_e.end)
                    merged = True

            if not merged and e.hasOnset:
                events_by_type[e.pitch].append(e)
                p_int = int(getattr(e, "pitch", -999))
                vel = max(12.0, min(127.0, float(getattr(e, "velocity", 64.0))))
                if 21 <= p_int <= 108 and not (vel <= 16.0 and (e.end - e.start) < 0.08):
                    chunk_live_notes.append(
                        [
                            round(e.start, 3),
                            round(max(0.05, min(6.0, e.end - e.start)), 3),
                            p_int,
                            round(vel, 1),
                        ]
                    )

        emitted_count += len(chunk_live_notes)
        if on_chunk is not None:
            latest_note_t = max((float(n[0]) for n in chunk_live_notes), default=0.0)
            win_end = min(duration_sec, max(latest_note_t, begin_time + seg_in_sec))
            try:
                on_chunk(
                    {
                        "chunkIndex": chunk_idx + 1,
                        "totalChunks": total_chunks,
                        "progress": round(min(0.99, (chunk_idx + 1) / total_chunks), 4),
                        "windowEndSec": round(win_end, 2),
                        "durationSec": round(duration_sec, 2),
                        "totalNotesSoFar": emitted_count,
                        "notes": chunk_live_notes,
                    }
                )
            except Exception:
                pass

    for ev_list in events_by_type.values():
        if len(ev_list) > 0:
            ev_list[-1].hasOffset = True

    events_all = [n for ev_list in events_by_type.values() for n in ev_list if n.hasOffset]
    return list(resolve_overlapping(events_all))


def transcribe_audio_neural(
    raw_bytes: bytes,
    filename: str = "audio.wav",
    on_chunk: Callable[[dict[str, Any]], None] | None = None,
) -> tuple[list[PerformedNote], list[PerformedPedal], float, str] | None:
    """Transcribe real solo piano audio with TransKun v2 (97%+ MAESTRO F1 + exact sustain pedals).

    Returns (notes, pedals, duration_sec, engine_label) or None if unavailable.
    """
    loaded = _get_transkun_model()
    if loaded is None:
        return None

    model, device = loaded
    audio, sr = decode_audio_bytes(raw_bytes, filename)
    duration_sec = len(audio) / float(sr) if sr > 0 else 0.0
    if len(audio) < max(1024, sr // 2):
        return None

    import soxr
    import torch

    target_fs = int(getattr(model, "fs", 44100))
    arr = audio.astype(np.float32)
    # Normalize gentle RMS so quiet solo piano openings transcribe with full fidelity
    peak = float(np.max(np.abs(arr))) if len(arr) else 0.0
    if peak > 1e-6:
        arr = arr * min(4.0, 0.85 / peak)

    if sr != target_fs:
        arr = soxr.resample(arr, sr, target_fs).astype(np.float32)
    if arr.ndim == 1:
        arr = arr[:, None]

    active_device = device
    with _MODEL_LOCK, torch.no_grad(), warnings.catch_warnings():
        warnings.simplefilter("ignore")
        try:
            x = torch.from_numpy(arr).to(device)
            raw_events = _transcribe_model_with_progress(
                model, x, duration_sec, on_chunk, sync_mps=(device == "mps")
            )
            if device == "mps" and hasattr(torch, "mps") and hasattr(torch.mps, "empty_cache"):
                torch.mps.empty_cache()
        except Exception:
            if device != "mps":
                raise
            # Graceful CPU fallback if macOS Metal watchdog interrupts an MPS command buffer
            if hasattr(torch, "mps") and hasattr(torch.mps, "empty_cache"):
                torch.mps.empty_cache()
            model.to("cpu")
            try:
                x_cpu = torch.from_numpy(arr).to("cpu")
                raw_events = _transcribe_model_with_progress(
                    model, x_cpu, duration_sec, on_chunk, sync_mps=False
                )
                active_device = "cpu"
            finally:
                model.to(device)

    notes: list[PerformedNote] = []
    pedals: list[PerformedPedal] = []
    for ev in raw_events or []:
        p = int(getattr(ev, "pitch", -999))
        st = max(0.0, float(getattr(ev, "start", 0.0)))
        en = max(st + 0.04, float(getattr(ev, "end", st + 0.08)))
        vel = max(12.0, min(127.0, float(getattr(ev, "velocity", 64.0))))
        if p == -64:
            # TransKun encodes CC64 sustain pedal spans as pitch == -64
            if en - st >= 0.18:
                pedals.append(PerformedPedal(onset_sec=st, offset_sec=en, depth=0.92))
        elif 21 <= p <= 108:
            # Ignore ultra-faint phantom bleed (vel <= 16 & super short)
            if vel <= 16.0 and (en - st) < 0.08:
                continue
            notes.append(
                PerformedNote(
                    midi=p,
                    onset_sec=st,
                    offset_sec=en,
                    velocity=round(vel, 1),
                    energy=round(vel / 127.0, 4),
                )
            )

    notes.sort(key=lambda n: (n.onset_sec, n.midi))
    mono_eval = arr[:, 0] if arr.ndim == 2 else arr
    notes = _filter_silence_hallucinations(notes, mono_eval, target_fs)
    pedals.sort(key=lambda p: p.onset_sec)
    if not notes:
        return None
    return notes, pedals, duration_sec, f"TransKun v2 ({active_device.upper()})"
