# Musix Engineering & UI Guidelines

## 1. Root-Cause First (Anti-Convergence Rule — Inherited from OpenVideo)
- **Fix bugs in code, MIR algorithms, parsers, and renderers — never with niche prompt patches.** When transcription, score alignment, dynamic grading, pedal blur detection, or OMR fails on a sample piece, fix the underlying signal processing, alignment model, MusicXML normalizer, or scoring math instead of appending hacky instructions to AI Coach prompts.
- **Genre-neutral coaching & grading defaults.** Respect the active genre profile (`classical`, `pop_acg`, `jazz`, `contemporary`) cleanly through explicit parameters. Never hardcode a single repertoire aesthetic or reference piece into prompts.
- **Device-invariant musical judgment.** Never grade audio quality, room acoustics, or microphone noise floor. All dynamics grading must be normalized relative to each recording's internal velocity/energy distribution.
- **Grounded AI Coach.** Every measure number, wrong note, dynamic issue, or pedal observation cited by the AI Coach must originate from verified MIR structured outputs.

## 2. Modern Studio UI Standards (Zero Material UI)
- **No native OS emojis in UI chrome.** Always use crisp vector icons from `lucide-react`.
- **Clean, restrained modern editorial aesthetic.** Warm paper canvas for sheet music reading, refined neutral surfaces, clear typographic hierarchy, generous whitespace, subtle 1px hairlines — no Materialize/Material UI styling, no purple-on-dark tropes, no glowing borders, no gradient text, no icon-stuffed bento boxes, no over-nested cards.
- **Containment at every viewport.** Controls, badges, measure tags, and overlays must never overflow or clip across Desktop, iPad, and Mobile widths.

## 3. Security & BYOK Hygiene
- All outbound BYOK AI requests from the web client must route through the SSRF-hardened `/api/ai/proxy` (DNS resolution, private/metadata IP blocking, allowlisted AI paths, loopback allowlist).
- Local user settings containing API keys or B2 credentials are written atomically with `0o600` permissions and masked in API responses unless explicitly needed.

## 4. Verification Before Commit
- Always run `pnpm check` (TypeScript typecheck + Vitest + pytest + ruff + production build) before committing.
- Inspect `git status --short` and stage exact files.
