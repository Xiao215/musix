from __future__ import annotations

import hashlib
import io
import xml.etree.ElementTree as ET
import zipfile
from collections import defaultdict
from pathlib import Path

from music21 import articulations as m21_art
from music21 import chord, converter, dynamics, key, meter, spanner, stream, tempo

from .models import (
    ParsedScore,
    ScoreDynamic,
    ScoreMeasure,
    ScoreNote,
    ScorePedalMark,
    StaticQaIssue,
)

DYNAMIC_TARGET_NORM: dict[str, float] = {
    "ppp": 0.12,
    "pp": 0.22,
    "p": 0.34,
    "mp": 0.48,
    "mf": 0.60,
    "f": 0.76,
    "ff": 0.88,
    "fff": 0.96,
    "sfz": 0.92,
    "fp": 0.80,
}


MAX_DECOMPRESSED_MXL_BYTES = 50 * 1024 * 1024


def _extract_musicxml_bytes(raw_bytes: bytes, filename: str) -> bytes:
    """Handle both uncompressed .xml/.musicxml and compressed .mxl zip containers safely."""
    lower = filename.lower()
    if lower.endswith(".mxl") or raw_bytes[:2] == b"PK":
        with zipfile.ZipFile(io.BytesIO(raw_bytes)) as zf:
            xml_candidates = [
                n for n in zf.namelist()
                if n.lower().endswith((".xml", ".musicxml"))
                and not n.upper().startswith("META-INF")
                and ".." not in n
            ]
            if xml_candidates:
                info = zf.getinfo(xml_candidates[0])
                if info.file_size > MAX_DECOMPRESSED_MXL_BYTES:
                    raise ValueError("Compressed MusicXML exceeds 50MB safety limit.")
                data = zf.read(xml_candidates[0])
                if len(data) > MAX_DECOMPRESSED_MXL_BYTES:
                    raise ValueError("Decompressed MusicXML exceeds 50MB safety limit.")
                return data
    return raw_bytes


def _extract_raw_xml_pedal_events(xml_bytes: bytes) -> list[tuple[int, float, int, float]]:
    """Parse MusicXML <pedal type='start|stop|change'/> with exact beat offsets inside each measure."""
    import xml.etree.ElementTree as ET

    events: list[tuple[int, float, int, float]] = []
    try:
        root = ET.fromstring(xml_bytes)
    except Exception:
        return events

    for part in root.findall(".//part"):
        divisions = 1.0
        active: tuple[int, float] | None = None
        last_m_num = 1
        last_rel_q = 0.0
        for m_el in part.findall("measure"):
            try:
                m_num = max(1, int(m_el.attrib.get("number", "1")))
            except ValueError:
                m_num = 1
            last_m_num = m_num
            cursor_div = 0.0
            max_div = 0.0
            for child in list(m_el):
                tag = child.tag.split("}")[-1]
                if tag == "attributes":
                    div_el = child.find("divisions")
                    if div_el is not None and div_el.text:
                        try:
                            d_val = float(div_el.text)
                            if d_val > 0:
                                divisions = d_val
                        except ValueError:
                            pass
                elif tag == "direction":
                    ped = child.find(".//direction-type/pedal")
                    if ped is not None:
                        p_type = (ped.attrib.get("type") or "").lower()
                        rel_q = max(0.0, cursor_div / divisions)
                        if p_type == "start":
                            if active is not None:
                                sm, sq = active
                                if (m_num, rel_q) > (sm, sq):
                                    events.append((sm, sq, m_num, rel_q))
                            active = (m_num, rel_q)
                        elif p_type == "change":
                            if active is not None:
                                sm, sq = active
                                if (m_num, rel_q) > (sm, sq):
                                    events.append((sm, sq, m_num, rel_q))
                            active = (m_num, rel_q)
                        elif p_type == "stop" and active is not None:
                            sm, sq = active
                            events.append((sm, sq, max(sm, m_num), rel_q))
                            active = None
                elif tag == "note":
                    if child.find("chord") is None:
                        dur_el = child.find("duration")
                        if dur_el is not None and dur_el.text:
                            try:
                                cursor_div += float(dur_el.text)
                                max_div = max(max_div, cursor_div)
                            except ValueError:
                                pass
                elif tag == "backup":
                    dur_el = child.find("duration")
                    if dur_el is not None and dur_el.text:
                        try:
                            cursor_div = max(0.0, cursor_div - float(dur_el.text))
                        except ValueError:
                            pass
                elif tag == "forward":
                    dur_el = child.find("duration")
                    if dur_el is not None and dur_el.text:
                        try:
                            cursor_div += float(dur_el.text)
                            max_div = max(max_div, cursor_div)
                        except ValueError:
                            pass
            last_rel_q = max(0.5, max_div / divisions)
        if active is not None:
            sm, sq = active
            events.append((sm, sq, last_m_num, last_rel_q))
    return events


def _extract_raw_xml_tempo(xml_bytes: bytes) -> float | None:
    """Extract initial <sound tempo="..."/> fallback when explicit MetronomeMark is absent."""
    import re as _re

    m = _re.search(rb'<sound[^>]*\btempo="([0-9]+(?:\.[0-9]+)?)"', xml_bytes)
    if m:
        try:
            val = float(m.group(1))
            if 24.0 <= val <= 320.0:
                return val
        except ValueError:
            pass
    return None


def _compute_pitch_contour_hash(notes: list[ScoreNote]) -> str:
    melody = [n for n in notes if n.is_melody] or notes
    if len(melody) < 2:
        return hashlib.sha256(b"empty-contour").hexdigest()[:16]
    intervals = []
    for a, b in zip(melody[:64], melody[1:65], strict=False):
        diff = b.midi - a.midi
        if diff > 2:
            intervals.append("U")
        elif diff > 0:
            intervals.append("u")
        elif diff < -2:
            intervals.append("D")
        elif diff < 0:
            intervals.append("d")
        else:
            intervals.append("s")
    return hashlib.sha256("".join(intervals).encode("utf-8")).hexdigest()[:16]


def _safe_offset_in_hierarchy(el: object, root: stream.Stream) -> float | None:
    """Safely resolve an element's quarterLength offset even across multi-voice / spanner scores."""
    try:
        return float(el.getOffsetInHierarchy(root))  # type: ignore[attr-defined]
    except Exception:
        pass
    try:
        active_site = getattr(el, "activeSite", None)
        if active_site is not None:
            site_off = float(active_site.getOffsetInHierarchy(root))
            return site_off + float(getattr(el, "offset", 0.0) or 0.0)
    except Exception:
        pass
    try:
        return float(getattr(el, "offset", 0.0) or 0.0)
    except Exception:
        return None


def _audit_musicxml_readability(xml_bytes: bytes) -> tuple[float, list[StaticQaIssue]]:
    """Audit raw MusicXML for human sight-reading / engraving defects.

    Catches:
    1. MID_TIE_CLEF_CHANGE: changing clef on a measure whose opening note is tied from the previous bar
       (creates diagonal ties slashing across the clef sign).
    2. EXCESSIVE_CLEF_SWITCHING: clef whiplash (flip-flopping within <= 2 bars or needless 1-bar Bass->Treble
       switches for notes <= A4 that read cleanly in bass clef).
    3. EXTREME_LEDGER_LINES: sustained (>= 2 consecutive bars) 5+ ledger-line notes (>= D5 in Bass Clef
       or <= D3 in Treble Clef) without switching clefs.
    4. MALFORMED_PEDAL_MARKING: nested <pedal type="start"> without intervening stop, or start after last note.
    """
    issues: list[StaticQaIssue] = []
    penalty = 0.0
    try:
        root = ET.fromstring(xml_bytes)
    except Exception:
        return 0.0, []

    step_semis = {"C": 0, "D": 2, "E": 4, "F": 5, "G": 7, "A": 9, "B": 11}
    mid_tie_pen = 0.0
    whiplash_pen = 0.0
    ledger_pen = 0.0
    pedal_pen = 0.0

    for p_idx, part_el in enumerate(root.findall("part")):
        # Track active clef sign per staff number within this part
        cur_clef: dict[str, str] = {}
        clef_history: dict[str, list[tuple[int, str, int]]] = defaultdict(list)  # (bar, sign, max_midi_in_bar)
        extreme_run: dict[str, list[int]] = defaultdict(list)
        pedal_open = False

        for m_idx, m_el in enumerate(part_el.findall("measure")):
            try:
                m_num = int(m_el.attrib.get("number", str(m_idx + 1)))
            except ValueError:
                m_num = m_idx + 1

            # Collect clef changes in this measure (by staff number)
            new_clefs: dict[str, str] = {}
            for attr_el in m_el.findall("attributes"):
                for cl_el in attr_el.findall("clef"):
                    st_num = cl_el.attrib.get("number", "1")
                    sign = (cl_el.findtext("sign") or "").strip().upper()
                    if sign in ("G", "F", "C"):
                        new_clefs[st_num] = sign

            # Collect per-staff pitched notes & whether the opening event is a tie continuation
            staff_pitches: dict[str, list[int]] = defaultdict(list)
            staff_first_tied: dict[str, bool] = {}
            children = list(m_el)
            last_note_idx = max(
                (i for i, ch in enumerate(children) if ch.tag.split("}")[-1] == "note"),
                default=-1,
            )

            for c_idx, ch in enumerate(children):
                tag = ch.tag.split("}")[-1]
                if tag == "note":
                    st_num = (ch.findtext("staff") or "1").strip()
                    if ch.find("rest") is not None:
                        if st_num not in staff_first_tied:
                            staff_first_tied[st_num] = False
                        continue
                    p_el = ch.find("pitch")
                    if p_el is not None:
                        st = (p_el.findtext("step") or "").strip().upper()
                        alt = int(p_el.findtext("alter") or "0")
                        octv = int(p_el.findtext("octave") or "4")
                        if st in step_semis:
                            mv = step_semis[st] + alt + (octv + 1) * 12
                            staff_pitches[st_num].append(mv)
                            if st_num not in staff_first_tied:
                                tie_types = {t.attrib.get("type") for t in ch.findall("tie")}
                                staff_first_tied[st_num] = bool(tie_types & {"stop", "continue"})
                elif tag == "direction":
                    p_tag = ch.find(".//pedal")
                    if p_tag is not None and p_tag.attrib.get("line", "yes") == "yes":
                        pt = (p_tag.attrib.get("type") or "").strip().lower()
                        if pt == "start":
                            if pedal_open and pedal_pen < 15.0:
                                issues.append(
                                    StaticQaIssue(
                                        id=f"qa-ped-nested-{p_idx}-{m_num}",
                                        measure=m_num,
                                        severity="warning",
                                        code="MALFORMED_PEDAL_MARKING",
                                        message=f"Nested sustain pedal start in measure {m_num} without closing the previous pedal.",
                                        suggestion="Close each pedal span cleanly before starting the next re-pedal.",
                                    )
                                )
                                pedal_pen += 5.0
                            if c_idx > last_note_idx and last_note_idx >= 0 and pedal_pen < 15.0:
                                issues.append(
                                    StaticQaIssue(
                                        id=f"qa-ped-end-{p_idx}-{m_num}",
                                        measure=m_num,
                                        severity="warning",
                                        code="MALFORMED_PEDAL_MARKING",
                                        message=f"Pedal start placed after the last note of measure {m_num}.",
                                        suggestion="Anchor pedal starts to the downbeat of the next measure instead of the barline.",
                                    )
                                )
                                pedal_pen += 5.0
                            pedal_open = True
                        elif pt == "stop":
                            pedal_open = False

            # Evaluate clef transitions & ledger-line readability per staff
            for st_num, sign in new_clefs.items():
                prev_sign = cur_clef.get(st_num)
                if prev_sign is not None and prev_sign != sign and m_num > 1:
                    # Check 1: Mid-tie clef change
                    if staff_first_tied.get(st_num, False) and mid_tie_pen < 20.0:
                        issues.append(
                            StaticQaIssue(
                                id=f"qa-clef-tie-{p_idx}-{st_num}-{m_num}",
                                measure=m_num,
                                severity="warning",
                                code="MID_TIE_CLEF_CHANGE",
                                message=(
                                    f"Clef changes mid-tie ({prev_sign} -> {sign}) at measure {m_num}, "
                                    "causing tie lines to cross the clef symbol."
                                ),
                                suggestion="Keep the same clef across tied notes and only switch clef on a fresh untied phrase.",
                            )
                        )
                        mid_tie_pen += 8.0

                    # Check 2: Rapid clef whiplash (flip-flop within <= 2 bars)
                    hist = clef_history[st_num]
                    if hist:
                        prev_bar, prev_to, prev_max_m = hist[-1]
                        bar_gap = m_num - prev_bar
                        unnecessary_short_treble = prev_to == "G" and sign == "F" and bar_gap <= 2 and prev_max_m <= 69
                        if (bar_gap <= 2 or unnecessary_short_treble) and whiplash_pen < 18.0:
                            issues.append(
                                StaticQaIssue(
                                    id=f"qa-clef-whiplash-{p_idx}-{st_num}-{m_num}",
                                    measure=m_num,
                                    severity="warning",
                                    code="EXCESSIVE_CLEF_SWITCHING",
                                    message=(
                                        f"Frequent clef switching around measures {prev_bar}–{m_num} "
                                        f"(switched back after {bar_gap} bar{'s' if bar_gap != 1 else ''})."
                                    ),
                                    suggestion="Reserve clef changes for sustained phrases (>= 3 bars) or 4+ ledger lines.",
                                )
                            )
                            whiplash_pen += 6.0
                    bar_max = max(staff_pitches.get(st_num, [60]))
                    clef_history[st_num].append((m_num, sign, bar_max))
                cur_clef[st_num] = sign

            # Update max pitch seen during the most recent clef segment (for unnecessary_short_treble check)
            for st_num, pitches in staff_pitches.items():
                if not pitches:
                    continue
                if clef_history[st_num]:
                    hb, hs, hmax = clef_history[st_num][-1]
                    clef_history[st_num][-1] = (hb, hs, max(hmax, max(pitches)))

                active_sign = cur_clef.get(st_num, "G" if p_idx == 0 and st_num == "1" else "F")
                is_extreme = (active_sign == "F" and max(pitches) >= 74 and min(pitches) >= 67) or (
                    active_sign == "G" and min(pitches) <= 50 and max(pitches) <= 57
                )
                if is_extreme:
                    extreme_run[st_num].append(m_num)
                else:
                    if len(extreme_run[st_num]) >= 2 and ledger_pen < 12.0:
                        lo_b, hi_b = extreme_run[st_num][0], extreme_run[st_num][-1]
                        issues.append(
                            StaticQaIssue(
                                id=f"qa-ledger-{p_idx}-{st_num}-{lo_b}",
                                measure=lo_b,
                                severity="warning",
                                code="EXTREME_LEDGER_LINES",
                                message=(
                                    f"Measures {lo_b}–{hi_b} stay on 5+ ledger lines in "
                                    f"{'bass' if active_sign == 'F' else 'treble'} clef."
                                ),
                                suggestion="Use a phrase-level clef change to improve sight-reading clarity.",
                            )
                        )
                        ledger_pen += 4.0
                    extreme_run[st_num] = []

        # Flush any trailing extreme ledger-line run at end of piece
        for st_num, run_bars in extreme_run.items():
            if len(run_bars) >= 2 and ledger_pen < 12.0:
                active_sign = cur_clef.get(st_num, "F")
                issues.append(
                    StaticQaIssue(
                        id=f"qa-ledger-{p_idx}-{st_num}-{run_bars[0]}",
                        measure=run_bars[0],
                        severity="warning",
                        code="EXTREME_LEDGER_LINES",
                        message=(
                            f"Measures {run_bars[0]}–{run_bars[-1]} stay on 5+ ledger lines in "
                            f"{'bass' if active_sign == 'F' else 'treble'} clef."
                        ),
                        suggestion="Use a phrase-level clef change to improve sight-reading clarity.",
                    )
                )
                ledger_pen += 4.0

    penalty = mid_tie_pen + whiplash_pen + ledger_pen + pedal_pen
    return penalty, issues


def parse_score_bytes(raw_bytes: bytes, filename: str = "score.musicxml") -> ParsedScore:
    lower = filename.lower()
    raw_pedal_events: list[tuple[int, float, int, float]] = []
    raw_tempo_bpm: float | None = None
    readability_audit: tuple[float, list[StaticQaIssue]] | None = None
    if lower.endswith((".mid", ".midi")):
        s = converter.parseData(raw_bytes, format="midi")
    elif lower.endswith(".krn"):
        s = converter.parseData(raw_bytes.decode("utf-8", errors="replace"), format="humdrum")
    else:
        xml_bytes = _extract_musicxml_bytes(raw_bytes, filename)
        raw_pedal_events = _extract_raw_xml_pedal_events(xml_bytes)
        raw_tempo_bpm = _extract_raw_xml_tempo(xml_bytes)
        readability_audit = _audit_musicxml_readability(xml_bytes)
        s = converter.parseData(xml_bytes.decode("utf-8", errors="replace"), format="musicxml")
    return parse_music21_score(
        s,
        fallback_title=Path(filename).stem,
        raw_pedal_events=raw_pedal_events,
        raw_tempo_bpm=raw_tempo_bpm,
        readability_audit=readability_audit,
    )


def parse_music21_score(
    s: stream.Stream,
    fallback_title: str = "Untitled Piece",
    raw_pedal_events: list[tuple[int, float, int, float]] | None = None,
    raw_tempo_bpm: float | None = None,
    readability_audit: tuple[float, list[StaticQaIssue]] | None = None,
) -> ParsedScore:
    meta_title = None
    if s.metadata:
        meta_title = s.metadata.title or s.metadata.movementName
    title = meta_title or fallback_title or "Untitled Piece"
    composer = (
        (s.metadata.composer if s.metadata and s.metadata.composer else None)
        or "Unknown Composer"
    )

    parts = list(s.parts) if hasattr(s, "parts") and len(s.parts) > 0 else [s]

    # Tempo extraction (prefer explicit MetronomeMark, fall back to MusicXML <sound tempo>)
    tempo_bpm = raw_tempo_bpm if raw_tempo_bpm is not None else 96.0
    for mm in s.recurse().getElementsByClass(tempo.MetronomeMark):
        if mm.number:
            tempo_bpm = float(mm.number)
            break

    # Key & Time Signature extraction (preserve explicit Key mode like D minor / A minor!)
    key_sig = "C major"
    for ks in s.recurse().getElementsByClass(key.KeySignature):
        try:
            if isinstance(ks, key.Key):
                k_obj = ks
            else:
                k_obj = ks.asKey()
                # If raw <fifths> lacks <mode>, disambiguate relative major/minor via Krumhansl analysis
                try:
                    k_est = s.analyze("key")
                    if getattr(k_est, "sharps", None) == ks.sharps:
                        k_obj = k_est
                except Exception:
                    pass
            key_sig = f"{k_obj.tonic.name.replace('-', 'b')} {k_obj.mode}"
            break
        except Exception:
            pass
    else:
        try:
            k_est = s.analyze("key")
            key_sig = f"{k_est.tonic.name.replace('-', 'b')} {k_est.mode}"
        except Exception:
            pass

    time_sig = "4/4"
    expected_quarters_default = 4.0
    for ts in s.recurse().getElementsByClass(meter.TimeSignature):
        time_sig = ts.ratioString
        expected_quarters_default = float(ts.barDuration.quarterLength)
        break

    # Extract dynamics and crescendo/diminuendo hairpins
    score_dynamics: list[ScoreDynamic] = []
    for d in s.recurse().getElementsByClass(dynamics.Dynamic):
        off = _safe_offset_in_hierarchy(d, s)
        if off is None:
            continue
        m_num = int(d.measureNumber or 1)
        try:
            d_beat = float(d.beat or 1.0)
        except Exception:
            d_beat = 1.0
        score_dynamics.append(
            ScoreDynamic(
                measure=m_num,
                beat=d_beat,
                offset_quarters=off,
                marking=str(d.value).strip().lower(),
            )
        )

    for wedge in s.recurse().getElementsByClass(dynamics.DynamicWedge):
        first_el = wedge.getFirst()
        last_el = wedge.getLast()
        if first_el is None or last_el is None:
            continue
        start_off = _safe_offset_in_hierarchy(first_el, s)
        last_off = _safe_offset_in_hierarchy(last_el, s)
        if start_off is None or last_off is None:
            continue
        end_off = last_off + float(last_el.quarterLength or 0.0)
        start_m = int(first_el.measureNumber or 1)
        end_m = int(last_el.measureNumber or start_m)
        label = "cresc." if isinstance(wedge, dynamics.Crescendo) else "dim."
        try:
            w_beat = float(first_el.beat or 1.0)
        except Exception:
            w_beat = 1.0
        score_dynamics.append(
            ScoreDynamic(
                measure=start_m,
                beat=w_beat,
                offset_quarters=start_off,
                marking=label,
                end_measure=end_m,
                end_offset_quarters=end_off,
            )
        )

    score_dynamics.sort(key=lambda x: x.offset_quarters)

    # Extract explicit TextExpression pedal marks (Ped./*); XML <pedal> events resolve after measure_bounds
    pedal_marks: list[ScorePedalMark] = []
    try:
        from music21 import expressions as m21_expr

        ped_starts: list[tuple[int, float]] = []
        for expr in s.recurse().getElementsByClass(m21_expr.TextExpression):
            txt = (expr.content or "").strip().lower()
            off = _safe_offset_in_hierarchy(expr, s)
            if off is None:
                continue
            m_num = int(expr.measureNumber or 1)
            if "ped" in txt:
                ped_starts.append((m_num, off))
            elif "*" in txt and ped_starts:
                sm, soff = ped_starts.pop(0)
                pedal_marks.append(
                    ScorePedalMark(
                        measure_start=sm,
                        measure_end=max(sm, m_num),
                        offset_start_quarters=soff,
                        offset_end_quarters=max(soff + 1.0, off),
                    )
                )
        for sm, soff in ped_starts:
            pedal_marks.append(
                ScorePedalMark(
                    measure_start=sm,
                    measure_end=sm,
                    offset_start_quarters=soff,
                    offset_end_quarters=soff + expected_quarters_default,
                )
            )
    except Exception:
        pass

    # Slur membership lookup
    slurred_ids: set[int] = set()
    for sl in s.recurse().getElementsByClass(spanner.Slur):
        for el in sl.getSpannedElements():
            slurred_ids.add(id(el))

    # Extract notes across parts / PartStaffs
    raw_notes: list[ScoreNote] = []
    measure_bounds: dict[int, tuple[float, float, str, float]] = {}
    measure_actual_dur: dict[int, float] = defaultdict(float)

    for p_idx, part in enumerate(parts):
        # Detect staff number or BassClef for multi-staff piano MusicXML
        part_id_str = str(getattr(part, "id", "") or "").lower()
        is_part_staff_2 = isinstance(part, stream.PartStaff) and (
            "2" in part_id_str or p_idx >= 1
        )
        first_clef = part.recurse().getElementsByClass("BassClef")
        default_hand: str = "left" if (is_part_staff_2 or p_idx >= 1 or (len(parts) > 1 and len(first_clef) > 0 and p_idx > 0)) else "right"
        measures_in_part = list(part.getElementsByClass(stream.Measure))
        if not measures_in_part:
            measures_in_part = list(part.makeMeasures().getElementsByClass(stream.Measure))
        for m in measures_in_part:
            m_num = int(m.number) if m.number is not None else 1
            if m_num < 0:
                m_num = 0
            m_start = _safe_offset_in_hierarchy(m, s)
            if m_start is None:
                m_start = float(getattr(m, "offset", 0.0) or 0.0)
            m_ts = m.timeSignature or m.getContextByClass(meter.TimeSignature)
            exp_q = float(m_ts.barDuration.quarterLength) if m_ts else expected_quarters_default
            ts_str = m_ts.ratioString if m_ts else time_sig
            m_len = float(m.highestTime or exp_q)
            if m_num not in measure_bounds:
                measure_bounds[m_num] = (m_start, m_start + max(m_len, exp_q), ts_str, exp_q)
            measure_actual_dur[m_num] = max(measure_actual_dur[m_num], m_len)

            for el in m.recurse().notes:
                el_off = _safe_offset_in_hierarchy(el, s)
                if el_off is None:
                    el_off = m_start + float(getattr(el, "offset", 0.0) or 0.0)
                try:
                    el_beat = float(el.beat or 1.0)
                except Exception:
                    el_beat = 1.0
                is_grace = bool(getattr(el.duration, "isGrace", False))
                el_dur = 0.08 if is_grace else max(0.0625, float(el.quarterLength or 0.125))
                arts: list[str] = []
                if is_grace:
                    arts.append("grace")
                for a in el.articulations:
                    if isinstance(a, (m21_art.Staccato, m21_art.Staccatissimo)):
                        arts.append("staccato")
                    elif isinstance(a, m21_art.Tenuto):
                        arts.append("tenuto")
                    elif isinstance(a, (m21_art.Accent, m21_art.StrongAccent)):
                        arts.append("accent")
                if id(el) in slurred_ids:
                    arts.append("legato")

                el_staff = getattr(el, "staff", None)
                sub_items = (
                    [(n_sub.pitch, getattr(n_sub, "tie", None) or getattr(el, "tie", None)) for n_sub in el.notes]
                    if isinstance(el, chord.Chord)
                    else [(el.pitch, getattr(el, "tie", None))]
                )
                for p, tie_obj in sub_items:
                    if el_staff in (1, "1"):
                        inferred_hand = "right"
                    elif el_staff in (2, "2"):
                        inferred_hand = "left"
                    elif len(parts) > 1:
                        inferred_hand = default_hand
                    else:
                        inferred_hand = "right" if p.midi >= 60 else "left"
                    hand_val = "right" if inferred_hand == "right" else "left"
                    tie_type = getattr(tie_obj, "type", None) if tie_obj is not None else None
                    if tie_type in ("continue", "stop"):
                        # Extend the immediately preceding sounding note of the same hand+pitch instead of re-striking
                        matched_prev = None
                        for prev_n in reversed(raw_notes):
                            if prev_n.hand == hand_val and prev_n.midi == int(p.midi):
                                if abs((prev_n.offset_quarters + prev_n.duration_quarters) - el_off) <= 0.35:
                                    matched_prev = prev_n
                                    break
                        if matched_prev is not None:
                            matched_prev.duration_quarters = max(
                                matched_prev.duration_quarters,
                                (el_off - matched_prev.offset_quarters) + el_dur,
                            )
                            continue
                    raw_notes.append(
                        ScoreNote(
                            index=0,
                            midi=int(p.midi),
                            measure=m_num,
                            beat=el_beat,
                            offset_quarters=el_off,
                            duration_quarters=el_dur,
                            hand=hand_val,
                            articulations=list(arts),
                        )
                    )

    # Resolve raw XML <pedal> events using true measure start offsets (pickup-bar safe & beat-accurate!)
    if raw_pedal_events:
        for sm, sq, em, eq in raw_pedal_events:
            sm_start = measure_bounds[sm][0] if sm in measure_bounds else (sm - 1) * expected_quarters_default
            em_start = measure_bounds[em][0] if em in measure_bounds else (em - 1) * expected_quarters_default
            off_start = sm_start + sq
            off_end = em_start + eq
            if off_end <= off_start + 0.05:
                em_bound_end = measure_bounds[em][1] if em in measure_bounds else em_start + expected_quarters_default
                off_end = max(off_start + 0.5, em_bound_end)
            pedal_marks.append(
                ScorePedalMark(
                    measure_start=sm,
                    measure_end=max(sm, em),
                    offset_start_quarters=off_start,
                    offset_end_quarters=off_end,
                )
            )
    pedal_marks.sort(key=lambda pm: (pm.offset_start_quarters, pm.offset_end_quarters))

    raw_notes.sort(key=lambda n: (n.offset_quarters, -n.midi, -n.duration_quarters))
    # Deduplicate simultaneous unison voices (same hand + pitch + onset) keeping the longest duration
    deduped_notes: list[ScoreNote] = []
    seen_unison: set[tuple[str, int, int]] = set()
    for n in raw_notes:
        ukey = (n.hand, n.midi, round(n.offset_quarters * 20))
        if ukey in seen_unison:
            continue
        seen_unison.add(ukey)
        deduped_notes.append(n)
    raw_notes = deduped_notes
    for i, n in enumerate(raw_notes):
        n.index = i

    # Melody skyline tagging: in two-hand piano scores, restrict melody skyline to right-hand notes
    # so off-beat left-hand accompaniment arpeggios are never promoted above the singing melody!
    has_rh_notes = any(n.hand == "right" for n in raw_notes)
    onset_buckets: dict[int, list[ScoreNote]] = defaultdict(list)
    for n in raw_notes:
        if has_rh_notes and n.hand != "right":
            continue
        if "grace" in n.articulations:
            continue
        bucket = round(n.offset_quarters * 20)
        onset_buckets[bucket].append(n)
    for bucket_notes in onset_buckets.values():
        top = max(bucket_notes, key=lambda x: x.midi)
        top.is_melody = True

    # Assign expected dynamic to each note
    level_dynamics = [d for d in score_dynamics if d.marking in DYNAMIC_TARGET_NORM]
    for n in raw_notes:
        active_mark = None
        for d in level_dynamics:
            if d.offset_quarters <= n.offset_quarters + 1e-4:
                active_mark = d.marking
            else:
                break
        n.expected_dynamic = active_mark
        n.expected_velocity_norm = DYNAMIC_TARGET_NORM.get(active_mark or "mf", 0.58)

    # Build measure summaries with harmonic change detection
    all_measure_nums = sorted(measure_bounds.keys()) or [1]
    notes_by_measure: dict[int, list[ScoreNote]] = defaultdict(list)
    for n in raw_notes:
        notes_by_measure[n.measure].append(n)

    def _infer_harmony_label(bar_notes: list[ScoreNote], k_sig: str) -> str:
        if not bar_notes:
            return ""
        import re as _re

        norm_k = k_sig.strip().lower()
        use_flats = "#" not in norm_k and (
            bool(_re.match(r"^[a-g]b\b", norm_k))
            or "-" in norm_k
            or norm_k in ("f major", "d minor", "g minor", "c minor", "f minor")
        )
        names = (
            ["C", "Db", "D", "Eb", "E", "F", "Gb", "G", "Ab", "A", "Bb", "B"]
            if use_flats
            else ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"]
        )
        # Weight pitch classes by duration, favoring bass/LH notes as root candidates
        pc_weights: dict[int, float] = defaultdict(float)
        lh_notes = [n for n in bar_notes if n.hand == "left"]
        bass_note = min(lh_notes or bar_notes, key=lambda n: (n.beat, n.midi))
        bass_pc = bass_note.midi % 12
        for n in bar_notes:
            w = max(0.25, n.duration_quarters) * (1.6 if n.hand == "left" else 1.0)
            pc_weights[n.midi % 12] += w

        # (suffix, chord_intervals, required_color_intervals, bonus_when_complete)
        templates: list[tuple[str, set[int], set[int], float]] = [
            ("", {0, 4, 7}, set(), 0.04),
            ("m", {0, 3, 7}, set(), 0.04),
            ("7", {0, 4, 7, 10}, {10}, 0.14),
            ("maj7", {0, 4, 7, 11}, {11}, 0.14),
            ("m7", {0, 3, 7, 10}, {10}, 0.14),
            ("add9", {0, 2, 4, 7}, {2}, 0.12),
            ("sus4", {0, 5, 7}, {5}, -0.04),
            ("dim", {0, 3, 6}, {6}, -0.06),
        ]
        present = set(pc_weights.keys())
        total_w = sum(pc_weights.values()) or 1.0
        best_label = names[bass_pc]
        best_score = -999.0
        for root_pc in range(12):
            for suffix, ivs, req_ivs, bonus in templates:
                # Never assign a 7th/9th/sus/dim label unless its defining color tone is actually in the bar
                req_pcs = {(root_pc + iv) % 12 for iv in req_ivs}
                if req_pcs and not req_pcs.issubset(present):
                    continue
                chord_pcs = {(root_pc + iv) % 12 for iv in ivs}
                matched_w = sum(pc_weights.get(pc, 0.0) for pc in chord_pcs)
                coverage = len(chord_pcs & present) / len(chord_pcs)
                root_bonus = 0.28 if root_pc == bass_pc else 0.0
                eff_bonus = bonus if coverage >= 0.99 else 0.0
                score_val = (matched_w / total_w) + 0.45 * coverage + root_bonus + eff_bonus
                if score_val > best_score:
                    best_score = score_val
                    slash = (
                        f"/{names[bass_pc]}"
                        if root_pc != bass_pc and bass_pc in chord_pcs and len(present) >= 3
                        else ""
                    )
                    best_label = f"{names[root_pc]}{suffix}{slash}"
        return best_label

    measures: list[ScoreMeasure] = []
    prev_pcs: set[int] = set()
    for m_num in all_measure_nums:
        start_q, end_q, ts_str, exp_q = measure_bounds[m_num]
        m_notes = notes_by_measure.get(m_num, [])
        pcs = sorted({n.midi % 12 for n in m_notes})
        pc_set = set(pcs)
        # Detect harmonic change via Jaccard distance of pitch-class sets
        if not prev_pcs or not pc_set:
            is_change = False
        else:
            union = len(prev_pcs | pc_set)
            overlap = len(prev_pcs & pc_set) / union if union else 1.0
            is_change = overlap < 0.55
        prev_pcs = pc_set

        exp_dyn = next((n.expected_dynamic for n in m_notes if n.expected_dynamic), None)
        ped_exp = any(pm.measure_start <= m_num <= pm.measure_end for pm in pedal_marks)
        measures.append(
            ScoreMeasure(
                measure=m_num,
                start_quarters=start_q,
                end_quarters=end_q,
                time_signature=ts_str,
                expected_quarters=exp_q,
                actual_quarters=measure_actual_dur.get(m_num, exp_q),
                harmony_pitch_classes=pcs,
                harmony_label=_infer_harmony_label(m_notes, key_sig),
                is_harmony_change=is_change,
                expected_dynamic=exp_dyn,
                pedal_expected=ped_exp,
            )
        )

    qa_score, qa_issues = run_static_qa(
        raw_notes,
        measures,
        score_dynamics,
        pedal_marks,
        readability_audit=readability_audit,
    )
    contour_hash = _compute_pitch_contour_hash(raw_notes)

    return ParsedScore(
        title=title,
        composer=composer,
        key_signature=key_sig,
        time_signature=time_sig,
        tempo_bpm=tempo_bpm,
        measure_count=len(measures),
        notes=raw_notes,
        measures=measures,
        dynamics=score_dynamics,
        pedal_marks=pedal_marks,
        pitch_contour_hash=contour_hash,
        qa_score=qa_score,
        qa_issues=qa_issues,
    )


def run_static_qa(
    notes: list[ScoreNote],
    measures: list[ScoreMeasure],
    score_dynamics: list[ScoreDynamic],
    pedal_marks: list[ScorePedalMark],
    readability_audit: tuple[float, list[StaticQaIssue]] | None = None,
) -> tuple[float, list[StaticQaIssue]]:
    """Deterministic music-theory, engraving completeness, and human-readability audit."""
    issues: list[StaticQaIssue] = []
    penalty = 0.0
    if readability_audit is not None:
        r_pen, r_issues = readability_audit
        penalty += r_pen
        issues.extend(r_issues)

    # 1. Measure duration vs time signature check (skip pickup m.1 or final cadence m.last if shorter)
    for idx, m in enumerate(measures):
        diff = m.actual_quarters - m.expected_quarters
        is_edge = idx == 0 or idx == len(measures) - 1
        if diff > 0.25 or (diff < -0.25 and not is_edge):
            issues.append(
                StaticQaIssue(
                    id=f"qa-dur-{m.measure}",
                    measure=m.measure,
                    severity="critical" if abs(diff) >= 1.0 else "warning",
                    code="MEASURE_DURATION_MISMATCH",
                    message=(
                        f"Measure {m.measure} contains {m.actual_quarters:.2f} beats, "
                        f"but time signature {m.time_signature} expects {m.expected_quarters:.2f}."
                    ),
                    suggestion="Check for missing rests or an extra beat in this measure.",
                )
            )
            penalty += 12.0 if abs(diff) >= 1.0 else 6.0

    # 2. Piano range check (MIDI 21 A0 .. 108 C8)
    for n in notes:
        if n.midi < 21 or n.midi > 108:
            issues.append(
                StaticQaIssue(
                    id=f"qa-range-{n.index}",
                    measure=n.measure,
                    severity="critical",
                    code="OUT_OF_PIANO_RANGE",
                    message=f"Note MIDI {n.midi} in measure {n.measure} lies outside 88-key piano range.",
                    suggestion="Verify clef assignment or octave transposition (8va/8vb).",
                )
            )
            penalty += 10.0

    # 3. Impossible single-hand chord span (> 14 semitones simultaneously)
    by_hand_onset: dict[tuple[str, int], list[ScoreNote]] = defaultdict(list)
    for n in notes:
        by_hand_onset[(n.hand, round(n.offset_quarters * 16))].append(n)
    flagged_stretch_measures: set[tuple[str, int]] = set()
    for (hand, _bucket), group in by_hand_onset.items():
        if len(group) < 2:
            continue
        span = max(x.midi for x in group) - min(x.midi for x in group)
        m_num = group[0].measure
        if span > 15 and (hand, m_num) not in flagged_stretch_measures:
            flagged_stretch_measures.add((hand, m_num))
            issues.append(
                StaticQaIssue(
                    id=f"qa-span-{hand}-{m_num}",
                    measure=m_num,
                    severity="warning",
                    code="IMPOSSIBLE_HAND_STRETCH",
                    message=f"{hand.title()} hand simultaneous span of {span} semitones in measure {m_num}.",
                    suggestion="Likely an OMR octave misread or a chord that should be split across staves/rolled.",
                )
            )
            penalty += 5.0

    # 4. Expressive annotation completeness
    if len(measures) >= 4 and len(score_dynamics) == 0:
        issues.append(
            StaticQaIssue(
                id="qa-no-dynamics",
                measure=1,
                severity="info",
                code="MISSING_DYNAMICS",
                message="This score has no dynamic markings (p, mf, f, cresc.).",
                suggestion="Use Audio-Assisted Refinement or the Sheet Studio to add reference dynamics.",
            )
        )
        penalty += 6.0

    if len(measures) >= 4 and len(pedal_marks) == 0:
        issues.append(
            StaticQaIssue(
                id="qa-no-pedal",
                measure=1,
                severity="info",
                code="MISSING_PEDAL_MARKINGS",
                message="No sustain pedal markings (Ped. / *) were found in this edition.",
                suggestion="Generate an AI Suggested Pedaling overlay from a reference recording.",
            )
        )
        penalty += 4.0

    qa_score = round(max(0.0, min(100.0, 100.0 - penalty)), 1)
    return qa_score, issues
