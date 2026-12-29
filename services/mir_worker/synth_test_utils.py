from __future__ import annotations

import io
import math
import wave
from typing import Literal

import numpy as np
from scipy.signal import butter, sosfilt

from .models import PerformedNote, PerformedPedal

DegradationProfile = Literal[
    "clean",
    "quiet_phone",
    "budget_android_mic",
    "reverberant_room",
    "noisy_living_room",
    "hot_clipping_mic",
]


def midi_to_hz(midi: int) -> float:
    return 440.0 * (2.0 ** ((midi - 69) / 12.0))


def synthesize_piano_audio(
    notes: list[PerformedNote],
    pedals: list[PerformedPedal] | None = None,
    sample_rate: int = 22050,
    tail_sec: float = 0.8,
) -> tuple[np.ndarray, int]:
    """Synthesize realistic polyphonic harmonic piano audio with sustain-pedal tail behavior."""
    pedals = pedals or []
    if not notes:
        return np.zeros(sample_rate, dtype=np.float32), sample_rate

    max_end = max(n.offset_sec for n in notes)
    if pedals:
        max_end = max(max_end, max(p.offset_sec for p in pedals))
    total_samples = int((max_end + tail_sec) * sample_rate)
    audio = np.zeros(total_samples, dtype=np.float64)

    for n in notes:
        freq = midi_to_hz(n.midi)
        start_idx = max(0, int(n.onset_sec * sample_rate))

        # Check if sustain pedal extends this note's release
        effective_end = n.offset_sec
        for p in pedals:
            if p.onset_sec <= n.offset_sec <= p.offset_sec or (
                p.onset_sec <= n.onset_sec <= p.offset_sec
            ):
                effective_end = max(effective_end, p.offset_sec)

        dur_sec = max(0.06, effective_end - n.onset_sec)
        release_sec = 0.14 if effective_end > n.offset_sec + 0.05 else 0.05
        render_len = min(total_samples - start_idx, int((dur_sec + release_sec) * sample_rate))
        if render_len <= 16:
            continue

        t = np.arange(render_len, dtype=np.float64) / sample_rate
        amp = (max(1.0, min(127.0, n.velocity)) / 127.0) ** 1.35

        # Piano-like harmonic series with frequency-dependent decay
        sig = np.zeros(render_len, dtype=np.float64)
        harmonics = [(1, 1.0, 2.2), (2, 0.42, 3.6), (3, 0.18, 5.2), (4, 0.08, 7.0)]
        for h_idx, h_amp, h_decay in harmonics:
            h_freq = freq * h_idx
            if h_freq >= sample_rate * 0.45:
                continue
            sig += h_amp * np.sin(2.0 * math.pi * h_freq * t) * np.exp(-h_decay * t)

        # Fast hammer attack (5ms) + smooth release after effective_end
        attack_samples = max(1, int(0.005 * sample_rate))
        env = np.ones(render_len, dtype=np.float64)
        env[:attack_samples] = np.linspace(0.0, 1.0, attack_samples)
        rel_start = min(render_len, int(dur_sec * sample_rate))
        if rel_start < render_len:
            env[rel_start:] = np.linspace(1.0, 0.0, render_len - rel_start) ** 2

        audio[start_idx : start_idx + render_len] += amp * sig * env

    peak = float(np.max(np.abs(audio)))
    if peak > 0.95:
        audio = audio * (0.9 / peak)
    return audio.astype(np.float32), sample_rate


def apply_acoustic_degradation(
    audio: np.ndarray,
    sample_rate: int,
    profile: DegradationProfile,
    seed: int = 42,
) -> np.ndarray:
    """Simulate real-world recording environments & microphones for device-invariance testing."""
    rng = np.random.default_rng(seed)
    y = audio.astype(np.float64).copy()

    if profile == "clean":
        return y.astype(np.float32)

    if profile == "quiet_phone":
        # -18 dB gain attenuation + gentle phone mic bandpass (180Hz - 5.5kHz)
        sos = butter(3, [180.0, 5500.0], btype="bandpass", fs=sample_rate, output="sos")
        y = sosfilt(sos, y) * (10.0 ** (-18.0 / 20.0))
        y += rng.normal(0.0, 0.0015, size=len(y))
        return y.astype(np.float32)

    if profile == "budget_android_mic":
        # Thin midrange phone capsule (250Hz - 4.2kHz) + light noise
        sos = butter(4, [250.0, 4200.0], btype="bandpass", fs=sample_rate, output="sos")
        y = sosfilt(sos, y) * 0.55
        y += rng.normal(0.0, 0.003, size=len(y))
        return y.astype(np.float32)

    if profile == "reverberant_room":
        # Early reflections + room tail impulse response
        ir_len = int(0.35 * sample_rate)
        ir = np.zeros(ir_len, dtype=np.float64)
        ir[0] = 1.0
        for delay_ms, gain in [(19, 0.35), (37, 0.25), (61, 0.18), (97, 0.12), (149, 0.08)]:
            idx = int(delay_ms * sample_rate / 1000.0)
            if idx < ir_len:
                ir[idx] = gain
        y = np.convolve(y, ir, mode="full")[: len(y)]
        return (y * 0.7).astype(np.float32)

    if profile == "noisy_living_room":
        # Air conditioner / room hum (60Hz + 120Hz) + broadband noise
        t = np.arange(len(y), dtype=np.float64) / sample_rate
        hum = 0.012 * np.sin(2.0 * math.pi * 60.0 * t) + 0.006 * np.sin(2.0 * math.pi * 120.0 * t)
        noise = rng.normal(0.0, 0.006, size=len(y))
        return (y * 0.8 + hum + noise).astype(np.float32)

    if profile == "hot_clipping_mic":
        # +6 dB hot gain with soft saturation
        y = np.tanh(y * 2.0) * 0.92
        return y.astype(np.float32)

    return y.astype(np.float32)


def audio_to_wav_bytes(audio: np.ndarray, sample_rate: int = 22050) -> bytes:
    pcm = np.clip(audio, -1.0, 1.0)
    pcm16 = (pcm * 32767.0).astype(np.int16)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm16.tobytes())
    return buf.getvalue()
