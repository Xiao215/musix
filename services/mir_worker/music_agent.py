from __future__ import annotations

import asyncio
import json
import re
import time
from collections import defaultdict
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from .catalog import search_open_catalog
from .models import ParsedScore, ScoreNote
from .music_assistant import (
    AssistantEditionInput,
    _collect_active_overlay_summary,
    _safe_float,
    _safe_int,
    _summarize_measure_notes,
    build_music_assistant_response,
)
from .score_composer import compose_musicxml_from_spec
from .score_refiner import _midi_to_pitch_name, judge_sheet_quality
from .sheet_annotator import _has_genuine_midbar_harmony_shift, _is_baroque_or_dry_texture

VALID_AGENT_OVERLAY_TYPES = {
    "ai_pedal",
    "reference_dynamics",
    "reference_tempo",
    "score_diff",
    "fingering",
}

VALID_STUDIO_ACTION_KINDS = {
    "jump_measure",
    "preview_measure",
    "set_loop",
    "auto_annotate",
    "open_refine",
    "import_catalog",
}


@dataclass
class AgentToolLogEntry:
    name: str
    label: str
    ok: bool
    summary: str
    duration_ms: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "label": self.label,
            "ok": self.ok,
            "summary": self.summary,
            "durationMs": self.duration_ms,
        }


@dataclass
class LoadedEditionContext:
    edition_id: str
    work_id: str
    work_title: str
    composer: str
    edition_label: str
    genre_profile: str
    score: ParsedScore
    xml_bytes: bytes
    overlays: list[dict]


@dataclass
class MusicAgentHooks:
    list_works: Callable[[], Awaitable[list[dict]]]
    load_edition: Callable[[str], Awaitable[LoadedEditionContext | None]]
    load_session: Callable[[str | None, str | None], Awaitable[dict | None]]
    list_sessions: Callable[[str | None], Awaitable[list[dict]]]
    auto_annotate_edition: Callable[[str, str | None], Awaitable[dict]]
    save_overlay: Callable[[str, str, str, list[dict]], Awaitable[dict]]
    manage_overlay: Callable[[str, str], Awaitable[dict]] | None = None
    create_edition: Callable[[str, str, str, str, bytes], Awaitable[dict]] | None = None
    manage_tags: Callable[[str, list[str], list[str]], Awaitable[dict]] | None = None


@dataclass
class MusicAgentContext:
    hooks: MusicAgentHooks
    primary_edition_id: str | None = None
    attached_edition_ids: list[str] = field(default_factory=list)
    attached_session_id: str | None = None
    tool_trace: list[AgentToolLogEntry] = field(default_factory=list)
    actions: list[dict[str, Any]] = field(default_factory=list)
    mutated_edition_ids: list[str] = field(default_factory=list)


MUSIC_AGENT_TOOL_SCHEMAS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "list_library_works",
            "description": (
                "List all works and sheet editions currently in the user's Musix library, "
                "including IDs, titles, composers, existing tags, key/time signatures, BPM, "
                "measure counts, static QA scores, and overlay counts."
            ),
            "parameters": {"type": "object", "properties": {}, "required": []},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "inspect_score_measures",
            "description": (
                "Inspect exact bar-by-bar music notation for any measure range of a sheet edition: "
                "RH/LH note pitches with beats and articulations, harmony chords, written dynamics, "
                "pedal markings, active overlay items, hand spans, and leaps. Up to 16 bars per call."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "editionId": {
                        "type": "string",
                        "description": "Edition ID to inspect (defaults to active edition if omitted).",
                    },
                    "measureStart": {
                        "type": "integer",
                        "description": "First measure number to inspect (inclusive).",
                    },
                    "measureEnd": {
                        "type": "integer",
                        "description": "Last measure number to inspect (inclusive, max 16 bars span).",
                    },
                },
                "required": ["measureStart"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "analyze_harmony_and_structure",
            "description": (
                "Analyze the full-piece harmonic progression, chord palette, harmonic changes, "
                "mid-bar chord shifts, phrase cadences, melodic apex, and Baroque/contrapuntal "
                "texture classification for an edition."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "editionId": {
                        "type": "string",
                        "description": "Edition ID (defaults to active edition if omitted).",
                    },
                },
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "find_technical_hotspots",
            "description": (
                "Scan a score (or measure range) to pinpoint piano technique challenges: "
                "wide simultaneous stretches (>=10 semitones), large RH/LH leaps (>=7 semitones), "
                "high note-density bars, and voicing/articulation hurdles, with suggested drill tempos."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "editionId": {"type": "string"},
                    "measureStart": {"type": "integer"},
                    "measureEnd": {"type": "integer"},
                },
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "inspect_practice_take",
            "description": (
                "Inspect a recorded practice session's verified 6-axis MIR report: overall & axis "
                "scores, tempo stability, hand asynchrony, relative dynamic contrast, pedal blur/"
                "syncopated stats, weakest section, per-measure breakdown, and pinpointed note issues."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "sessionId": {
                        "type": "string",
                        "description": "Specific practice session ID (optional; falls back to latest take).",
                    },
                    "editionId": {
                        "type": "string",
                        "description": "Edition ID to fetch the latest take for if sessionId is omitted.",
                    },
                },
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_practice_progress",
            "description": (
                "Query historical practice sessions and trend deltas (overall, pitch, rhythm, "
                "dynamics, pedal) for an edition or the entire library."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "editionId": {
                        "type": "string",
                        "description": "Optional edition ID to filter progress history.",
                    },
                },
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "judge_sheet_edition",
            "description": (
                "Run Musix's 4-Axis Sheet Quality Judge on an edition to audit Engraving Cleanliness, "
                "Expressive Detail, Playability, static QA issues, strengths, and concrete fix recommendations."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "editionId": {"type": "string"},
                },
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "compare_editions",
            "description": (
                "Compare two sheet editions side-by-side: metadata, static QA, expressive coverage, "
                "and exact measure-by-measure pitch & harmony divergences."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "editionIdA": {"type": "string"},
                    "editionIdB": {"type": "string"},
                },
                "required": ["editionIdA", "editionIdB"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "auto_annotate_edition",
            "description": (
                "Run Musix's Music-Theory Auto-Annotator on an edition to generate and persist "
                "style-appropriate sustain pedal (ai_pedal), phrasing dynamics (reference_dynamics), "
                "cadence rubato (reference_tempo), and leap fingering overlays onto the score."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "editionId": {"type": "string"},
                    "genreProfile": {
                        "type": "string",
                        "enum": ["classical", "pop_acg", "jazz", "contemporary"],
                    },
                },
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "propose_sheet_overlay",
            "description": (
                "Create and persist a targeted non-destructive overlay layer on a sheet edition "
                "(e.g. custom piano fingerings, specific pedal changes, phrasing dynamics, or rubato cues). "
                "Users can immediately review, audition in Expressive Preview, and accept/reject items."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "editionId": {"type": "string"},
                    "layerType": {
                        "type": "string",
                        "enum": [
                            "fingering",
                            "ai_pedal",
                            "reference_dynamics",
                            "reference_tempo",
                            "score_diff",
                        ],
                    },
                    "name": {
                        "type": "string",
                        "description": "Short descriptive overlay name, e.g. 'AI Fingering Plan (m.1-8)'.",
                    },
                    "items": {
                        "type": "array",
                        "description": "Up to 40 overlay items anchored to exact measures and beats.",
                        "items": {
                            "type": "object",
                            "properties": {
                                "measure": {"type": "integer"},
                                "beat": {"type": "number"},
                                "label": {"type": "string"},
                                "detail": {"type": "string"},
                                "value": {"type": "number"},
                                "confidence": {"type": "number"},
                            },
                            "required": ["measure", "label"],
                        },
                    },
                },
                "required": ["layerType", "name", "items"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "manage_sheet_overlay",
            "description": (
                "Accept all proposed items, reject all proposed items, toggle visibility, or delete "
                "an existing overlay layer on a sheet edition."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "editionId": {"type": "string"},
                    "overlayId": {"type": "string", "description": "Overlay ID to manage (from inspect/list)."},
                    "action": {
                        "type": "string",
                        "enum": ["accept_all", "reject_all", "toggle_visibility", "delete"],
                    },
                },
                "required": ["overlayId", "action"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_repertoire_catalog",
            "description": (
                "Search Musix's built-in Open Repertoire Catalog by keyword or genre to recommend "
                "piano pieces or studies the user can import in one click."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string"},
                    "genre": {
                        "type": "string",
                        "enum": ["", "classical", "pop_acg", "jazz", "contemporary"],
                    },
                },
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "create_sheet_edition",
            "description": (
                "Compose or engrave a complete multi-measure grand-staff piano piece into canonical "
                "MusicXML and save it directly into the user's Musix library. Supports up to 64 bars, "
                "any key signature (e.g. 'Bb minor', 'C# minor', 'Db major'), any meter ('6/4', '3/4', "
                "'4/4', '12/8'), dynamics, pedal marks, and compact note strings like 'Bb4:1.5', "
                "'Db5+F5:2', 'R:1'. Automatically validates bar lengths and runs Static QA + Quality Judge."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "title": {"type": "string"},
                    "composer": {"type": "string"},
                    "editionLabel": {"type": "string"},
                    "genreProfile": {
                        "type": "string",
                        "enum": ["classical", "pop_acg", "jazz", "contemporary"],
                    },
                    "keySignature": {"type": "string", "description": "e.g. 'Bb minor', 'D minor', 'C major'"},
                    "timeSignature": {"type": "string", "description": "e.g. '6/4', '4/4', '3/4', '12/8'"},
                    "tempoBpm": {"type": "number"},
                    "measures": {
                        "type": "array",
                        "description": "Ordered list of measures (up to 64). Each measure has rh and lh arrays of compact tokens like 'Bb4:1', 'Db5+F5:2', 'R:1'.",
                        "items": {
                            "type": "object",
                            "properties": {
                                "dynamic": {"type": "string"},
                                "expression": {"type": "string"},
                                "pedal": {"type": "boolean"},
                                "rh": {"type": "array", "items": {"type": "string"}},
                                "lh": {"type": "array", "items": {"type": "string"}},
                            },
                            "required": ["rh", "lh"],
                        },
                    },
                },
                "required": ["title", "measures"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "manage_sheet_tags",
            "description": (
                "Add or remove flat colored tags (e.g. 'Romantic', 'Nocturne', 'Impressionist', "
                "'Late Night', 'Anime & Film', 'Virtuoso') on any piano sheet in the user's vault "
                "based on what you know about the composer, era, form, and mood. Creates new tags "
                "automatically with distinct colors if they do not exist yet."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "workId": {
                        "type": "string",
                        "description": "Target workId (from list_library_works). If omitted, uses the currently open work.",
                    },
                    "add": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Tag names to add (1-2 words each, max 30 chars).",
                    },
                    "remove": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Tag names to remove from the work.",
                    },
                },
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "emit_studio_action",
            "description": (
                "Attach a clickable 1-click Studio action button to your final answer so the pianist "
                "can immediately preview a measure (Both/RH/LH), loop a drill section, jump to a bar, "
                "open Refine & Judge, or import a catalog work."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "kind": {
                        "type": "string",
                        "enum": [
                            "jump_measure",
                            "preview_measure",
                            "set_loop",
                            "auto_annotate",
                            "open_refine",
                            "import_catalog",
                        ],
                    },
                    "label": {"type": "string"},
                    "editionId": {"type": "string"},
                    "measure": {"type": "integer"},
                    "endMeasure": {"type": "integer"},
                    "hands": {"type": "string", "enum": ["both", "right", "left"]},
                    "catalogId": {"type": "string"},
                },
                "required": ["kind", "label"],
            },
        },
    },
]


def to_anthropic_tools() -> list[dict[str, Any]]:
    """Convert OpenAI-style function schemas to Anthropic Messages API tools format."""
    out: list[dict[str, Any]] = []
    for t in MUSIC_AGENT_TOOL_SCHEMAS:
        fn = t["function"]
        out.append(
            {
                "name": fn["name"],
                "description": fn["description"],
                "input_schema": fn["parameters"],
            }
        )
    return out


def _resolve_edition_id(ctx: MusicAgentContext, raw_id: object) -> str | None:
    s = str(raw_id or "").strip()
    if s:
        return s
    if ctx.primary_edition_id:
        return ctx.primary_edition_id
    if ctx.attached_edition_ids:
        return ctx.attached_edition_ids[0]
    return None


def _extract_measure_citations(text: str) -> list[int]:
    found: set[int] = set()
    # Match ranges like [m.1–4] or [m.5-8]
    for m in re.finditer(
        r"\[m\.?\s*(\d{1,3})\s*[-–—~]\s*(?:m\.?\s*)?(\d{1,3})\]",
        text,
        flags=re.IGNORECASE,
    ):
        a, b = int(m.group(1)), int(m.group(2))
        if 0 <= a <= 999:
            found.add(a)
        if 0 <= b <= 999:
            found.add(b)
    # Match single tags like [m.3] or m.3
    for m in re.finditer(r"(?:\[m\.?\s*(\d{1,3})\]|\bm\.\s*(\d{1,3})\b)", text, flags=re.IGNORECASE):
        raw = m.group(1) or m.group(2)
        if raw is not None:
            val = int(raw)
            if 0 <= val <= 999:
                found.add(val)
    return sorted(found)


def _format_compact_note(n: ScoreNote, key_sig: str) -> str:
    """Compact token like 'G4@1(0.5q,mel,stacc)' — keeps 16-bar dumps well under token/char budgets."""
    p = _midi_to_pitch_name(n.midi, key_sig)
    b = f"{n.beat:.2g}"
    q = f"{n.duration_quarters:.2g}q"
    flags: list[str] = []
    if n.is_melody:
        flags.append("mel")
    for art in n.articulations[:2]:
        flags.append(art[:5])
    suffix = f",{','.join(flags)}" if flags else ""
    return f"{p}@{b}({q}{suffix})"


def _serialize_tool_result(res: dict[str, Any], max_chars: int = 12000) -> str:
    """Serialize tool output to valid JSON within max_chars without slicing raw JSON mid-object."""
    raw = json.dumps(res, ensure_ascii=False, separators=(",", ":"))
    if len(raw) <= max_chars:
        return raw
    # Gracefully trim largest list fields while preserving valid JSON
    trimmed = dict(res)
    for key in ("measures", "roadmap", "issues", "measureBreakdown", "hotspots", "works", "sessions"):
        val = trimmed.get(key)
        if isinstance(val, list) and len(val) > 4:
            trimmed[key] = val[: max(4, len(val) // 2)]
            trimmed["truncated"] = True
            candidate = json.dumps(trimmed, ensure_ascii=False, separators=(",", ":"))
            if len(candidate) <= max_chars:
                return candidate
    return json.dumps(
        {"ok": bool(res.get("ok")), "truncated": True, "summary": str(res)[: max_chars - 80]},
        ensure_ascii=False,
    )


async def execute_music_agent_tool(
    ctx: MusicAgentContext,
    tool_name: str,
    raw_args: dict[str, Any],
) -> dict[str, Any]:
    """Execute one Music Agent tool safely, log telemetry to ctx.tool_trace, and return JSON dict."""
    t0 = time.perf_counter()

    def _finish(ok: bool, label: str, summary: str, data: dict[str, Any]) -> dict[str, Any]:
        dur_ms = max(1, int(round((time.perf_counter() - t0) * 1000)))
        ctx.tool_trace.append(
            AgentToolLogEntry(
                name=tool_name,
                label=label,
                ok=ok,
                summary=summary,
                duration_ms=dur_ms,
            )
        )
        return {"ok": ok, **data}

    args = raw_args if isinstance(raw_args, dict) else {}

    try:
        if tool_name == "list_library_works":
            works = await ctx.hooks.list_works()
            compact = []
            for w in works[:30]:
                compact.append(
                    {
                        "workId": w.get("id"),
                        "title": w.get("title"),
                        "composer": w.get("composer"),
                        "tags": [t.get("name") for t in (w.get("tags") or []) if t.get("name")],
                        "editions": [
                            {
                                "editionId": ed.get("id"),
                                "label": ed.get("label"),
                                "measureCount": ed.get("measureCount"),
                                "keySignature": ed.get("keySignature"),
                                "timeSignature": ed.get("timeSignature"),
                                "tempoBpm": round(_safe_float(ed.get("tempoBpm"), 96.0)),
                                "hasDynamics": bool(ed.get("hasDynamics")),
                                "hasPedalMarkings": bool(ed.get("hasPedalMarkings")),
                                "qaScore": round(_safe_float(ed.get("qaScore"), 100.0)),
                                "overlayCount": len(ed.get("overlays") or []),
                            }
                            for ed in (w.get("editions") or [])
                        ],
                    }
                )
            total_eds = sum(len(w["editions"]) for w in compact)
            return _finish(
                True,
                "Listed library repertoire",
                f"{len(compact)} work(s) · {total_eds} edition(s)",
                {"works": compact},
            )

        if tool_name == "inspect_score_measures":
            ed_id = _resolve_edition_id(ctx, args.get("editionId"))
            if not ed_id:
                return _finish(
                    False,
                    "Inspect measures failed",
                    "No edition specified or active",
                    {"error": "No editionId provided and no active edition attached."},
                )
            loaded = await ctx.hooks.load_edition(ed_id)
            if not loaded:
                return _finish(
                    False,
                    "Edition not found",
                    f"Unknown edition {ed_id}",
                    {"error": f"Edition '{ed_id}' not found."},
                )
            score = loaded.score
            if not score.measures:
                return _finish(
                    True,
                    f"Inspected {loaded.work_title}",
                    "0 measures in score",
                    {"editionId": ed_id, "measures": [], "note": "Score has 0 measures."},
                )
            measure_nums = [m.measure for m in score.measures]
            min_m, max_m = min(measure_nums), max(measure_nums)
            raw_start = _safe_int(args.get("measureStart"), min_m)
            raw_end = _safe_int(args.get("measureEnd"), raw_start)
            lo = max(min_m, min(min(raw_start, raw_end), max_m))
            hi = max(lo, min(max(raw_start, raw_end), max_m))
            if hi - lo + 1 > 16:
                hi = lo + 15

            notes_by_m: dict[int, list[ScoreNote]] = defaultdict(list)
            for n in score.notes:
                notes_by_m[n.measure].append(n)
            ov_summary = _collect_active_overlay_summary(loaded.overlays)

            bars_out = []
            total_notes_shown = 0
            for m in score.measures:
                if not (lo <= m.measure <= hi):
                    continue
                m_notes = notes_by_m.get(m.measure, [])
                total_notes_shown += len(m_notes)
                ns = _summarize_measure_notes(m_notes, score.key_signature)
                rh_detail = [
                    _format_compact_note(n, score.key_signature)
                    for n in sorted(
                        [x for x in m_notes if x.hand == "right"],
                        key=lambda x: (x.offset_quarters, -x.midi),
                    )[:16]
                ]
                lh_detail = [
                    _format_compact_note(n, score.key_signature)
                    for n in sorted(
                        [x for x in m_notes if x.hand == "left"],
                        key=lambda x: (x.offset_quarters, x.midi),
                    )[:16]
                ]
                bar_overlays = [
                    f"{k}:{it.get('label', '')}@b{it.get('beat', 1)}({it.get('status', 'proposed')})"
                    for k, items in ov_summary.items()
                    for it in items
                    if _safe_int(it.get("measure"), -999) == m.measure
                ][:8]
                bars_out.append(
                    {
                        "m": m.measure,
                        "chord": m.harmony_label or "—",
                        "chg": m.is_harmony_change,
                        "midShift": _has_genuine_midbar_harmony_shift(
                            m_notes, m.expected_quarters
                        ),
                        "dyn": m.expected_dynamic,
                        "ped": m.pedal_expected,
                        "rh": rh_detail,
                        "lh": lh_detail,
                        "rhSpan": ns["rhSpanSemitones"],
                        "lhSpan": ns["lhSpanSemitones"],
                        "rhLeap": ns["rhMaxLeap"],
                        "lhLeap": ns["lhMaxLeap"],
                        "ov": bar_overlays,
                    }
                )
            span_txt = f"m.{lo}" if lo == hi else f"m.{lo}–{hi}"
            return _finish(
                True,
                f"Inspected {span_txt}",
                f"{len(bars_out)} bar(s) · {total_notes_shown} notes · {score.key_signature}",
                {
                    "editionId": ed_id,
                    "workTitle": loaded.work_title,
                    "keySignature": score.key_signature,
                    "timeSignature": score.time_signature,
                    "tempoBpm": round(score.tempo_bpm, 1),
                    "totalMeasures": len(score.measures),
                    "activeOverlays": [
                        {"id": ov.get("id"), "type": ov.get("layerType"), "name": ov.get("name"), "items": len(ov.get("items") or [])}
                        for ov in loaded.overlays
                    ],
                    "measures": bars_out,
                },
            )

        if tool_name == "analyze_harmony_and_structure":
            ed_id = _resolve_edition_id(ctx, args.get("editionId"))
            if not ed_id:
                return _finish(
                    False, "Harmony analysis failed", "No edition specified", {"error": "No editionId."}
                )
            loaded = await ctx.hooks.load_edition(ed_id)
            if not loaded:
                return _finish(
                    False, "Edition not found", f"Unknown edition {ed_id}", {"error": "Edition not found."}
                )
            score = loaded.score
            notes_by_m: dict[int, list[ScoreNote]] = defaultdict(list)
            for n in score.notes:
                notes_by_m[n.measure].append(n)
            is_baroque = _is_baroque_or_dry_texture(score, loaded.genre_profile)  # type: ignore[arg-type]
            roadmap = []
            midbar_shifts = []
            for m in score.measures:
                m_notes = notes_by_m.get(m.measure, [])
                shift = _has_genuine_midbar_harmony_shift(m_notes, m.expected_quarters)
                if shift:
                    midbar_shifts.append(m.measure)
                roadmap.append(
                    {
                        "measure": m.measure,
                        "chord": m.harmony_label or "—",
                        "change": m.is_harmony_change,
                        "dynamic": m.expected_dynamic,
                        "pedalWritten": m.pedal_expected,
                    }
                )
            unique_chords = list(dict.fromkeys(m.harmony_label for m in score.measures if m.harmony_label))
            rh_notes = [n for n in score.notes if n.hand == "right"]
            apex = max(rh_notes, key=lambda n: n.midi) if rh_notes else None
            return _finish(
                True,
                "Analyzed harmony & structure",
                f"{score.key_signature} · {len(unique_chords)} chord(s) · {len(score.measures)} bars",
                {
                    "editionId": ed_id,
                    "workTitle": loaded.work_title,
                    "composer": loaded.composer,
                    "genreProfile": loaded.genre_profile,
                    "keySignature": score.key_signature,
                    "timeSignature": score.time_signature,
                    "tempoBpm": round(score.tempo_bpm, 1),
                    "baroqueOrDryTexture": is_baroque,
                    "chordPalette": unique_chords,
                    "midBarHarmonyShiftMeasures": midbar_shifts,
                    "melodicApex": (
                        {
                            "measure": apex.measure,
                            "beat": round(apex.beat, 2),
                            "pitch": _midi_to_pitch_name(apex.midi, score.key_signature),
                            "midi": apex.midi,
                        }
                        if apex
                        else None
                    ),
                    "roadmap": roadmap[:64],
                },
            )

        if tool_name == "find_technical_hotspots":
            ed_id = _resolve_edition_id(ctx, args.get("editionId"))
            if not ed_id:
                return _finish(
                    False, "Hotspot scan failed", "No edition specified", {"error": "No editionId."}
                )
            loaded = await ctx.hooks.load_edition(ed_id)
            if not loaded:
                return _finish(
                    False, "Edition not found", f"Unknown edition {ed_id}", {"error": "Edition not found."}
                )
            score = loaded.score
            notes_by_m: dict[int, list[ScoreNote]] = defaultdict(list)
            for n in score.notes:
                notes_by_m[n.measure].append(n)
            m_start_f = args.get("measureStart")
            m_end_f = args.get("measureEnd")
            hotspots: list[dict[str, Any]] = []
            for m in score.measures:
                if m_start_f is not None and m.measure < _safe_int(m_start_f, 0):
                    continue
                if m_end_f is not None and m.measure > _safe_int(m_end_f, 999):
                    continue
                m_notes = notes_by_m.get(m.measure, [])
                if not m_notes:
                    continue
                ns = _summarize_measure_notes(m_notes, score.key_signature)
                # Simultaneous chord stretch check per hand
                by_ho: dict[tuple[str, int], list[int]] = defaultdict(list)
                for n in m_notes:
                    by_ho[(n.hand, round(n.offset_quarters * 16))].append(n.midi)
                max_simul_rh = max(
                    (max(v) - min(v) for (h, _), v in by_ho.items() if h == "right" and len(v) >= 2),
                    default=0,
                )
                max_simul_lh = max(
                    (max(v) - min(v) for (h, _), v in by_ho.items() if h == "left" and len(v) >= 2),
                    default=0,
                )
                reasons: list[str] = []
                severity_score = 0
                if max_simul_rh >= 10:
                    reasons.append(f"RH simultaneous stretch {max_simul_rh}st")
                    severity_score += max_simul_rh * 2
                if max_simul_lh >= 10:
                    reasons.append(f"LH simultaneous stretch {max_simul_lh}st")
                    severity_score += max_simul_lh * 2
                if ns["rhMaxLeap"] >= 7:
                    reasons.append(f"RH melodic leap {ns['rhMaxLeap']}st")
                    severity_score += ns["rhMaxLeap"]
                if ns["lhMaxLeap"] >= 9:
                    reasons.append(f"LH bass leap {ns['lhMaxLeap']}st")
                    severity_score += ns["lhMaxLeap"]
                if ns["rhSpanSemitones"] >= 9 and len(ns["rhNotes"]) >= 3:
                    reasons.append(f"RH arpeggio/phrase span {ns['rhSpanSemitones']}st")
                    severity_score += ns["rhSpanSemitones"]
                if ns["lhSpanSemitones"] >= 11 and len(ns["lhNotes"]) >= 3:
                    reasons.append(f"LH broken-chord/arpeggio span {ns['lhSpanSemitones']}st")
                    severity_score += ns["lhSpanSemitones"] - 2
                if len(m_notes) >= 12:
                    reasons.append(f"dense texture ({len(m_notes)} notes)")
                    severity_score += len(m_notes)
                if reasons:
                    hotspots.append(
                        {
                            "measure": m.measure,
                            "harmony": m.harmony_label or "—",
                            "difficultyRank": severity_score,
                            "challenges": reasons,
                            "suggestedDrillBpm": max(48, int(round(score.tempo_bpm * 0.7))),
                            "rhNotes": ns["rhNotes"],
                            "lhNotes": ns["lhNotes"],
                        }
                    )
            hotspots.sort(key=lambda x: -x["difficultyRank"])
            return _finish(
                True,
                "Scanned technical hotspots",
                f"Found {len(hotspots)} hotspot bar(s)",
                {
                    "editionId": ed_id,
                    "workTitle": loaded.work_title,
                    "tempoBpm": round(score.tempo_bpm, 1),
                    "hotspots": hotspots[:12],
                },
            )

        if tool_name == "inspect_practice_take":
            sess_id = str(args.get("sessionId") or ctx.attached_session_id or "").strip() or None
            ed_id = _resolve_edition_id(ctx, args.get("editionId"))
            report = await ctx.hooks.load_session(sess_id, ed_id)
            if not report:
                return _finish(
                    True,
                    "Checked practice take",
                    "No recorded take found",
                    {
                        "hasSession": False,
                        "message": "No practice session exists yet for this piece. Suggest recording a take or running a Demo Take.",
                    },
                )
            scores = report.get("scores") or {}
            compact_bars = [
                {
                    "measure": mb.get("measure"),
                    "overall": mb.get("overallScore"),
                    "pitch": mb.get("pitchAccuracy"),
                    "rhythm": mb.get("rhythmAccuracy"),
                    "dynamics": mb.get("dynamicsScore"),
                    "pedal": mb.get("pedalScore"),
                    "pedalBlur": mb.get("pedalBlurDetected"),
                    "issueCount": mb.get("issueCount"),
                }
                for mb in (report.get("measureBreakdown") or [])[:32]
            ]
            return _finish(
                True,
                "Inspected practice take",
                f"Overall {round(_safe_float(scores.get('overall'), 0))}/100 · {len(report.get('issues') or [])} issue(s)",
                {
                    "hasSession": True,
                    "sessionId": report.get("sessionId"),
                    "workTitle": report.get("workTitle"),
                    "genreProfile": report.get("genreProfile"),
                    "inputSource": report.get("inputSource"),
                    "alignedMeasures": [
                        report.get("alignedMeasureStart"),
                        report.get("alignedMeasureEnd"),
                    ],
                    "scores": scores,
                    "tempoStats": report.get("tempoStats"),
                    "dynamicsStats": report.get("dynamicsStats"),
                    "pedalStats": {
                        k: v
                        for k, v in (report.get("pedalStats") or {}).items()
                        if k != "pedalIntervals"
                    },
                    "weakestSection": report.get("weakestSection"),
                    "measureBreakdown": compact_bars,
                    "issues": (report.get("issues") or [])[:20],
                },
            )

        if tool_name == "get_practice_progress":
            ed_id = str(args.get("editionId") or "").strip() or None
            sessions = await ctx.hooks.list_sessions(ed_id)
            points = [
                {
                    "sessionId": s.get("id"),
                    "editionId": s.get("editionId"),
                    "workTitle": s.get("workTitle"),
                    "createdAt": s.get("createdAt"),
                    "overall": round(_safe_float((s.get("scores") or {}).get("overall", s.get("overallScore")), 0), 1),
                    "pitch": round(_safe_float((s.get("scores") or {}).get("pitch"), 0), 1),
                    "rhythm": round(_safe_float((s.get("scores") or {}).get("rhythm"), 0), 1),
                    "dynamics": round(_safe_float((s.get("scores") or {}).get("dynamics"), 0), 1),
                    "pedal": round(_safe_float((s.get("scores") or {}).get("pedal"), 0), 1),
                }
                for s in sessions[:25]
            ]
            # points returned newest-first by list_sessions; reverse for delta
            chrono = list(reversed(points))
            delta = round(chrono[-1]["overall"] - chrono[0]["overall"], 1) if len(chrono) >= 2 else 0.0
            avg = round(sum(p["overall"] for p in chrono) / len(chrono), 1) if chrono else 0.0
            return _finish(
                True,
                "Loaded practice progress",
                f"{len(chrono)} take(s) · avg {avg}/100 · delta {delta:+.1f}",
                {
                    "totalSessions": len(chrono),
                    "averageOverall": avg,
                    "latestOverall": chrono[-1]["overall"] if chrono else 0.0,
                    "deltaOverall": delta,
                    "sessions": chrono[-12:],
                },
            )

        if tool_name == "judge_sheet_edition":
            ed_id = _resolve_edition_id(ctx, args.get("editionId"))
            if not ed_id:
                return _finish(
                    False, "Sheet judge failed", "No edition specified", {"error": "No editionId."}
                )
            loaded = await ctx.hooks.load_edition(ed_id)
            if not loaded:
                return _finish(
                    False, "Edition not found", f"Unknown edition {ed_id}", {"error": "Edition not found."}
                )
            quality = await asyncio.to_thread(judge_sheet_quality, loaded.score)
            return _finish(
                True,
                "Judged sheet quality",
                f"{quality['overallScore']}/100 · {quality['tier']}",
                {
                    "editionId": ed_id,
                    "workTitle": loaded.work_title,
                    "editionLabel": loaded.edition_label,
                    "quality": quality,
                    "staticQaIssues": [i.to_dict() for i in loaded.score.qa_issues[:12]],
                },
            )

        if tool_name == "compare_editions":
            ed_a_id = str(args.get("editionIdA") or "").strip()
            ed_b_id = str(args.get("editionIdB") or "").strip()
            if not ed_a_id or not ed_b_id:
                return _finish(
                    False,
                    "Compare editions failed",
                    "Missing editionIdA or editionIdB",
                    {"error": "Both editionIdA and editionIdB are required."},
                )
            la = await ctx.hooks.load_edition(ed_a_id)
            lb = await ctx.hooks.load_edition(ed_b_id)
            if not la or not lb:
                return _finish(
                    False,
                    "Compare editions failed",
                    "One or both editions not found",
                    {"error": "Could not load both editions."},
                )
            notes_a: dict[int, set[int]] = defaultdict(set)
            notes_b: dict[int, set[int]] = defaultdict(set)
            for n in la.score.notes:
                notes_a[n.measure].add(n.midi)
            for n in lb.score.notes:
                notes_b[n.measure].add(n.midi)
            harm_a = {m.measure: m.harmony_label for m in la.score.measures}
            harm_b = {m.measure: m.harmony_label for m in lb.score.measures}
            all_ms = sorted(set(harm_a.keys()) | set(harm_b.keys()))
            diffs = []
            for m_num in all_ms:
                pa, pb = notes_a.get(m_num, set()), notes_b.get(m_num, set())
                ha, hb = harm_a.get(m_num, ""), harm_b.get(m_num, "")
                if pa != pb or ha != hb:
                    diffs.append(
                        {
                            "measure": m_num,
                            "harmonyA": ha or "—",
                            "harmonyB": hb or "—",
                            "onlyInA": [
                                _midi_to_pitch_name(p, la.score.key_signature) for p in sorted(pa - pb)
                            ][:6],
                            "onlyInB": [
                                _midi_to_pitch_name(p, lb.score.key_signature) for p in sorted(pb - pa)
                            ][:6],
                        }
                    )
            return _finish(
                True,
                "Compared two editions",
                f"{len(diffs)} differing bar(s) across {len(all_ms)} bars",
                {
                    "editionA": {
                        "editionId": la.edition_id,
                        "title": f"{la.work_title} — {la.edition_label}",
                        "measures": la.score.measure_count,
                        "key": la.score.key_signature,
                        "time": la.score.time_signature,
                        "bpm": round(la.score.tempo_bpm, 1),
                        "qaScore": la.score.qa_score,
                        "dynamicsCount": len(la.score.dynamics),
                        "pedalCount": len(la.score.pedal_marks),
                    },
                    "editionB": {
                        "editionId": lb.edition_id,
                        "title": f"{lb.work_title} — {lb.edition_label}",
                        "measures": lb.score.measure_count,
                        "key": lb.score.key_signature,
                        "time": lb.score.time_signature,
                        "bpm": round(lb.score.tempo_bpm, 1),
                        "qaScore": lb.score.qa_score,
                        "dynamicsCount": len(lb.score.dynamics),
                        "pedalCount": len(lb.score.pedal_marks),
                    },
                    "differingMeasuresCount": len(diffs),
                    "differingMeasures": diffs[:16],
                },
            )

        if tool_name == "auto_annotate_edition":
            ed_id = _resolve_edition_id(ctx, args.get("editionId"))
            if not ed_id:
                return _finish(
                    False, "Auto-annotate failed", "No edition specified", {"error": "No editionId."}
                )
            genre = args.get("genreProfile")
            clean_genre = (
                str(genre)
                if genre in ("classical", "pop_acg", "jazz", "contemporary")
                else None
            )
            res = await ctx.hooks.auto_annotate_edition(ed_id, clean_genre)
            if ed_id not in ctx.mutated_edition_ids:
                ctx.mutated_edition_ids.append(ed_id)
            s = res.get("summary") or {}
            before_q = round(_safe_float((res.get("beforeQuality") or {}).get("overallScore"), 0))
            after_q = round(_safe_float((res.get("projectedAfterQuality") or {}).get("overallScore"), 0))
            return _finish(
                True,
                "Auto-annotated sheet overlays",
                f"+{s.get('aiPedals', 0)} pedal, +{s.get('referenceDynamics', 0)} dyn · QA {before_q}->{after_q}",
                {
                    "editionId": ed_id,
                    "pedalingStyle": res.get("pedalingStyle"),
                    "rationale": res.get("rationale"),
                    "summary": s,
                    "beforeQualityScore": before_q,
                    "projectedAfterQualityScore": after_q,
                },
            )

        if tool_name == "propose_sheet_overlay":
            ed_id = _resolve_edition_id(ctx, args.get("editionId"))
            if not ed_id:
                return _finish(
                    False, "Propose overlay failed", "No edition specified", {"error": "No editionId."}
                )
            layer_type = str(args.get("layerType") or "").strip()
            if layer_type not in VALID_AGENT_OVERLAY_TYPES:
                return _finish(
                    False,
                    "Invalid overlay type",
                    f"Unsupported layerType '{layer_type}'",
                    {"error": f"layerType must be one of {sorted(VALID_AGENT_OVERLAY_TYPES)}."},
                )
            name = str(args.get("name") or f"AI {layer_type}").strip()[:120]
            raw_items = args.get("items")
            if not isinstance(raw_items, list) or not raw_items:
                return _finish(
                    False,
                    "Empty overlay items",
                    "No items supplied",
                    {"error": "Provide at least 1 item in 'items'."},
                )
            normalized: list[dict[str, Any]] = []
            for idx, item in enumerate(raw_items[:40]):
                if not isinstance(item, dict):
                    continue
                lbl = str(item.get("label") or "").strip()[:120]
                if not lbl:
                    continue
                entry: dict[str, Any] = {
                    "id": f"agent-{layer_type}-{idx + 1}",
                    "measure": max(1, _safe_int(item.get("measure"), 1)),
                    "beat": max(1.0, round(_safe_float(item.get("beat"), 1.0), 2)),
                    "label": lbl,
                    "detail": str(item.get("detail") or "Proposed by Musix AI Agent").strip()[:300],
                    "confidence": max(0.1, min(1.0, round(_safe_float(item.get("confidence"), 0.88), 2))),
                    "status": "proposed",
                }
                if item.get("value") is not None:
                    entry["value"] = _safe_float(item.get("value"), 0.0)
                normalized.append(entry)
            if not normalized:
                return _finish(
                    False,
                    "Invalid overlay items",
                    "No valid items after normalization",
                    {"error": "All supplied items were empty or invalid."},
                )
            saved = await ctx.hooks.save_overlay(ed_id, layer_type, name, normalized)
            if ed_id not in ctx.mutated_edition_ids:
                ctx.mutated_edition_ids.append(ed_id)
            return _finish(
                True,
                f"Saved overlay '{name}'",
                f"{len(normalized)} {layer_type} item(s) added to score",
                {
                    "overlayId": saved.get("id"),
                    "editionId": ed_id,
                    "layerType": layer_type,
                    "name": name,
                    "itemCount": len(normalized),
                },
            )

        if tool_name == "manage_sheet_tags":
            if ctx.hooks.manage_tags is None:
                return _finish(
                    False,
                    "Tagging unavailable",
                    "Tag management hook not configured",
                    {"error": "Tag management is not enabled in this runtime."},
                )
            work_id = str(args.get("workId") or "").strip()
            if not work_id:
                ed_id = _resolve_edition_id(ctx, args.get("editionId"))
                if ed_id:
                    loaded = await ctx.hooks.load_edition(ed_id)
                    if loaded:
                        work_id = loaded.work_id
            if not work_id:
                return _finish(
                    False,
                    "Tagging failed",
                    "No workId specified",
                    {"error": "Provide workId (from list_library_works)."},
                )
            add_list = [str(x).strip() for x in (args.get("add") or []) if str(x).strip()]
            rem_list = [str(x).strip() for x in (args.get("remove") or []) if str(x).strip()]
            res = await ctx.hooks.manage_tags(work_id, add_list, rem_list)
            for ed in res.get("work", {}).get("editions", []):
                if ed.get("id") and ed["id"] not in ctx.mutated_edition_ids:
                    ctx.mutated_edition_ids.append(ed["id"])
            tag_names = [t["name"] for t in res.get("work", {}).get("tags", [])]
            return _finish(
                True,
                f"Updated tags on '{res.get('work', {}).get('title', work_id)}'",
                f"Tags: {', '.join(tag_names) or '(none)'}",
                {"workId": work_id, "tags": tag_names, "added": add_list, "removed": rem_list},
            )

        if tool_name == "manage_sheet_overlay":
            ov_id = str(args.get("overlayId") or "").strip()
            action = str(args.get("action") or "").strip()
            if not ov_id or action not in ("accept_all", "reject_all", "toggle_visibility", "delete"):
                return _finish(
                    False,
                    "Manage overlay failed",
                    "Invalid overlayId or action",
                    {"error": "Provide overlayId and action in (accept_all, reject_all, toggle_visibility, delete)."},
                )
            if ctx.hooks.manage_overlay is None:
                return _finish(
                    False,
                    "Manage overlay unavailable",
                    "Overlay management hook not configured",
                    {"error": "Overlay management is not enabled in this runtime."},
                )
            res_ov = await ctx.hooks.manage_overlay(ov_id, action)
            ed_id = str(res_ov.get("editionId") or _resolve_edition_id(ctx, args.get("editionId")) or "")
            if ed_id and ed_id not in ctx.mutated_edition_ids:
                ctx.mutated_edition_ids.append(ed_id)
            return _finish(
                True,
                f"Updated overlay ({action})",
                f"Overlay {ov_id} -> {action}",
                {"overlayId": ov_id, "action": action, "result": res_ov},
            )

        if tool_name == "search_repertoire_catalog":
            query = str(args.get("query") or "").strip()
            genre = str(args.get("genre") or "").strip()
            items = search_open_catalog(query=query, genre=genre)
            return _finish(
                True,
                "Searched repertoire catalog",
                f"{len(items)} matching piece(s)",
                {"items": items[:10]},
            )

        if tool_name == "create_sheet_edition":
            if ctx.hooks.create_edition is None:
                return _finish(
                    False,
                    "Create sheet unavailable",
                    "Score creation hook not configured",
                    {"error": "Sheet creation is not enabled in this runtime."},
                )
            title = str(args.get("title") or "Untitled Piano Study").strip()[:160]
            composer = str(args.get("composer") or "Musix AI Studio").strip()[:160]
            ed_label = str(args.get("editionLabel") or "AI Engraved Edition").strip()[:120]
            genre = str(args.get("genreProfile") or "classical").strip()
            if genre not in ("classical", "pop_acg", "jazz", "contemporary"):
                genre = "classical"
            key_sig = str(args.get("keySignature") or "C major").strip()
            time_sig = str(args.get("timeSignature") or "4/4").strip()
            bpm = _safe_float(args.get("tempoBpm"), 88.0)
            measures_raw = args.get("measures")
            if not isinstance(measures_raw, list) or not measures_raw:
                return _finish(
                    False,
                    "Empty score measures",
                    "Provide at least 1 measure",
                    {"error": "Provide a non-empty 'measures' array with 'rh' and 'lh' note lists."},
                )
            xml_bytes, summary, quality = await asyncio.to_thread(
                compose_musicxml_from_spec,
                title=title,
                composer=composer,
                key_signature=key_sig,
                time_signature=time_sig,
                tempo_bpm=bpm,
                measures=measures_raw,
            )
            persisted = await ctx.hooks.create_edition(title, composer, ed_label, genre, xml_bytes)
            new_ed_id = str((persisted.get("edition") or {}).get("id") or "")
            if new_ed_id and new_ed_id not in ctx.mutated_edition_ids:
                ctx.mutated_edition_ids.append(new_ed_id)
            if new_ed_id:
                ctx.actions.append(
                    {
                        "kind": "preview_measure",
                        "label": f"Open & Preview {title[:26]}",
                        "editionId": new_ed_id,
                        "measure": 1,
                    }
                )
            return _finish(
                True,
                f"Engraved '{title}' ({summary['measureCount']}m)",
                f"{summary['keySignature']} · {summary['timeSignature']} · {summary['noteCount']} notes · QA {round(summary['qaScore'])}/100",
                {
                    "workId": (persisted.get("work") or {}).get("id"),
                    "editionId": new_ed_id,
                    "summary": summary,
                    "quality": quality,
                },
            )

        if tool_name == "emit_studio_action":
            kind = str(args.get("kind") or "").strip()
            label = str(args.get("label") or "").strip()[:64]
            if kind not in VALID_STUDIO_ACTION_KINDS or not label:
                return _finish(
                    False,
                    "Invalid studio action",
                    f"Unsupported kind '{kind}'",
                    {"error": f"kind must be one of {sorted(VALID_STUDIO_ACTION_KINDS)} with a non-empty label."},
                )
            action: dict[str, Any] = {"kind": kind, "label": label}
            ed_id = _resolve_edition_id(ctx, args.get("editionId"))
            if ed_id and kind != "import_catalog":
                action["editionId"] = ed_id
            if args.get("measure") is not None:
                action["measure"] = max(1, _safe_int(args.get("measure"), 1))
            if args.get("endMeasure") is not None:
                action["endMeasure"] = max(
                    action.get("measure", 1), _safe_int(args.get("endMeasure"), 1)
                )
            if args.get("hands") in ("both", "right", "left"):
                action["hands"] = args["hands"]
            if kind == "import_catalog" and args.get("catalogId"):
                action["catalogId"] = str(args["catalogId"]).strip()[:64]
            ctx.actions.append(action)
            return _finish(
                True,
                "Queued studio action",
                f"{kind}: {label}",
                {"queued": action},
            )

        return _finish(
            False,
            f"Unknown tool '{tool_name}'",
            "Tool not registered",
            {"error": f"Unknown tool '{tool_name}'."},
        )
    except Exception as exc:
        return _finish(
            False,
            f"Tool error ({tool_name})",
            str(exc)[:120],
            {"error": str(exc)},
        )


def _dedupe_actions(actions: list[dict[str, Any]], max_items: int = 5) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    seen: set[tuple] = set()
    for act in actions:
        key = (
            act.get("kind"),
            act.get("editionId"),
            act.get("measure"),
            act.get("endMeasure"),
            act.get("hands"),
            act.get("catalogId"),
        )
        if key not in seen:
            seen.add(key)
            out.append(act)
        if len(out) >= max_items:
            break
    return out


def _normalize_history(history: list[dict] | None) -> list[dict[str, str]]:
    cleaned: list[dict[str, str]] = []
    for item in (history or [])[-8:]:
        if not isinstance(item, dict):
            continue
        content = str(item.get("content") or "").strip()[:1400]
        if not content:
            continue
        role = "assistant" if item.get("role") == "assistant" else "user"
        if not cleaned and role == "assistant":
            continue
        if cleaned and cleaned[-1]["role"] == role:
            cleaned[-1]["content"] = (cleaned[-1]["content"] + "\n" + content)[:1400]
        else:
            cleaned.append({"role": role, "content": content})
    while cleaned and cleaned[-1]["role"] == "user":
        cleaned.pop()
    return cleaned[-6:]


def _build_agent_system_prompt() -> str:
    return "\n".join(
        [
            "You are Musix AI Studio Agent, an expert conservatory piano teacher, music theorist, and interactive sheet-music workbench copilot.",
            "You have live tools to inspect exact MusicXML measures/notes, analyze harmony & cadences, scan technical hotspots, inspect practice takes & progress trends, judge/compare editions, run Auto-Annotate, propose non-destructive overlays (fingering, pedal, dynamics, rubato), manage sheet tags across the library, search the repertoire catalog, and emit clickable Studio Actions.",
            "",
            "STRICT OPERATING RULES:",
            "1. ALWAYS ground musical claims in real tool outputs — inspect measures or practice takes with tools before citing specific notes, chords, leaps, or issues.",
            "2. NEVER critique microphone quality, audio fidelity, room acoustics, or background noise.",
            "3. Cite measures inline using bracketed tags like [m.4] or [m.7] so the user can click to jump directly to those bars.",
            "4. When the user asks you to add fingerings, pedaling, dynamics, or rubato to the score, ACTUALLY CALL `auto_annotate_edition` or `propose_sheet_overlay` rather than only describing them in text!",
            "5. When the user asks to tag, categorize, or organize sheets (one piece or the whole library), call `list_library_works` first to inspect all works and existing tags, then call `manage_sheet_tags` for each target work using 2–4 concise reusable tags (1–2 words, Title Case: era/style, mood/character, form, or technique — e.g. 'Romantic', 'Nocturne', 'Impressionist', 'Dreamy', 'Polyphonic', 'Study'). Reuse existing library tags when appropriate.",
            "6. Attach 1–3 helpful clickable Studio Actions via `emit_studio_action` (e.g., `preview_measure`, `set_loop` for a drill range, `open_refine`, or `import_catalog`) when directly helpful.",
            "7. Reply in the same language as the user's question (English if English, Chinese if Chinese, etc.).",
            "8. Keep the final response concise, structured (bullet points), and immediately playable at the piano.",
        ]
    )


def _build_orientation_message(
    question: str,
    attached_editions: list[LoadedEditionContext],
    measure_start: int | None,
    measure_end: int | None,
    session_id: str | None,
    include_quality_judge: bool,
) -> str:
    lines = ["CURRENT STUDIO CONTEXT:"]
    if attached_editions:
        for idx, ed in enumerate(attached_editions):
            tag = "PRIMARY" if idx == 0 else f"REF #{idx + 1}"
            s = ed.score
            lines.append(
                f"- [{tag}] editionId={ed.edition_id} | {ed.work_title} ({ed.edition_label}) by {ed.composer} | "
                f"genre={ed.genre_profile} | {s.measure_count} bars | {s.key_signature} | {s.time_signature} | "
                f"{round(s.tempo_bpm)} BPM | QA {round(s.qa_score)}/100 | "
                f"{len(s.dynamics)} dyn, {len(s.pedal_marks)} ped, {len(ed.overlays)} overlay layer(s)."
            )
    else:
        lines.append("- No sheet edition currently attached (you can call list_library_works).")
    if measure_start is not None:
        span = f"m.{measure_start}" if (measure_end is None or measure_end == measure_start) else f"m.{measure_start}–{measure_end}"
        lines.append(f"- Pinned measure focus: {span}")
    if session_id:
        lines.append(f"- Attached practice take sessionId={session_id} (call inspect_practice_take to read full report).")
    if include_quality_judge:
        lines.append("- User attached @Sheet Quality Judge (call judge_sheet_edition for full 4-axis audit).")
    lines.append("")
    lines.append(f"USER REQUEST:\n{question}")
    return "\n".join(lines)


async def run_music_agent(
    *,
    question: str,
    attached_editions: list[LoadedEditionContext],
    hooks: MusicAgentHooks,
    llm_call: Callable[[str, dict[str, Any]], Awaitable[tuple[int, dict[str, Any]]]] | None,
    protocol: str = "openai_compat",
    model: str = "",
    measure_start: int | None = None,
    measure_end: int | None = None,
    session_id: str | None = None,
    session_report: dict | None = None,
    include_quality_judge: bool = False,
    history: list[dict] | None = None,
    max_tool_rounds: int = 5,
) -> dict[str, Any]:
    """Run the multi-turn tool-calling Music Studio Agent, with deterministic Music Theory Engine fallback."""
    clean_q = (question or "").strip() or "Give me a concise musical overview and practice plan for this sheet."

    def _deterministic_fallback(fallback_note: str | None = None) -> dict[str, Any]:
        ed_inputs = [
            AssistantEditionInput(
                edition_id=ed.edition_id,
                work_title=ed.work_title,
                composer=ed.composer,
                edition_label=ed.edition_label,
                genre_profile=ed.genre_profile,
                score=ed.score,
                overlays=ed.overlays,
            )
            for ed in attached_editions
        ]
        base = build_music_assistant_response(
            question=clean_q,
            editions=ed_inputs,
            measure_start=measure_start,
            measure_end=measure_end,
            session_report=session_report,
            include_quality_judge=include_quality_judge,
        )
        base["toolTrace"] = []
        base["mutatedEditionIds"] = []
        if fallback_note:
            base["fallbackNote"] = fallback_note
        return base

    if llm_call is None or not model.strip():
        return _deterministic_fallback()

    ctx = MusicAgentContext(
        hooks=hooks,
        primary_edition_id=attached_editions[0].edition_id if attached_editions else None,
        attached_edition_ids=[ed.edition_id for ed in attached_editions],
        attached_session_id=session_id,
    )

    system_prompt = _build_agent_system_prompt()
    user_prompt = _build_orientation_message(
        clean_q,
        attached_editions,
        measure_start,
        measure_end,
        session_id,
        include_quality_judge,
    )
    prior_turns = _normalize_history(history)
    is_anthropic = protocol.lower() == "anthropic"

    final_text = ""
    llm_error: str | None = None

    if is_anthropic:
        messages: list[dict[str, Any]] = [
            *prior_turns,
            {"role": "user", "content": user_prompt},
        ]
        tools = to_anthropic_tools()
        for round_idx in range(max_tool_rounds + 1):
            payload: dict[str, Any] = {
                "model": model,
                "max_tokens": 1400,
                "system": system_prompt,
                "messages": messages,
            }
            if round_idx < max_tool_rounds:
                payload["tools"] = tools

            status_code, data = await llm_call("anthropic", payload)
            if status_code >= 400:
                err_obj = data.get("error")
                llm_error = (
                    err_obj.get("message")
                    if isinstance(err_obj, dict) and err_obj.get("message")
                    else str(data.get("detail") or err_obj or f"HTTP {status_code}")
                )
                break

            content_blocks = data.get("content") if isinstance(data.get("content"), list) else []
            tool_uses = [b for b in content_blocks if isinstance(b, dict) and b.get("type") == "tool_use"]
            text_parts = [
                str(b.get("text") or "")
                for b in content_blocks
                if isinstance(b, dict) and b.get("type") == "text"
            ]

            if not tool_uses or round_idx >= max_tool_rounds:
                final_text = "\n".join(p for p in text_parts if p.strip()).strip()
                break

            messages.append({"role": "assistant", "content": content_blocks})
            tool_results = []
            for tu in tool_uses[:6]:
                t_name = str(tu.get("name") or "")
                t_args = tu.get("input") if isinstance(tu.get("input"), dict) else {}
                res = await execute_music_agent_tool(ctx, t_name, t_args)
                tool_results.append(
                    {
                        "type": "tool_result",
                        "tool_use_id": str(tu.get("id") or f"tu-{round_idx}"),
                        "content": _serialize_tool_result(res),
                    }
                )
            messages.append({"role": "user", "content": tool_results})
    else:
        messages = [
            {"role": "system", "content": system_prompt},
            *prior_turns,
            {"role": "user", "content": user_prompt},
        ]
        for round_idx in range(max_tool_rounds + 1):
            payload = {
                "model": model,
                "temperature": 0.3,
                "messages": messages,
            }
            if round_idx < max_tool_rounds:
                payload["tools"] = MUSIC_AGENT_TOOL_SCHEMAS

            status_code, data = await llm_call("openai_compat", payload)
            if status_code >= 400:
                err_obj = data.get("error")
                llm_error = (
                    err_obj.get("message")
                    if isinstance(err_obj, dict) and err_obj.get("message")
                    else str(data.get("detail") or err_obj or f"HTTP {status_code}")
                )
                break

            choices = data.get("choices") if isinstance(data.get("choices"), list) else []
            msg = choices[0].get("message") if choices and isinstance(choices[0], dict) else {}
            if not isinstance(msg, dict):
                llm_error = "Malformed completion response from AI provider."
                break

            tool_calls = msg.get("tool_calls") if isinstance(msg.get("tool_calls"), list) else []
            msg_content = str(msg.get("content") or "").strip()

            if not tool_calls or round_idx >= max_tool_rounds:
                final_text = msg_content
                break

            messages.append(
                {
                    "role": "assistant",
                    "content": msg.get("content"),
                    "tool_calls": tool_calls,
                }
            )
            for tc in tool_calls[:6]:
                fn = tc.get("function") if isinstance(tc.get("function"), dict) else {}
                t_name = str(fn.get("name") or "")
                raw_arg_str = fn.get("arguments")
                if isinstance(raw_arg_str, dict):
                    parsed_args = raw_arg_str
                else:
                    try:
                        parsed_args = json.loads(str(raw_arg_str or "{}"))
                        if not isinstance(parsed_args, dict):
                            parsed_args = {}
                    except json.JSONDecodeError:
                        parsed_args = {}
                res = await execute_music_agent_tool(ctx, t_name, parsed_args)
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": str(tc.get("id") or f"call-{round_idx}"),
                        "name": t_name,
                        "content": _serialize_tool_result(res),
                    }
                )

    if not final_text:
        reason = llm_error or "AI agent returned an empty response."
        fallback = _deterministic_fallback(
            fallback_note=f"BYOK agent fallback ({reason}) — answered via local Music Theory Engine."
        )
        # Preserve any side-effect tool trace/mutations that already succeeded
        fallback["toolTrace"] = [t.to_dict() for t in ctx.tool_trace]
        fallback["mutatedEditionIds"] = list(ctx.mutated_edition_ids)
        return fallback

    cited = _extract_measure_citations(final_text)
    actions = list(ctx.actions)
    if not actions and attached_editions and cited:
        actions.append(
            {
                "kind": "preview_measure",
                "label": f"Preview from m.{cited[0]}",
                "editionId": attached_editions[0].edition_id,
                "measure": cited[0],
            }
        )
        if len(cited) >= 2 and cited[-1] > cited[0]:
            actions.append(
                {
                    "kind": "set_loop",
                    "label": f"Loop m.{cited[0]}–{cited[-1]}",
                    "editionId": attached_editions[0].edition_id,
                    "measure": cited[0],
                    "endMeasure": cited[-1],
                }
            )

    ctx_bits: list[str] = []
    if attached_editions:
        ctx_bits.append(f"{attached_editions[0].work_title} ({attached_editions[0].edition_label})")
        if len(attached_editions) > 1:
            ctx_bits.append(f"+{len(attached_editions) - 1} other sheet(s)")
    if measure_start is not None:
        ctx_bits.append(
            f"m.{measure_start}"
            if (measure_end is None or measure_end == measure_start)
            else f"m.{measure_start}–{measure_end}"
        )
    if session_id:
        ctx_bits.append("Take Report")
    if ctx.tool_trace:
        ctx_bits.append(f"{len(ctx.tool_trace)} tool call(s)")

    return {
        "answer": final_text,
        "source": "byok_agent",
        "model": model,
        "citedMeasures": cited,
        "actions": _dedupe_actions(actions, max_items=5),
        "toolTrace": [t.to_dict() for t in ctx.tool_trace],
        "mutatedEditionIds": list(ctx.mutated_edition_ids),
        "contextSummary": " · ".join(ctx_bits) if ctx_bits else "Musix AI Agent",
        "groundedSystemPrompt": system_prompt,
        "groundedUserPrompt": user_prompt,
    }
