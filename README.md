# Musix — AI Piano Practice Analyzer & Intelligent Sheet Music Studio

Musix is a clean, device-agnostic piano practice studio and sheet music workbench built for real long-term daily practice across **Web / iPad** and **Mobile (Expo React Native)**.

Instead of judging your microphone or room acoustics, Musix aligns your playing (microphone audio, uploaded recordings, or live USB/Bluetooth MIDI) to canonical MusicXML scores and grades **musical execution**: pitch & voices, rhythm & rubato, relative dynamics (`pp`–`ff`, `cresc.`/`dim.`, melody voicing), sustain pedal clarity (`Ped.`/`*`, harmonic blur, syncopated pedaling, dry gaps), and articulation.

---

## Core Capabilities

### 1. Device-Agnostic Piano Practice Studio
- **Never judges mic quality**: Uses peak-preserving 88-key polyphonic transcription, per-pitch stationary hum/noise subtraction, low-register harmonic recovery (for phone-mic bass rolloff), and within-hand relative dynamics normalization (`deviceInvariantNormalized: true`).
- **Semi-global subsequence alignment**: Practice measures 17–32, pause mid-take, or restart a phrase without breaking measure alignment or rhythm stability.
- **6-Axis Musical Breakdown**: Pitch & Voices, Rhythm & Tempo (with hand asynchrony in ms), Relative Dynamics, Sustain Pedal Artistry, Articulation, and Melody Voicing separation.
- **Interactive Score, Expressive Preview & Companion Tools**:
  - OpenSheetMusicDisplay (OSMD) engraving with **Score Map Harmony & Pedal Playhead** (live `Playing m.X` indicator, chord labels, `Ped.` lamp, click any bar to seek) and bar-level practice heatmaps
  - **Expressive Concert-Piano Preview Player**: Velocity-mapped harmonic brightness, string inharmonicity, unison detuning, sustain-pedal resonance, and room ambience — with **Both / RH / LH** hands-separate audition, **AI Pedal/Dyn ON vs. Raw Score** toggle, `0.7x`/`0.85x`/`1.0x` tempo control, and HTTP `206 Partial Content` range seeking
  - **A–B Section Drill Loop** (works in both **A · My Take** and **B · Preview** modes) + time-signature-aware WebAudio lookahead metronome
  - **Practice History & Multi-Axis Trend Chart** filterable by piece/edition
  - **Export Practice Report** as Markdown (`.md`) or structured JSON (`.json`)
  - **Keyboard Shortcuts** (`Space`, `J`/`L`, `A`/`B`, `1`/`2`/`3`, `Ctrl+I` / `⌘I`, `?`, `Esc`)

### 2. Intelligent Sheet Music Studio & Music-Theory Auto-Annotator
- **Work → Edition Version Trees**: Deduplicates editions by pitch-contour hash while keeping multiple clean editions per work.
- **Music-Theory & Harmonic Auto-Annotator**: Analyzes chord progressions, mid-bar harmonic shifts, melodic apexes, and stylistic texture to propose syncopated sustain pedal (`ai_pedal`), phrasing dynamics (`reference_dynamics`), cadence rubato (`reference_tempo`), and wide-leap fingerings (`fingering`) — while preserving dry finger-legato clarity on Baroque/contrapuntal repertoire and supporting 1-click atomic **Accept All**.
- **Hybrid PDF / Photo OMR**: Converts PDFs and smartphone sheet photos into clean canonical Grand-Staff MusicXML (adaptive shadow thresholding, auto-deskew, 5-line stave detection, hollow half-note preservation, plus optional BYOK Vision expressive marking extraction).
- **Audio-Assisted Score Refinement**: Aligns a reference piano recording against an existing (messy or unannotated) edition to propose non-destructive overlays (`score_diff`, `reference_dynamics`, `ai_pedal`, `reference_tempo`) and materializes accepted overlays into a **brand-new clean Edition** while leaving the original untouched.
- **Pure Audio-to-Score Drafting**: Upload any solo piano audio/MIDI recording (including your own film or anime piano recordings) to transcribe a playable Grand-Staff MusicXML score with tempo & meter estimation, Krumhansl-Schmuckler enharmonic key spelling, hand separation, and inferred expression.
- **4-Axis Sheet Quality & Audio-Fidelity Judge**: Evaluates any sheet edition on **Engraving Cleanliness**, **Expressive Detail**, **Playability**, and optional **Audio Fidelity** (exact pitch match %, completeness %, dynamic match %, and measure-level pedal F1).
- **Open Repertoire Catalog**: Includes public-domain IMSLP/OpenScore idioms, original royalty-free Ghibli-idiom film piano studies (*Windmill Waltz in D Minor*, *Summer Cloud Reverie*), and an unannotated benchmark draft to test Audio Refinement in one click.

### 3. Antigravity-Style AI Side Panel & BYOK Providers
- **Collapsible AI Sheet Assistant (`Ctrl+I` / `⌘I`)**: Right-docked desktop panel (slide-over drawer on mobile/tablet) available across Practice, Sheets, and Progress.
- **`@` Context References**: Auto-attaches the active edition and lets you reference any sheet edition in your library (including multi-sheet comparisons), pinned measures (`@m.4`, `@m.1–4`, or 1-click `Ask AI · m.X` on the Score Map), `@Latest Take`, and `@Sheet Quality Judge`.
- **Grounded Answers & Studio Actions**: Works out-of-the-box via Musix's deterministic **Local Music Theory Engine** and upgrades seamlessly when a BYOK LLM is connected — rendering clickable `[m.4]` measure jump pills and 1-click studio actions (`Preview from m.X`, `Loop Weakest m.X–Y`, `Auto-Annotate Pedal`, `Open Refine & Judge`).
- **Bring-Your-Own-Key (BYOK) Providers** inherited from [`Xiao215/openvideo`](https://github.com/Xiao215/openvideo): Supports **Gemini**, **Claude (Anthropic)**, **OpenAI**, **OpenRouter**, **Ollama (Local)**, **Local CLI Bridge (`127.0.0.1:8787/v1`)**, and **Custom OpenAI-Compatible** endpoints with SSRF-hardened proxy (`/api/ai/proxy`), live `/models` discovery, and `0o600` atomic settings storage.

### 4. Backblaze B2 + Local Zero-Config Storage
- Works out of the box with local filesystem object storage (`.musix-data/storage/`).
- Switch to **Backblaze B2 (10 GB Free Tier)** + optional **Cloudflare CDN** (zero-egress Bandwidth Alliance) directly in Studio Settings → Storage with S3v4 presigned uploads.

---

## Repository Layout

```text
musix/
├── apps/
│   ├── web/                  # React 19 + Vite + TypeScript + OSMD Web/iPad Studio
│   └── mobile/               # Expo SDK 52 React Native companion (iOS WAV / Android M4A + OSMD WebView)
├── packages/
│   └── music-core/           # Shared TypeScript domain types, BYOK presets/client, scoring helpers
├── services/
│   ├── api/                  # FastAPI async backend (SQLite/PostgreSQL, B2 storage, SSRF-hardened AI proxy)
│   └── mir_worker/           # Audio transcription, semi-global aligner, 6-axis grader, OMR, refiner, drafter, catalog
├── tests/                    # Pytest MIR, acoustic device-invariance, OMR, refinement, drafting, & security suites
├── docs/ARCHITECTURE.md      # Technical architecture & DSP pipeline documentation
└── .github/workflows/ci.yml  # Full CI verification pipeline
```

---

## Quick Start

### Prerequisites
- **Node.js 20+** and **pnpm 12+**
- **Python 3.12+**
- **`ffmpeg`** (optional, used for decoding MP3/M4A/WebM/OGG uploads; WAV and MIDI work natively)

### 1. Install Dependencies
```bash
pnpm install

python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
```

### 2. Run Backend + Web Studio
```bash
pnpm dev
```
Or start each process separately:
```bash
# Terminal 1 — FastAPI Studio API (port 8000)
pnpm dev:api

# Terminal 2 — Vite Web Studio (port 5173)
pnpm dev:web
```
Open `http://127.0.0.1:5173` in your browser.

### 3. Run Mobile Companion (Expo)
```bash
cd apps/mobile
npm install
npx expo start
```
Set your Musix API server URL inside the mobile **Settings** tab (e.g. `http://<your-lan-ip>:8000`).

---

## Verification & Testing

Run the full verification suite across TypeScript, React UI guardrails, Python MIR/OMR/Refinement/Security, Ruff lint, and Vite production build:

```bash
pnpm check
```

Individual test commands:
```bash
pnpm typecheck      # Build @musix/music-core + tsc --noEmit across workspaces
pnpm test:ts        # Vitest unit tests (music-core, mobile bridge, report export, UI standards guard)
pnpm test:py        # Full Pytest suite (acoustic device invariance, pedal detection, OMR, refinement, SSRF)
pnpm test:py:cov    # Pytest with line-by-line coverage report
pnpm lint:py        # Ruff linter across services/ and tests/
pnpm build          # Production Vite build (with lazy OSMD chunk splitting)
```

---

## Backblaze B2 Free-Tier Setup (Optional)

1. Create a private Backblaze B2 bucket (10 GB free).
2. Generate an Application Key scoped to that bucket.
3. Open **Settings → Storage** in Musix Web Studio and enter your B2 Endpoint (`https://s3.<region>.backblazeb2.com`), Bucket Name, Region, Key ID, and Application Key (plus optional Cloudflare CDN URL).
4. Or set environment variables (`B2_ENDPOINT_URL`, `B2_BUCKET_NAME`, `B2_REGION`, `B2_KEY_ID`, `B2_APPLICATION_KEY`, and optional `B2_PUBLIC_CDN_URL`).
