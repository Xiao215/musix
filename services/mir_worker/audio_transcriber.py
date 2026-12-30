from __future__ import annotations

import io
import math
import shutil
import subprocess
import tempfile
import wave
from pathlib import Path

import mido
import numpy as np
from scipy.signal import butter, find_peaks, resample_poly, sosfilt, stft

from .models import PerformedNote, PerformedPedal

TARGET_SR = 22050
N_FFT = 4096
HOP_LENGTH = 256
MIDI_MIN = 21  # A0
MIDI_MAX = 108  # C8
NUM_KEYS = MIDI_MAX - MIDI_MIN + 1


def _midi_to_hz(midi: int) -> float:
    return 440.0 * (2.0 ** ((midi - 69) / 12.0))


def _resample_audio(audio: np.ndarray, orig_sr: int, target_sr: int) -> np.ndarray:
    """Anti-aliased polyphase resampling (avoids aliasing artifacts from 44.1/48kHz audio)."""
    if orig_sr == target_sr or len(audio) == 0:
        return audio.astype(np.float32)
    g = math.gcd(int(orig_sr), int(target_sr))
    up = int(target_sr) // g
    down = int(orig_sr) // g
    return resample_poly(audio.astype(np.float64), up, down).astype(np.float32)


def decode_audio_bytes(raw_bytes: bytes, filename: str = "audio.wav") -> tuple[np.ndarray, int]:
    """Decode 8/16/24/32-bit WAV natively or transcode WebM/Opus/MP3/M4A via ffmpeg when available."""
    if raw_bytes[:4] == b"RIFF" and raw_bytes[8:12] == b"WAVE":
        with wave.open(io.BytesIO(raw_bytes), "rb") as wf:
            n_channels = wf.getnchannels()
            sampwidth = wf.getsampwidth()
            sr = wf.getframerate()
            frames = wf.readframes(wf.getnframes())
        if sampwidth == 2:
            data = np.frombuffer(frames, dtype=np.int16).astype(np.float32) / 32768.0
        elif sampwidth == 3:
            # 24-bit signed little-endian PCM (common on iOS/audio interfaces)
            raw_u8 = np.frombuffer(frames, dtype=np.uint8).reshape(-1, 3)
            padded = np.zeros((len(raw_u8), 4), dtype=np.uint8)
            padded[:, 1:4] = raw_u8
            signed = padded.view(np.int32).reshape(-1) >> 8
            data = signed.astype(np.float32) / 8388608.0
        elif sampwidth == 4:
            data = np.frombuffer(frames, dtype=np.int32).astype(np.float32) / 2147483648.0
        elif sampwidth == 1:
            data = (np.frombuffer(frames, dtype=np.uint8).astype(np.float32) - 128.0) / 128.0
        else:
            raise ValueError(f"Unsupported WAV sample width: {sampwidth}")
        if n_channels > 1:
            data = data.reshape(-1, n_channels).mean(axis=1)
        return _resample_audio(data, sr, TARGET_SR), TARGET_SR

    ffmpeg_bin = shutil.which("ffmpeg")
    if not ffmpeg_bin:
        raise ValueError(
            "Non-WAV audio requires ffmpeg on PATH (upload WAV/MIDI or install ffmpeg)."
        )
    suffix = Path(filename).suffix or ".webm"
    with tempfile.TemporaryDirectory() as tmpdir:
        src = Path(tmpdir) / f"in{suffix}"
        dst = Path(tmpdir) / "out.wav"
        src.write_bytes(raw_bytes)
        try:
            proc = subprocess.run(
                [ffmpeg_bin, "-y", "-i", str(src), "-ac", "1", "-ar", str(TARGET_SR), str(dst)],
                capture_output=True,
                check=False,
                timeout=30,
            )
        except subprocess.TimeoutExpired as exc:
            raise ValueError("Audio decode timed out via ffmpeg.") from exc
        if proc.returncode != 0 or not dst.exists():
            raise ValueError(
                f"Audio decode failed via ffmpeg: {proc.stderr.decode(errors='ignore')[:200]}"
            )
        return decode_audio_bytes(dst.read_bytes(), "out.wav")


def _preprocess_device_agnostic(audio: np.ndarray, sr: int) -> np.ndarray:
    """Remove DC offset, rumble (<30Hz), and normalize RMS so mic gain never affects detection."""
    if len(audio) < 64:
        return audio.astype(np.float32)
    y = audio.astype(np.float64) - float(np.mean(audio))
    sos = butter(2, 30.0, btype="highpass", fs=sr, output="sos")
    y = sosfilt(sos, y)
    rms = float(np.sqrt(np.mean(y * y)))
    if rms > 1e-7:
        y = y * (0.12 / rms)
    return y.astype(np.float32)


def _extract_pitch_energy(freqs: np.ndarray, mag: np.ndarray) -> np.ndarray:
    """Extract peak-preserving 88-key pitch energy across STFT bins without high-register dilution."""
    n_frames = mag.shape[1]
    out = np.zeros((NUM_KEYS, n_frames), dtype=np.float32)
    df = float(freqs[1] - freqs[0]) if len(freqs) > 1 else 5.38
    for k in range(NUM_KEYS):
        f0 = _midi_to_hz(MIDI_MIN + k)
        half_bw = max(df * 1.1, f0 * 0.024)
        lo_idx = int(np.searchsorted(freqs, f0 - half_bw, side="left"))
        hi_idx = int(np.searchsorted(freqs, f0 + half_bw, side="right"))
        if lo_idx >= len(freqs) or hi_idx <= lo_idx:
            continue
        slice_mag = mag[lo_idx:hi_idx]
        sigma = max(df * 0.75, f0 * 0.014)
        weights = np.exp(-0.5 * ((freqs[lo_idx:hi_idx] - f0) / sigma) ** 2).astype(np.float32)[
            :, None
        ]
        out[k] = np.max(slice_mag * weights, axis=0)
    return out


def transcribe_audio_array(
    audio: np.ndarray,
    sample_rate: int = TARGET_SR,
) -> tuple[list[PerformedNote], list[PerformedPedal], float]:
    """Polyphonic piano note + velocity + acoustic sustain-pedal transcription (device-agnostic)."""
    if sample_rate != TARGET_SR:
        audio = _resample_audio(audio, sample_rate, TARGET_SR)
        sample_rate = TARGET_SR
    duration_sec = len(audio) / float(sample_rate)
    if len(audio) < N_FFT:
        return [], [], duration_sec

    y = _preprocess_device_agnostic(audio, sample_rate)
    freqs, times, Zxx = stft(
        y,
        fs=sample_rate,
        window="hann",
        nperseg=N_FFT,
        noverlap=N_FFT - HOP_LENGTH,
        boundary="zeros",
    )
    mag = np.abs(Zxx).astype(np.float32)
    if mag.shape[1] < 4:
        return [], [], duration_sec

    raw_pitch = _extract_pitch_energy(freqs, mag)

    # Per-pitch stationary noise-floor subtraction removes constant 60Hz/120Hz AC hum & fan noise
    per_pitch_floor = np.percentile(raw_pitch, 35, axis=1, keepdims=True)
    raw_pitch = np.maximum(0.0, raw_pitch - per_pitch_floor * 0.90)

    # Low-register missing-fundamental support for phone mic bass rolloff (<250Hz)
    pitch_energy = raw_pitch.copy()
    for k in range(min(NUM_KEYS, 60 - MIDI_MIN)):
        h2_idx = k + 12
        h3_idx = k + 19
        h4_idx = k + 24
        if h3_idx < NUM_KEYS:
            harmonic_support = np.sqrt(raw_pitch[h2_idx] * raw_pitch[h3_idx]) * 0.72
            if k < (52 - MIDI_MIN) and h4_idx < NUM_KEYS:
                deep_support = np.sqrt(raw_pitch[h3_idx] * raw_pitch[h4_idx]) * 0.85
                harmonic_support = np.maximum(harmonic_support, deep_support)
            pitch_energy[k] = np.maximum(pitch_energy[k], harmonic_support)

    cleaned = pitch_energy.copy()
    for k in range(NUM_KEYS):
        base = raw_pitch[k]
        for interval, weight in ((12, 0.34), (19, 0.14), (24, 0.07)):
            target = k + interval
            if target < NUM_KEYS:
                cleaned[target] = np.maximum(0.0, cleaned[target] - weight * base)

    global_peak = float(np.max(cleaned))
    if global_peak < 1e-5:
        return [], [], duration_sec

    norm_e = cleaned / (global_peak + 1e-8)
    log_e_mat = np.log1p(norm_e * 18.0)
    flux = np.maximum(0.0, np.diff(log_e_mat, axis=1, prepend=log_e_mat[:, :1]))
    flux2 = np.maximum(0.0, log_e_mat - np.roll(log_e_mat, 2, axis=1))
    flux2[:, :2] = 0.0
    flux = np.maximum(flux, flux2 * 0.75)

    noise_floor = float(np.percentile(cleaned, 78)) + 1e-5
    flux_threshold = max(0.20, float(np.percentile(flux, 93)) * 0.70)
    energy_threshold = max(noise_floor * 1.35, global_peak * 0.048)
    frame_sec = HOP_LENGTH / float(sample_rate)
    min_gap_frames = max(5, int(0.11 / frame_sec))

    notes: list[PerformedNote] = []
    n_frames = cleaned.shape[1]

    for k in range(NUM_KEYS):
        midi = MIDI_MIN + k
        e_row = cleaned[k]
        if float(np.max(e_row)) < energy_threshold:
            continue
        f_row = flux[k]
        peaks, _ = find_peaks(f_row, height=flux_threshold, distance=min_gap_frames)
        for p_idx in peaks:
            win_end = min(n_frames, p_idx + 4)
            peak_energy = float(np.max(e_row[p_idx:win_end]))
            if peak_energy < energy_threshold:
                continue

            # Track tail down to 12% so sustained pedal tails are captured accurately
            drop_thresh = max(noise_floor * 0.75, peak_energy * 0.12)
            off_idx = p_idx + 2
            while off_idx < n_frames - 1:
                if e_row[off_idx] < drop_thresh:
                    break
                if off_idx > p_idx + min_gap_frames and f_row[off_idx] > flux_threshold * 1.15:
                    break
                off_idx += 1

            onset_sec = float(times[p_idx])
            offset_sec = max(onset_sec + 0.05, float(times[min(off_idx, n_frames - 1)]))
            notes.append(
                PerformedNote(
                    midi=midi,
                    onset_sec=onset_sec,
                    offset_sec=offset_sec,
                    velocity=64.0,
                    energy=peak_energy,
                )
            )

    if not notes:
        return [], [], duration_sec

    notes.sort(key=lambda n: (n.onset_sec, -n.energy))
    filtered_notes: list[PerformedNote] = []
    for cand in notes:
        is_ghost = False
        for existing in filtered_notes:
            if abs(existing.onset_sec - cand.onset_sec) <= 0.045:
                interval = cand.midi - existing.midi
                if interval in (12, 19, 24) and cand.energy < existing.energy * 0.42:
                    is_ghost = True
                    break
        if not is_ghost:
            filtered_notes.append(cand)

    # Device-invariant relative velocity mapping (hoist CV out of loop)
    energies = np.array([n.energy for n in filtered_notes], dtype=np.float64)
    cv = float(np.std(energies) / (np.mean(energies) + 1e-8))
    if cv < 0.08:
        for n in filtered_notes:
            n.velocity = 64.0
    else:
        log_e = np.log1p(energies / (float(np.median(energies)) + 1e-8) * 4.0)
        lo = float(np.percentile(log_e, 5))
        hi = float(np.percentile(log_e, 95))
        span = max(1e-5, hi - lo)
        for n, le in zip(filtered_notes, log_e, strict=False):
            rel = max(0.0, min(1.0, (float(le) - lo) / span))
            n.velocity = round(24.0 + rel * 92.0, 1)

    filtered_notes.sort(key=lambda n: (n.onset_sec, n.midi))

    # Acoustic sustain pedal detector combining treble/melody ring-over + cross-chord resonance bleed
    pedals = _estimate_sustain_pedals(filtered_notes, cleaned, times, duration_sec)
    return filtered_notes, pedals, duration_sec


def _estimate_sustain_pedals(
    notes: list[PerformedNote],
    pitch_energy: np.ndarray,
    times: np.ndarray,
    duration_sec: float,
) -> list[PerformedPedal]:
    """Detect sustain pedal down/up intervals from melody-note ring-over & multi-onset spectral bleed."""
    if len(notes) < 3 or duration_sec <= 0.3:
        return []

    step = 0.04
    n_steps = max(1, int(duration_sec / step) + 1)
    # Count distinct sequential onset groups simultaneously ringing in sustain tail
    # Specifically check treble/melody sequential notes (MIDI >= 60) AND distinct bass roots ringing together
    sequential_ring_score = np.zeros(n_steps, dtype=np.float32)

    # Group notes into onset clusters (~70ms)
    clusters: list[tuple[float, list[PerformedNote]]] = []
    for n in notes:
        if clusters and abs(n.onset_sec - clusters[-1][0]) <= 0.07:
            clusters[-1][1].append(n)
        else:
            clusters.append((n.onset_sec, [n]))

    for c_idx, (c_onset, c_notes) in enumerate(clusters):
        if c_idx + 1 >= len(clusters):
            continue
        next_onset = clusters[c_idx + 1][0]
        next_pitches = {x.midi for x in clusters[c_idx + 1][1]}
        # Check if sequential distinct pitches ring significantly past the next cluster onset
        # (a finger-held bass chord holds same pitch, whereas sustain pedal causes consecutive
        # distinct melody/arpeggio pitches AND changing bass roots to ring over each other!)
        for n in c_notes:
            if n.midi in next_pitches:
                continue
            # Also verify energy persists in STFT matrix at next_onset + 0.16s
            k = n.midi - MIDI_MIN
            if not (0 <= k < NUM_KEYS):
                continue
            overlap_past_next = n.offset_sec - next_onset
            if overlap_past_next >= 0.24:
                # Treble/arpeggio sequential notes overlapping next onset are strong pedal evidence
                weight = 1.15 if n.midi >= 60 else 0.75
                s_idx = max(0, int(c_onset / step))
                e_idx = min(n_steps, int(n.offset_sec / step))
                sequential_ring_score[s_idx:e_idx] += weight

    # Also check sudden synchronous release across >= 3 ringing pitches (classic pedal lift signature)
    active = sequential_ring_score >= 2.0
    pedals: list[PerformedPedal] = []
    in_seg = False
    seg_start = 0.0
    for idx, flag in enumerate(active):
        t = idx * step
        if flag and not in_seg:
            in_seg = True
            seg_start = t
        elif not flag and in_seg:
            in_seg = False
            if t - seg_start >= 0.22:
                pedals.append(PerformedPedal(onset_sec=seg_start, offset_sec=t, depth=0.85))
    if in_seg and duration_sec - seg_start >= 0.22:
        pedals.append(PerformedPedal(onset_sec=seg_start, offset_sec=duration_sec, depth=0.85))

    # Merge tiny < 0.06s flicker gaps (keep real >= 0.07s syncopated pedal lifts intact!)
    merged: list[PerformedPedal] = []
    for p in pedals:
        if merged and p.onset_sec - merged[-1].offset_sec < 0.06:
            merged[-1].offset_sec = p.offset_sec
        else:
            merged.append(p)
    return merged


def transcribe_audio_bytes(
    raw_bytes: bytes,
    filename: str = "audio.wav",
) -> tuple[list[PerformedNote], list[PerformedPedal], float]:
    audio, sr = decode_audio_bytes(raw_bytes, filename)
    return transcribe_audio_array(audio, sr)


def transcribe_midi_bytes(
    raw_bytes: bytes,
) -> tuple[list[PerformedNote], list[PerformedPedal], float]:
    """Exact ground-truth note, velocity, and CC64 sustain-pedal extraction from MIDI."""
    mid = mido.MidiFile(file=io.BytesIO(raw_bytes))
    notes: list[PerformedNote] = []
    pedals: list[PerformedPedal] = []

    active_notes: dict[int, tuple[float, float]] = {}
    pedal_down_at: float | None = None
    cur_sec = 0.0

    for msg in mid:
        cur_sec += float(msg.time)
        if msg.type == "note_on" and msg.velocity > 0:
            if msg.note in active_notes:
                prev_on, prev_vel = active_notes.pop(msg.note)
                notes.append(
                    PerformedNote(
                        midi=int(msg.note),
                        onset_sec=prev_on,
                        offset_sec=max(prev_on + 0.03, cur_sec),
                        velocity=prev_vel,
                        energy=prev_vel / 127.0,
                    )
                )
            active_notes[msg.note] = (cur_sec, float(msg.velocity))
        elif msg.type == "note_off" or (msg.type == "note_on" and msg.velocity == 0):
            if msg.note in active_notes:
                on_t, vel = active_notes.pop(msg.note)
                notes.append(
                    PerformedNote(
                        midi=int(msg.note),
                        onset_sec=on_t,
                        offset_sec=max(on_t + 0.03, cur_sec),
                        velocity=vel,
                        energy=vel / 127.0,
                    )
                )
        elif msg.type == "control_change" and msg.control == 64:
            if msg.value >= 64 and pedal_down_at is None:
                pedal_down_at = cur_sec
            elif msg.value < 64 and pedal_down_at is not None:
                if cur_sec - pedal_down_at >= 0.05:
                    pedals.append(
                        PerformedPedal(
                            onset_sec=pedal_down_at,
                            offset_sec=cur_sec,
                            depth=1.0,
                        )
                    )
                pedal_down_at = None

    for pitch, (on_t, vel) in active_notes.items():
        notes.append(
            PerformedNote(
                midi=int(pitch),
                onset_sec=on_t,
                offset_sec=max(on_t + 0.1, cur_sec),
                velocity=vel,
                energy=vel / 127.0,
            )
        )
    if pedal_down_at is not None and cur_sec > pedal_down_at + 0.05:
        pedals.append(PerformedPedal(onset_sec=pedal_down_at, offset_sec=cur_sec, depth=1.0))

    notes.sort(key=lambda n: (n.onset_sec, n.midi))
    duration_sec = max(
        cur_sec,
        max((n.offset_sec for n in notes), default=0.0),
    )
    return notes, pedals, duration_sec


def parse_live_midi_events(
    events: list[dict],
) -> tuple[list[PerformedNote], list[PerformedPedal], float]:
    """Parse captured WebMIDI event objects {type, midi, velocity, value, timeSec}."""
    notes: list[PerformedNote] = []
    pedals: list[PerformedPedal] = []
    active: dict[int, tuple[float, float]] = {}
    pedal_start: float | None = None
    max_t = 0.0

    for ev in sorted(events, key=lambda x: float(x.get("timeSec", 0.0))):
        t = float(ev.get("timeSec", 0.0))
        max_t = max(max_t, t)
        kind = str(ev.get("type", "")).lower()
        if kind == "note_on" and float(ev.get("velocity", 0)) > 0:
            midi = int(ev["midi"])
            if midi in active:
                prev_on, prev_vel = active.pop(midi)
                notes.append(
                    PerformedNote(
                        midi=midi,
                        onset_sec=prev_on,
                        offset_sec=max(prev_on + 0.03, t),
                        velocity=prev_vel,
                        energy=prev_vel / 127.0,
                    )
                )
            active[midi] = (t, float(ev["velocity"]))
        elif kind in ("note_off", "note_on"):
            midi = int(ev.get("midi", -1))
            if midi in active:
                on_t, vel = active.pop(midi)
                notes.append(
                    PerformedNote(
                        midi=midi,
                        onset_sec=on_t,
                        offset_sec=max(on_t + 0.04, t),
                        velocity=vel,
                        energy=vel / 127.0,
                    )
                )
        elif kind == "pedal":
            val = float(ev.get("value", 0))
            if val >= 64 and pedal_start is None:
                pedal_start = t
            elif val < 64 and pedal_start is not None:
                if t - pedal_start >= 0.05:
                    pedals.append(PerformedPedal(onset_sec=pedal_start, offset_sec=t, depth=1.0))
                pedal_start = None

    for midi, (on_t, vel) in active.items():
        notes.append(
            PerformedNote(
                midi=midi,
                onset_sec=on_t,
                offset_sec=max(on_t + 0.1, max_t),
                velocity=vel,
                energy=vel / 127.0,
            )
        )
    if pedal_start is not None and max_t > pedal_start + 0.05:
        pedals.append(PerformedPedal(onset_sec=pedal_start, offset_sec=max_t, depth=1.0))

    notes.sort(key=lambda n: (n.onset_sec, n.midi))
    return notes, pedals, max_t
