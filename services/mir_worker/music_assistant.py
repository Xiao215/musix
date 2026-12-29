from __future__ import annotations

import re
from dataclasses import dataclass

from .models import ParsedScore, ScoreNote
from .score_refiner import _midi_to_pitch_name, judge_sheet_quality
from .sheet_annotator import _is_baroque_or_dry_texture


def _safe_int(val: object, default: int = 0) -> int:
    if val is None or isinstance(val, bool):
        return default
    try:
        return int(float(val))  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return default


def _safe_float(val: object, default: float = 0.0) -> float:
    if val is None or isinstance(val, bool):
        return default
    try:
        f = float(val)  # type: ignore[arg-type]
        return f if f == f else default
    except (TypeError, ValueError):
        return default


def _extract_question_measures(
    question: str, min_measure: int, max_measure: int
) -> tuple[int | None, int | None, bool]:
    """Parse explicit measure mentions like 'm.4', 'm.3-6', 'bar 5', 'measures 2 to 4', '第4到第6小节'."""
    if max_measure < min_measure:
        return None, None, False

    range_patterns = [
        r"(?:\bm\.\s*|\[m\.?\s*|\bmeasures?\s+|\bbars?\s+|第\s*)(\d{1,3})\s*(?:[-–—~]|to|到)\s*(?:m\.\s*|第\s*)?(\d{1,3})",
    ]
    for pat in range_patterns:
        m = re.search(pat, question, flags=re.IGNORECASE)
        if m:
            raw_a, raw_b = int(m.group(1)), int(m.group(2))
            raw_lo, raw_hi = min(raw_a, raw_b), max(raw_a, raw_b)
            clamped = raw_lo < min_measure or raw_hi > max_measure
            lo = max(min_measure, min(raw_lo, max_measure))
            hi = max(lo, min(raw_hi, max_measure))
            return lo, hi, clamped

    single_patterns = [
        r"\[m\.?\s*(\d{1,3})\]",
        r"\bm\.\s*(\d{1,3})\b",
        r"\b(?:measure|bar)\s+(\d{1,3})\b",
        r"第\s*(\d{1,3})\s*小节",
    ]
    found: list[int] = []
    for pat in single_patterns:
        for m in re.finditer(pat, question, flags=re.IGNORECASE):
            found.append(int(m.group(1)))
    if found:
        raw_lo, raw_hi = min(found), max(found)
        clamped = raw_lo < min_measure or raw_hi > max_measure
        lo = max(min_measure, min(raw_lo, max_measure))
        hi = max(lo, min(raw_hi, max_measure))
        return lo, hi, clamped
    return None, None, False


def _summarize_measure_notes(notes: list[ScoreNote], key_sig: str) -> dict:
    rh = [n for n in notes if n.hand == "right"]
    lh = [n for n in notes if n.hand == "left"]
    rh_sorted = sorted(rh, key=lambda n: (n.offset_quarters, -n.midi))
    lh_sorted = sorted(lh, key=lambda n: (n.offset_quarters, n.midi))

    def _span(hand_notes: list[ScoreNote]) -> int:
        if len(hand_notes) < 2:
            return 0
        pitches = [n.midi for n in hand_notes]
        return max(pitches) - min(pitches)

    def _max_leap(hand_notes: list[ScoreNote], pick_highest: bool) -> int:
        """Compute largest successive onset-to-onset leap (ignoring simultaneous chord spans)."""
        if len(hand_notes) < 2:
            return 0
        by_onset: dict[int, list[int]] = {}
        for n in hand_notes:
            bucket = round(n.offset_quarters * 16)
            by_onset.setdefault(bucket, []).append(n.midi)
        if len(by_onset) < 2:
            return 0
        ordered_onsets = sorted(by_onset.keys())
        voice_line = [
            max(by_onset[b]) if pick_highest else min(by_onset[b]) for b in ordered_onsets
        ]
        return max(abs(voice_line[i] - voice_line[i - 1]) for i in range(1, len(voice_line)))

    return {
        "noteCount": len(notes),
        "rhNotes": [_midi_to_pitch_name(n.midi, key_sig) for n in rh_sorted[:8]],
        "lhNotes": [_midi_to_pitch_name(n.midi, key_sig) for n in lh_sorted[:8]],
        "rhSpanSemitones": _span(rh),
        "lhSpanSemitones": _span(lh),
        "rhMaxLeap": _max_leap(rh, pick_highest=True),
        "lhMaxLeap": _max_leap(lh, pick_highest=False),
    }


def _collect_active_overlay_summary(overlays: list[dict]) -> dict:
    pedals: list[dict] = []
    dynamics: list[dict] = []
    tempos: list[dict] = []
    fingerings: list[dict] = []
    diffs: list[dict] = []
    for ov in overlays:
        if not ov.get("visible", True):
            continue
        ltype = ov.get("layerType", "")
        items = [it for it in (ov.get("items") or []) if it.get("status", "proposed") != "rejected"]
        if ltype == "ai_pedal":
            pedals.extend(items)
        elif ltype == "reference_dynamics":
            dynamics.extend(items)
        elif ltype == "reference_tempo":
            tempos.extend(items)
        elif ltype == "fingering":
            fingerings.extend(items)
        elif ltype == "score_diff":
            diffs.extend(items)
    return {
        "pedals": pedals,
        "dynamics": dynamics,
        "tempos": tempos,
        "fingerings": fingerings,
        "diffs": diffs,
    }


@dataclass
class AssistantEditionInput:
    edition_id: str
    work_title: str
    composer: str
    edition_label: str
    genre_profile: str
    score: ParsedScore
    overlays: list[dict]


def _has_word(text: str, words: tuple[str, ...]) -> bool:
    return bool(re.search(r"\b(?:" + "|".join(words) + r")\b", text))


def _classify_intent(question: str, num_editions: int) -> str:
    q = question.lower()
    if num_editions >= 2 or _has_word(q, ("compare", "difference", "differences", "versus", "vs")) or any(
        k in q for k in ("对比", "区别", "不同")
    ):
        return "compare"
    if _has_word(q, ("take", "mistake", "mistakes", "wrong", "weak", "weakest", "drill", "report", "grade", "feedback")) or (
        "how did i" in q
    ) or any(k in q for k in ("演奏", "错音", "报告", "分数", "最弱")):
        return "take_report"
    if _has_word(q, ("pedal", "pedaling", "pedalling", "sustain", "blur", "muddy", "dry", "baroque", "damper")) or any(
        k in q for k in ("踏板", "延音", "糊")
    ):
        return "pedal"
    if _has_word(q, ("chord", "chords", "harmony", "harmonic", "key", "cadence", "progression", "modulation", "scale")) or any(
        k in q for k in ("和弦", "和声", "调性", "进行")
    ):
        return "harmony"
    if _has_word(
        q, ("dynamic", "dynamics", "loud", "soft", "cresc", "crescendo", "dim", "diminuendo", "phrase", "phrasing", "pp", "ff", "mf", "mp")
    ) or any(k in q for k in ("力度", "强弱", "渐强", "渐弱", "乐句")):
        return "dynamics"
    if _has_word(
        q, ("finger", "fingering", "hand", "hands", "leap", "leaps", "stretch", "voicing", "rh", "lh")
    ) or "left hand" in q or "right hand" in q or any(k in q for k in ("指法", "左手", "右手", "跨度")):
        return "technique"
    if _has_word(q, ("quality", "judge", "refine", "missing", "qa", "engraving", "clean")) or "fix sheet" in q or any(
        k in q for k in ("乐谱质量", "缺", "修正")
    ):
        return "sheet_quality"
    return "overview"


def build_music_assistant_response(
    question: str,
    editions: list[AssistantEditionInput],
    measure_start: int | None = None,
    measure_end: int | None = None,
    session_report: dict | None = None,
    include_quality_judge: bool = False,
) -> dict:
    """Build a strictly score-grounded answer, clickable studio actions, and BYOK LLM prompt payload."""
    clean_q = (question or "").strip() or "Give me a concise musical overview and practice plan for this sheet."
    if not editions:
        return {
            "answer": (
                "No sheet edition is currently attached. Use `@` or click **+ Reference** to attach a score "
                "from your library so I can inspect exact measures, harmonies, pedaling, and dynamics."
            ),
            "source": "music_theory_engine",
            "model": "musix-music-theory-v1",
            "citedMeasures": [],
            "actions": [],
            "groundedSystemPrompt": "You are Musix Studio's piano theory assistant.",
            "groundedUserPrompt": clean_q,
            "contextSummary": "No sheet referenced",
        }

    primary = editions[0]
    score = primary.score

    # Guard empty / 0-measure scores cleanly
    if not score.measures:
        return {
            "answer": (
                f"**{primary.work_title} — {primary.edition_label}** currently contains **0 engraved measures**. "
                "Import a MusicXML/MIDI score or use **Audio to Sheet** to draft measures before asking bar-level questions."
            ),
            "source": "music_theory_engine",
            "model": "musix-music-theory-v1",
            "citedMeasures": [],
            "actions": [
                {"kind": "open_refine", "label": "Open Refine & Judge", "editionId": primary.edition_id}
            ],
            "groundedSystemPrompt": "You are Musix Studio's piano theory assistant.",
            "groundedUserPrompt": clean_q,
            "contextSummary": f"{primary.work_title} (0 measures)",
        }

    measure_nums = [m.measure for m in score.measures]
    min_m = min(measure_nums)
    max_m = max(measure_nums)

    # Resolve target measure range from explicit pin OR inline question mention (normalizing swapped ranges)
    q_start, q_end, q_clamped = _extract_question_measures(clean_q, min_m, max_m)
    clamped_notice = False
    if measure_start is not None or measure_end is not None:
        raw_a = measure_start if measure_start is not None else measure_end
        raw_b = measure_end if measure_end is not None else measure_start
        assert raw_a is not None and raw_b is not None
        raw_lo, raw_hi = min(raw_a, raw_b), max(raw_a, raw_b)
        clamped_notice = raw_lo < min_m or raw_hi > max_m
        m_start: int | None = max(min_m, min(raw_lo, max_m))
        m_end: int | None = max(m_start, min(raw_hi, max_m))
    else:
        m_start, m_end, clamped_notice = q_start, q_end, q_clamped

    notes_by_measure: dict[int, list[ScoreNote]] = {}
    for n in score.notes:
        notes_by_measure.setdefault(n.measure, []).append(n)

    target_measures = (
        [m for m in score.measures if m_start <= m.measure <= (m_end or m_start)]
        if m_start is not None
        else list(score.measures)
    )
    if not target_measures:
        target_measures = list(score.measures[:8])

    ov_summary = _collect_active_overlay_summary(primary.overlays)
    is_baroque = _is_baroque_or_dry_texture(score, primary.genre_profile)
    baroque_reason = (
        "Baroque or dry contrapuntal/arpeggiated texture benefits from crisp finger-legato articulation"
    )
    intent = _classify_intent(clean_q, len(editions))
    quality_report = judge_sheet_quality(score) if (
        include_quality_judge or intent == "sheet_quality"
    ) else None

    actions: list[dict] = []
    cited_measures: list[int] = []

    def _cite(m_num: int) -> str:
        if m_num not in cited_measures:
            cited_measures.append(m_num)
        return f"[m.{m_num}]"

    # Build grounded prompt context for BYOK LLM (Gemini / Claude / OpenAI / Ollama)
    context_lines: list[str] = [
        f"PRIMARY SHEET: {primary.work_title} — {primary.edition_label} by {primary.composer}",
        f"Metadata: Key={score.key_signature}, Time={score.time_signature}, Tempo={round(score.tempo_bpm)} BPM, "
        f"Measures={min_m}..{max_m} ({len(score.measures)} bars), Genre={primary.genre_profile}, Static QA={round(score.qa_score)}/100.",
        f"Written markings: {len(score.dynamics)} dynamics, {len(score.pedal_marks)} pedal marks. "
        f"Active overlays: {len(ov_summary['pedals'])} AI pedals, {len(ov_summary['dynamics'])} dynamics, "
        f"{len(ov_summary['tempos'])} rubato cues, {len(ov_summary['fingerings'])} fingerings.",
        f"Texture assessment: {'Baroque/dry clarity (' + baroque_reason + ')' if is_baroque else 'Lyrical/harmonic sustain suitable'}.",
    ]
    if m_start is not None:
        context_lines.append(
            f"PINNED MEASURE FOCUS: m.{m_start}"
            + (f"–{m_end}" if m_end and m_end != m_start else "")
            + (" (clamped to score range)" if clamped_notice else "")
        )

    context_lines.append("MEASURE-BY-MEASURE SCORE DATA:")
    for m in target_measures[:24]:
        ns = _summarize_measure_notes(notes_by_measure.get(m.measure, []), score.key_signature)
        ov_ped = [p for p in ov_summary["pedals"] if _safe_int(p.get("measure"), -999) == m.measure]
        ped_str = "written Ped." if m.pedal_expected else (f"AI Ped. ({len(ov_ped)})" if ov_ped else "dry")
        dyn_str = m.expected_dynamic or "none"
        context_lines.append(
            f"  m.{m.measure}: chord={m.harmony_label or '—'}, dyn={dyn_str}, pedal={ped_str}, "
            f"RH={','.join(ns['rhNotes']) or 'rest'}, LH={','.join(ns['lhNotes']) or 'rest'} "
            f"(RH span {ns['rhSpanSemitones']}st, LH span {ns['lhSpanSemitones']}st)"
        )

    if len(editions) > 1:
        context_lines.append("ADDITIONAL REFERENCED EDITIONS:")
        for extra in editions[1:4]:
            es = extra.score
            context_lines.append(
                f"  - {extra.work_title} ({extra.edition_label}): {es.measure_count}m, {es.key_signature}, "
                f"{es.time_signature}, {round(es.tempo_bpm)} BPM, QA {round(es.qa_score)}/100, "
                f"{len(es.dynamics)} dynamics, {len(es.pedal_marks)} pedal marks."
            )

    if session_report:
        scores_map = session_report.get("scores") or {}
        weak = session_report.get("weakestSection")
        context_lines.append(
            f"ATTACHED PRACTICE TAKE REPORT ({session_report.get('workTitle', primary.work_title)}): "
            f"Overall={scores_map.get('overall')}, Pitch={scores_map.get('pitch')}, "
            f"Rhythm={scores_map.get('rhythm')}, Dynamics={scores_map.get('dynamics')}, "
            f"Pedal={scores_map.get('pedal')}, Articulation={scores_map.get('articulation')}, "
            f"Voicing={scores_map.get('voicing')}."
        )
        if isinstance(weak, dict):
            ws = _safe_int(weak.get("startMeasure", weak.get("measureStart")), min_m)
            we = _safe_int(weak.get("endMeasure", weak.get("measureEnd")), ws)
            w_avg = round(_safe_float(weak.get("averageScore"), 0.0), 1)
            w_cat = weak.get("primaryCategory") or weak.get("primaryReason") or "general"
            context_lines.append(
                f"  Weakest Section: m.{ws}–{we} (avg {w_avg}/100, primary focus: {w_cat})"
            )
        for iss in (session_report.get("issues") or [])[:8]:
            if isinstance(iss, dict):
                im = _safe_int(iss.get("measure"), min_m)
                context_lines.append(
                    f"  Issue m.{im} [{iss.get('category', 'note')}]: {iss.get('title', '')} — {iss.get('detail', '')}"
                )

    if quality_report:
        axes = quality_report.get("axes") or {}
        context_lines.append(
            f"SHEET QUALITY JUDGE: Overall={quality_report.get('overallScore')}/100 ({quality_report.get('tier')}), "
            f"Engraving={axes.get('engravingCleanliness')}, Expressive={axes.get('expressiveDetail')}, "
            f"Playability={axes.get('playability')}. Verdict: {quality_report.get('verdict')}"
        )

    grounded_system = "\n".join([
        "You are Musix AI, an expert conservatory piano teacher and music theorist embedded in a sheet-music studio.",
        "STRICT RULES:",
        "1. Ground every claim strictly in the provided score measures, harmony labels, markings, and practice report data.",
        "2. Cite specific bars inline using bracketed tags like [m.3] or [m.5] so the user can click to jump directly to that measure.",
        "3. Never critique microphone quality, room acoustics, or background noise.",
        "4. Reply in the same language as the user's question (English if English, Chinese if Chinese, etc.).",
        "5. Keep your answer concise, musical, and directly actionable at the piano keyboard (bullet points preferred).",
    ])
    grounded_user = f"REFERENCED STUDIO CONTEXT:\n{chr(10).join(context_lines)}\n\nUSER QUESTION:\n{clean_q}"

    # Deterministic Music Theory Engine answer (works with 0 API key, and serves as reliable fallback)
    answer_parts: list[str] = []
    if clamped_notice and m_start is not None:
        answer_parts.append(
            f"*Note: This score spans measures {min_m}–{max_m}; focusing on the nearest valid bar(s) "
            f"m.{m_start}" + (f"–{m_end}.*" if m_end and m_end != m_start else ".*")
        )

    if intent == "compare" and len(editions) >= 2:
        answer_parts.append(f"**Edition Comparison ({len(editions)} referenced sheets):**")
        for ed in editions[:4]:
            es = ed.score
            ov_s = _collect_active_overlay_summary(ed.overlays)
            answer_parts.append(
                f"- **{ed.work_title} — {ed.edition_label}**: {es.measure_count}m · {es.key_signature} · "
                f"{es.time_signature} · {round(es.tempo_bpm)} BPM · QA **{round(es.qa_score)}/100** · "
                f"{len(es.dynamics)} dynamics ({len(ov_s['dynamics'])} overlay) · "
                f"{len(es.pedal_marks)} pedals ({len(ov_s['pedals'])} overlay)."
            )
        best = max(editions, key=lambda e: e.score.qa_score)
        lowest = min(editions, key=lambda e: e.score.qa_score)
        answer_parts.append(
            f"\n**Recommendation:** *{best.work_title} — {best.edition_label}* has the cleanest static notation "
            f"(QA {round(best.score.qa_score)}/100). Use **Refine & Judge** on *{lowest.work_title}* to add missing expressive markings or verify audio fidelity."
        )
        actions.append(
            {
                "kind": "open_refine",
                "label": f"Refine {lowest.work_title[:24]}",
                "editionId": lowest.edition_id,
            }
        )

    elif intent == "pedal":
        if is_baroque:
            answer_parts.append(
                f"**Pedaling Guidance for {primary.work_title} ({score.key_signature}):**\n"
                f"Keep this piece **predominantly dry (finger-legato)** — {baroque_reason}. "
                "Using full sustain pedal across moving Baroque counterpoint or broken-chord basslines blurs non-chord passing tones."
            )
            last_m = score.measures[-1].measure
            answer_parts.append(
                f"- Use crisp finger-connection across {_cite(target_measures[0].measure)}–{_cite(target_measures[-1].measure)}.\n"
                f"- At most, add a brief acoustic touch of half-pedal on the final cadential resonance at {_cite(last_m)}."
            )
        else:
            changes: list[str] = []
            prev_ch = ""
            for m in target_measures:
                ch = m.harmony_label or "—"
                if ch != prev_ch and len(changes) < 8:
                    changes.append(f"{_cite(m.measure)} **{ch}**")
                prev_ch = ch
            written_cnt = len(score.pedal_marks)
            ai_cnt = len(ov_summary["pedals"])
            answer_parts.append(
                f"**Syncopated Pedaling Plan for {primary.work_title} ({score.key_signature}, {score.time_signature}):**"
            )
            answer_parts.append(
                f"- **Harmony changes requiring fresh pedal lifts:** {' → '.join(changes) if changes else 'Change cleanly on each bass root shift'}."
            )
            answer_parts.append(
                "- **Technique:** Depress the damper pedal a fraction of a second *after* beat 1 lands, and lift cleanly right as the next bar's bass note sounds so adjacent chords never smear."
            )
            if written_cnt == 0 and ai_cnt == 0:
                answer_parts.append(
                    "- **Sheet Status:** This edition currently has **0 written pedal marks**. Click **Auto-Annotate Pedal** below to generate harmonic pedal overlays and hear the difference in Preview!"
                )
                actions.append(
                    {"kind": "auto_annotate", "label": "Auto-Annotate Pedal", "editionId": primary.edition_id}
                )
            else:
                answer_parts.append(
                    f"- **Sheet Status:** {written_cnt} written pedal mark(s) and {ai_cnt} active AI pedal overlay(s) detected. Toggle **AI Pedal/Dyn ON** vs **Raw Score** in the transport bar to audition the clarity."
                )
        first_m = target_measures[0].measure
        actions.append(
            {"kind": "preview_measure", "label": f"Preview from m.{first_m}", "editionId": primary.edition_id, "measure": first_m}
        )

    elif intent == "harmony":
        prog_items = [f"{_cite(m.measure)} **{m.harmony_label or '—'}**" for m in target_measures[:16]]
        answer_parts.append(
            f"**Harmonic Roadmap — {primary.work_title} ({score.key_signature}, {score.time_signature}):**"
        )
        answer_parts.append("- " + "  |  ".join(prog_items))
        unique_chords = list(dict.fromkeys(m.harmony_label for m in target_measures if m.harmony_label))
        if unique_chords:
            answer_parts.append(
                f"- **Harmonic Palette ({len(unique_chords)} distinct chords):** {', '.join(unique_chords[:10])}."
            )
        if len(target_measures) >= 2:
            c1 = target_measures[-2]
            c2 = target_measures[-1]
            answer_parts.append(
                f"- **Phrase Cadence:** Resolves from {_cite(c1.measure)} ({c1.harmony_label or '—'}) into {_cite(c2.measure)} ({c2.harmony_label or '—'}); let the bass anchor ring while tapering the upper melody."
            )
        first_m = target_measures[0].measure
        actions.append(
            {"kind": "preview_measure", "label": f"Audition Harmony from m.{first_m}", "editionId": primary.edition_id, "measure": first_m}
        )

    elif intent == "dynamics":
        dyn_bars = [
            f"{_cite(m.measure)} `{m.expected_dynamic}`"
            for m in target_measures
            if m.expected_dynamic
        ]
        rh_all = [n for m in target_measures for n in notes_by_measure.get(m.measure, []) if n.hand == "right"]
        apex_note = max(rh_all, key=lambda n: n.midi) if rh_all else None
        answer_parts.append(
            f"**Dynamics & Phrase Shaping — {primary.work_title}:**"
        )
        if dyn_bars:
            answer_parts.append("- **Marked Dynamic Arc:** " + " → ".join(dyn_bars[:12]))
        else:
            answer_parts.append(
                "- **Marked Dynamic Arc:** No explicit written dynamics in this span yet — shape naturally toward the melodic apex and taper cadences."
            )
            actions.append(
                {"kind": "auto_annotate", "label": "Auto-Annotate Phrasing", "editionId": primary.edition_id}
            )
        if apex_note:
            answer_parts.append(
                f"- **Melodic Apex:** Highest right-hand tone is **{_midi_to_pitch_name(apex_note.midi, score.key_signature)}** at {_cite(apex_note.measure)} — build gentle forward momentum into this bar, then release weight afterward."
            )
            actions.append(
                {"kind": "preview_measure", "label": f"Preview Apex at m.{apex_note.measure}", "editionId": primary.edition_id, "measure": apex_note.measure}
            )
        answer_parts.append(
            "- **Voicing Balance:** Keep left-hand accompaniment roughly 1–2 dynamic steps softer than the singing right-hand top voice (device-agnostic relative contrast is what Musix grades!)."
        )

    elif intent == "technique":
        stretches: list[tuple[int, str, int]] = []
        for m in target_measures:
            ns = _summarize_measure_notes(notes_by_measure.get(m.measure, []), score.key_signature)
            if ns["rhMaxLeap"] >= 10:
                stretches.append((m.measure, "Right Hand", ns["rhMaxLeap"]))
            if ns["lhMaxLeap"] >= 12:
                stretches.append((m.measure, "Left Hand", ns["lhMaxLeap"]))
        answer_parts.append(
            f"**Hands, Leaps & Fingering Analysis — {primary.work_title}:**"
        )
        if stretches:
            for m_num, hand_label, semi in stretches[:5]:
                answer_parts.append(
                    f"- {_cite(m_num)} **{hand_label} leap ({semi} semitones):** Prepare the target thumb/5th finger position early during the preceding beat; practice at **0.7x** hands-separate first."
                )
        else:
            first_m = target_measures[0].measure
            last_m = target_measures[-1].measure
            answer_parts.append(
                f"- Hand spans across {_cite(first_m)}–{_cite(last_m)} sit comfortably within a standard octave reach — focus on smooth wrist rotation and even voicing."
            )
        if ov_summary["fingerings"]:
            hints = [
                f"{_cite(_safe_int(it.get('measure'), min_m))} {it.get('label', '')}"
                for it in ov_summary["fingerings"][:5]
            ]
            answer_parts.append(f"- **Active Fingering Hints:** {', '.join(hints)}.")
        focus_m = stretches[0][0] if stretches else target_measures[0].measure
        actions.append(
            {"kind": "preview_measure", "label": f"Preview m.{focus_m}", "editionId": primary.edition_id, "measure": focus_m}
        )
        if len(target_measures) >= 2:
            actions.append(
                {
                    "kind": "set_loop",
                    "label": f"Loop m.{focus_m}–{min(max_m, focus_m + 3)}",
                    "editionId": primary.edition_id,
                    "measure": focus_m,
                    "endMeasure": min(max_m, focus_m + 3),
                }
            )

    elif intent == "take_report":
        if session_report:
            sc = session_report.get("scores") or {}
            weak = session_report.get("weakestSection")
            answer_parts.append(
                f"**Practice Take Breakdown — {session_report.get('workTitle', primary.work_title)} "
                f"(Overall {round(_safe_float(sc.get('overall'), 0.0))}/100):**"
            )
            answer_parts.append(
                f"- **6 Axes:** Pitch {round(_safe_float(sc.get('pitch'), 0.0))} · "
                f"Rhythm {round(_safe_float(sc.get('rhythm'), 0.0))} · "
                f"Dynamics {round(_safe_float(sc.get('dynamics'), 0.0))} · "
                f"Pedal {round(_safe_float(sc.get('pedal'), 0.0))} · "
                f"Articulation {round(_safe_float(sc.get('articulation'), 0.0))} · "
                f"Voicing {round(_safe_float(sc.get('voicing'), 0.0))}."
            )
            if isinstance(weak, dict):
                ws = max(min_m, min(max_m, _safe_int(weak.get("startMeasure", weak.get("measureStart")), min_m)))
                we = max(ws, min(max_m, _safe_int(weak.get("endMeasure", weak.get("measureEnd")), ws)))
                w_avg = round(_safe_float(weak.get("averageScore"), 0.0))
                w_reason = weak.get("primaryCategory") or weak.get("primaryReason") or "targeted slow practice"
                answer_parts.append(
                    f"- **Priority Focus** ({_cite(ws)}–{_cite(we)}): Averaged **{w_avg}/100** "
                    f"(primary focus: **{w_reason}**)."
                )
                actions.append(
                    {"kind": "set_loop", "label": f"Loop Weakest m.{ws}–{we}", "editionId": primary.edition_id, "measure": ws, "endMeasure": we}
                )
                actions.append(
                    {"kind": "jump_measure", "label": f"Jump to m.{ws}", "editionId": primary.edition_id, "measure": ws}
                )
            top_issues = (session_report.get("issues") or [])[:4]
            for iss in top_issues:
                if isinstance(iss, dict):
                    im = _safe_int(iss.get("measure"), min_m)
                    answer_parts.append(f"- {_cite(im)} **{iss.get('title', 'Issue')}** — {iss.get('detail', '')}")
        else:
            answer_parts.append(
                f"No practice take is attached yet for **{primary.work_title}**. Record a take (Mic/MIDI/Audio) "
                "or click **Run Demo** in Practice Studio, then attach `@Latest Take` here for bar-by-bar coaching!"
            )
            first_m = target_measures[0].measure
            actions.append(
                {"kind": "preview_measure", "label": f"Preview Sheet from m.{first_m}", "editionId": primary.edition_id, "measure": first_m}
            )

    elif intent == "sheet_quality" and quality_report is not None:
        ax = quality_report["axes"]
        answer_parts.append(
            f"**Sheet Quality Judge — {primary.work_title} ({primary.edition_label}): "
            f"{round(_safe_float(quality_report.get('overallScore'), 0.0))}/100 ({quality_report['tier']})**"
        )
        answer_parts.append(
            f"- **Axes:** Engraving {round(_safe_float(ax.get('engravingCleanliness'), 0.0))} · "
            f"Expressive Detail {round(_safe_float(ax.get('expressiveDetail'), 0.0))} · "
            f"Playability {round(_safe_float(ax.get('playability'), 0.0))}."
        )
        answer_parts.append(f"- **Verdict:** {quality_report['verdict']}")
        if quality_report.get("recommendations"):
            for rec in quality_report["recommendations"][:3]:
                answer_parts.append(f"- **Recommended Fix:** {rec}")
        if not score.pedal_marks or not score.dynamics:
            actions.append(
                {"kind": "auto_annotate", "label": "Auto-Annotate Pedal & Phrasing", "editionId": primary.edition_id}
            )
        actions.append({"kind": "open_refine", "label": "Open in Refine & Judge", "editionId": primary.edition_id})

    else:
        # Measure deep-dive or full score overview
        if m_start is not None:
            span_label = f"m.{m_start}" if m_end == m_start else f"m.{m_start}–{m_end}"
            answer_parts.append(
                f"**Measure Spotlight ({span_label}) — {primary.work_title} ({score.key_signature}, {round(score.tempo_bpm)} BPM):**"
            )
            for m in target_measures[:6]:
                ns = _summarize_measure_notes(notes_by_measure.get(m.measure, []), score.key_signature)
                ov_ped = [p for p in ov_summary["pedals"] if _safe_int(p.get("measure"), -999) == m.measure]
                ped_note = "Ped. marked" if m.pedal_expected else ("AI Ped. proposed" if ov_ped else "Dry / unpedaled")
                answer_parts.append(
                    f"- {_cite(m.measure)} **{m.harmony_label or '—'}** · Dynamic `{m.expected_dynamic or 'mf'}` · {ped_note}\n"
                    f"  RH: `{' '.join(ns['rhNotes']) or 'rest'}` · LH: `{' '.join(ns['lhNotes']) or 'rest'}`"
                )
            actions.append(
                {"kind": "preview_measure", "label": f"Preview from m.{m_start}", "editionId": primary.edition_id, "measure": m_start}
            )
            if m_end and m_end > m_start:
                actions.append(
                    {"kind": "set_loop", "label": f"Loop m.{m_start}–{m_end}", "editionId": primary.edition_id, "measure": m_start, "endMeasure": m_end}
                )
        else:
            prog_preview = " → ".join(
                f"{_cite(m.measure)} {m.harmony_label or '—'}" for m in score.measures[:8]
            )
            answer_parts.append(
                f"**Score Overview — {primary.work_title} ({primary.composer}):**\n"
                f"- **Structure:** {len(score.measures)} measures · **{score.key_signature}** · **{score.time_signature}** · **{round(score.tempo_bpm)} BPM** · Static QA **{round(score.qa_score)}/100**."
            )
            if prog_preview:
                answer_parts.append(f"- **Opening Harmony:** {prog_preview}.")
            answer_parts.append(
                f"- **Expressive Markings:** {len(score.dynamics)} written dynamic(s), {len(score.pedal_marks)} written pedal mark(s)"
                + (
                    f", plus {len(ov_summary['pedals'])} AI pedal overlay(s)."
                    if ov_summary["pedals"]
                    else "."
                )
            )
            if not is_baroque and len(score.pedal_marks) == 0 and len(ov_summary["pedals"]) == 0:
                answer_parts.append(
                    "- **Tip:** This arrangement has no sustain pedal markings yet — try **Auto-Annotate Pedal** or ask me *\"How should I pedal this piece?\"*."
                )
                actions.append(
                    {"kind": "auto_annotate", "label": "Auto-Annotate Pedal", "editionId": primary.edition_id}
                )
            first_bar = score.measures[0].measure
            actions.append(
                {"kind": "preview_measure", "label": f"Preview from m.{first_bar}", "editionId": primary.edition_id, "measure": first_bar}
            )

    # Deduplicate actions by kind+edition+measure
    dedup_actions: list[dict] = []
    seen_act: set[tuple] = set()
    for act in actions:
        key = (act.get("kind"), act.get("editionId"), act.get("measure"), act.get("endMeasure"))
        if key not in seen_act:
            seen_act.add(key)
            dedup_actions.append(act)

    ctx_bits = [f"{primary.work_title} ({primary.edition_label})"]
    if m_start is not None:
        ctx_bits.append(f"m.{m_start}" if m_end == m_start else f"m.{m_start}–{m_end}")
    if len(editions) > 1:
        ctx_bits.append(f"+{len(editions) - 1} other sheet(s)")
    if session_report:
        ctx_bits.append("Take Report")
    if quality_report:
        ctx_bits.append("Sheet Judge")

    return {
        "answer": "\n".join(answer_parts),
        "source": "music_theory_engine",
        "model": "musix-music-theory-v1",
        "citedMeasures": sorted(cited_measures),
        "actions": dedup_actions[:4],
        "groundedSystemPrompt": grounded_system,
        "groundedUserPrompt": grounded_user,
        "contextSummary": " · ".join(ctx_bits),
    }
