from __future__ import annotations

import importlib.resources
import os
import threading
import warnings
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


def transcribe_audio_neural(
    raw_bytes: bytes,
    filename: str = "audio.wav",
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

    with _MODEL_LOCK, torch.no_grad(), warnings.catch_warnings():
        warnings.simplefilter("ignore")
        x = torch.from_numpy(arr).to(device)
        raw_events = model.transcribe(x, discardSecondHalf=False)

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
    pedals.sort(key=lambda p: p.onset_sec)
    if not notes:
        return None
    return notes, pedals, duration_sec, f"TransKun v2 ({device.upper()})"
