# Musix Technical Architecture

This document outlines the internal architecture, DSP/MIR pipeline, data model, and security boundaries of **Musix**.

---

## 1. High-Level System Architecture

```mermaid
flowchart LR
  Web["Web / iPad Studio (React 19 + OSMD)"] --> API["FastAPI Backend (services/api)"]
  Mobile["Expo Mobile App (iOS / Android)"] --> API
  API --> DB["SQLAlchemy Async DB (SQLite / PostgreSQL)"]
  API --> Store["Object Storage (Local FS or Backblaze B2 S3v4)"]
  API --> MIR["MIR & Sheet Engine (services/mir_worker)"]
  API --> Proxy["SSRF-Hardened BYOK AI Proxy (/api/ai/proxy)"]
  Proxy --> LLM["Gemini / Claude / OpenAI / OpenRouter / Ollama / CLI Bridge"]
```

---

## 2. Device-Agnostic Audio MIR Pipeline (`services/mir_worker`)

Musix is designed to judge **musical execution**, never microphone fidelity:

1. **Audio Transcription (`audio_transcriber.py`)**
   - Decodes 16/24-bit WAV natively (with `scipy.signal.resample_poly`) and non-WAV formats (M4A/MP3/WebM/OGG) via `ffmpeg`.
   - Builds an 88-key narrowband peak-preserving STFT filterbank (`A0`–`C8`).
   - Applies per-pitch 35th-percentile temporal noise-floor subtraction to suppress stationary room hum (60/120 Hz) and fan noise.
   - Recovers bass fundamentals rolled off by phone microphones using 2nd/3rd/4th harmonic evidence.
   - Detects acoustic sustain pedal spans directly from post-onset spectral decay tails (zero ground-truth substitution).

2. **Semi-Global Subsequence Alignment (`aligner.py`)**
   - Groups simultaneous score and performed notes into chord frames and aligns them via semi-global dynamic programming (free start and free end along the score).
   - Handles partial-piece practice (`m.17–32`), mid-take pauses, stutters, and wrong notes cleanly.
   - Computes onset-to-next-measure-onset `measure_time_bounds` so pedaled resonance tails never distort bar boundaries.

3. **6-Axis Genre-Aware Grading (`grader.py`)**
   - Supports `classical`, `pop_acg`, `jazz`, and `contemporary` tolerance profiles.
   - **Pitch & Voices**: Exact match rate with bar-level wrong/missed note pinpointing.
   - **Rhythm & Tempo**: Pause-tolerant MAD/IQR beat stability + simultaneous-onset hand asynchrony (ms).
   - **Relative Dynamics**: Within-hand relative velocity normalization (canceling mic bass/treble EQ tilt and gain differences), dynamic spread, crescendo/diminuendo compliance, and simultaneous-onset melody voicing separation (dB).
   - **Sustain Pedal**: Harmonic blur across chord changes, syncopated clean changes, and dry gaps.
   - **Deterministic Coach + Optional BYOK LLM Coach**: Every session produces grounded bar-anchored drills deterministically, optionally enhanced by the user's BYOK model.

---

## 3. Clean Sheet Studio Pipelines

- **Hybrid OMR (`omr_engine.py`)**: Rasterizes PDFs (`pypdfium2` with bounded scale) and validates image pixel budgets (`<= 25 MP`), runs adaptive shadow thresholding, auto-deskew, 5-line stave detection, `binary_fill_holes` hollow half-note preservation, and synchronized RH/LH x-column MusicXML engraving (rejecting blank scans instead of fabricating notes).
- **Audio-Assisted Score Refinement (`score_refiner.py`)**: Aligns reference piano audio/MIDI to an edition to propose non-destructive `score_diff`, `reference_dynamics`, `ai_pedal`, and `reference_tempo` overlays. `apply_refinements_to_musicxml` materializes user-accepted items into a brand-new clean Edition while preserving the original edition.
- **Pure Audio-to-Score Drafting (`audio_drafter.py`)**: Estimates tempo (folded IOI histogram), meter (`3/4` vs `4/4`), key signature (Krumhansl-Schmuckler pitch-class analysis with exact MIDI octave verification), voice-continuity RH/LH splitting, playable single-hand chord pruning (`<= 12` semitones), and inferred dynamics/pedal markings.
- **4-Axis Sheet Quality & Audio-Fidelity Judge (`judge_sheet_quality`)**: Scores Engraving Cleanliness, Expressive Detail, Playability, and Audio Fidelity (exact pitch match, completeness, relative dynamic correlation, and genuine measure-level pedal F1).

---

## 4. Security & Reliability Boundaries

- **SSRF-Hardened AI Proxy (`services/api/app/ai_proxy.py`)**: Validates target hosts via async DNS resolution, unwraps IPv4-mapped IPv6 addresses, blocks loopback/private/link-local/metadata IPs (except explicitly allowlisted Ollama / Local CLI Bridge ports), anchors allowed AI paths, and enforces origin-locked stored API key injection (preventing key exfiltration across origins).
- **Secrets & Settings (`settings_store.py`)**: Atomic file writes with `0o600` permissions and masked secret round-tripping.
- **Upload & Storage Guards (`main.py`, `storage.py`)**: Bounded streaming uploads (`15 MB` sheets, `25 MB` audio/scans), extension allowlists, `Path.is_relative_to` traversal protection, HTTPS non-private B2 endpoint validation, and storage cleanup rollback if DB commits fail.
- **UI Design Guardrails (`apps/web/src/uiStandards.guard.test.ts`)**: Automated Vitest guard banning Material UI imports and native OS emojis in UI chrome to enforce the Atelier Ivory & Charcoal visual standard.
