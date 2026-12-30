from __future__ import annotations

import re
from typing import Any

from music21 import (
    articulations as m21_art,
)
from music21 import (
    chord,
    clef,
    dynamics,
    expressions,
    key,
    metadata,
    meter,
    note,
    pitch,
    stream,
    tempo,
)
from music21.musicxml import m21ToXml

from .score_parser import parse_score_bytes
from .score_refiner import judge_sheet_quality


def _normalize_m21_pitch_str(raw: str) -> str:
    """Convert standard pitch names like 'Bb4', 'Db5', 'F#4' to music21 pitch syntax ('B-4', 'D-5', 'F#4')."""
    s = raw.strip()
    m = re.match(r"^([A-Ga-g])([#b-])?(-?\d)$", s)
    if not m:
        return s
    letter = m.group(1).upper()
    acc = m.group(2) or ""
    octv = m.group(3)
    if acc == "b":
        acc = "-"
    return f"{letter}{acc}{octv}"


def _parse_key_signature(raw_key: str) -> key.Key:
    """Parse key signatures like 'Bb minor', 'C# minor', 'Db major', 'G major', 'F' cleanly."""
    s = (raw_key or "C major").strip()
    m = re.match(r"^([A-Ga-g])([#b-])?\s*(minor|min|m|major|maj)?$", s, flags=re.IGNORECASE)
    if not m:
        return key.Key("C")
    letter = m.group(1)
    acc = m.group(2) or ""
    mode_raw = (m.group(3) or "").lower()
    if acc == "b":
        acc = "-"
    if mode_raw in ("minor", "min", "m") or (not mode_raw and letter.islower()):
        tonic = f"{letter.lower()}{acc}"
        return key.Key(tonic, "minor")
    tonic = f"{letter.upper()}{acc}"
    return key.Key(tonic, "major")


def _parse_event_spec(ev: Any) -> tuple[list[str] | None, float, list[str]]:
    """
    Parse either:
      - compact string: 'Bb4:1.5', 'Db5+F5:1', 'R:0.5', 'F5:0.5:stacc'
      - object dict: {'p': 'Bb4' | ['Db5','F5'] | 'rest', 'q': 1.5, 'art': 'staccato'}
    Returns (pitches_or_None_for_rest, quarterLength, articulations).
    """
    if isinstance(ev, str):
        parts = [p.strip() for p in ev.strip().split(":") if p.strip()]
        if not parts:
            return None, 1.0, []
        p_raw = parts[0]
        try:
            q_len = float(parts[1]) if len(parts) >= 2 else 1.0
        except ValueError:
            q_len = 1.0
        arts = [parts[2].lower()] if len(parts) >= 3 else []
        if p_raw.upper() in ("R", "REST", "-"):
            return None, max(0.125, min(8.0, q_len)), arts
        pitches = [_normalize_m21_pitch_str(tok) for tok in p_raw.split("+") if tok.strip()]
        return (pitches or None), max(0.125, min(8.0, q_len)), arts

    if isinstance(ev, dict):
        p_val = ev.get("p") if "p" in ev else ev.get("pitch", ev.get("pitches"))
        q_raw = ev.get("q") if "q" in ev else ev.get("dur", ev.get("duration", 1.0))
        try:
            q_len = float(q_raw)
        except (TypeError, ValueError):
            q_len = 1.0
        q_len = max(0.125, min(8.0, q_len))
        art_raw = ev.get("art") or ev.get("articulation") or ""
        arts = [str(art_raw).lower()] if art_raw else []
        if p_val is None:
            return None, q_len, arts
        if isinstance(p_val, str):
            if p_val.strip().upper() in ("R", "REST", "-", ""):
                return None, q_len, arts
            pitches = [_normalize_m21_pitch_str(tok) for tok in p_val.split("+") if tok.strip()]
            return (pitches or None), q_len, arts
        if isinstance(p_val, list):
            pitches = [
                _normalize_m21_pitch_str(str(x))
                for x in p_val
                if str(x).strip() and str(x).strip().upper() not in ("R", "REST")
            ]
            return (pitches or None), q_len, arts
    return None, 1.0, []


def _make_m21_element(pitches_list: list[str] | None, q_len: float, arts: list[str]):
    # Quantize duration to clean music21/MusicXML representable values (including tuplets/dotted)
    q = round(q_len * 24) / 24.0
    if q <= 0:
        q = 0.25
    if not pitches_list:
        return note.Rest(quarterLength=q)

    valid_pitches: list[pitch.Pitch] = []
    for p_str in pitches_list:
        try:
            p_obj = pitch.Pitch(p_str)
            if 21 <= p_obj.midi <= 108:
                valid_pitches.append(p_obj)
        except Exception:
            continue
    if not valid_pitches:
        return note.Rest(quarterLength=q)

    el = note.Note(valid_pitches[0], quarterLength=q) if len(valid_pitches) == 1 else chord.Chord(valid_pitches, quarterLength=q)
    for a in arts:
        if "stacc" in a:
            el.articulations.append(m21_art.Staccato())
        elif "ten" in a:
            el.articulations.append(m21_art.Tenuto())
        elif "acc" in a:
            el.articulations.append(m21_art.Accent())
    return el


def _fill_measure_voice(m_obj: stream.Measure, events: list[Any], bar_q: float) -> None:
    """Populate a measure with events, trimming overflow and padding any remainder cleanly to bar_q."""
    used = 0.0
    eps = 1e-3
    for raw_ev in events or []:
        if used >= bar_q - eps:
            break
        pitches_list, q_len, arts = _parse_event_spec(raw_ev)
        remaining = bar_q - used
        eff_q = min(q_len, remaining)
        if eff_q < 0.125 - eps:
            break
        m_obj.append(_make_m21_element(pitches_list, eff_q, arts))
        used += eff_q

    rem = bar_q - used
    if rem >= 0.125:
        m_obj.append(note.Rest(quarterLength=round(rem * 24) / 24.0))


def compose_musicxml_from_spec(
    *,
    title: str,
    composer: str = "Musix AI Studio",
    key_signature: str = "C major",
    time_signature: str = "4/4",
    tempo_bpm: float = 84.0,
    measures: list[dict[str, Any]],
) -> tuple[bytes, dict[str, Any], dict[str, Any]]:
    """
    Compile structured grand-staff piano measures into clean, OSMD-safe canonical MusicXML,
    returning (xml_bytes, parsed_summary, quality_report).
    """
    if not measures:
        raise ValueError("Provide at least 1 measure to generate a piano score.")
    bounded_measures = measures[:64]

    sc = stream.Score()
    sc.metadata = metadata.Metadata()
    sc.metadata.title = (title or "Untitled Piano Piece").strip()[:160]
    sc.metadata.composer = (composer or "Musix AI Studio").strip()[:160]

    rh = stream.Part(id="RH")
    lh = stream.Part(id="LH")
    rh.append(clef.TrebleClef())
    lh.append(clef.BassClef())

    k_obj = _parse_key_signature(key_signature)
    ts_str = (time_signature or "4/4").strip()
    try:
        ts_obj = meter.TimeSignature(ts_str)
    except Exception:
        ts_obj = meter.TimeSignature("4/4")
        ts_str = "4/4"
    bar_q = float(ts_obj.barDuration.quarterLength)
    bpm = max(36.0, min(220.0, float(tempo_bpm or 84.0)))

    valid_dyn_levels = {"ppp", "pp", "p", "mp", "mf", "f", "ff", "fff", "sfz", "fp"}

    for idx, m_spec in enumerate(bounded_measures):
        m_num = idx + 1
        m_rh = stream.Measure(number=m_num)
        m_lh = stream.Measure(number=m_num)

        if idx == 0:
            m_rh.append(key.Key(k_obj.tonic.name, k_obj.mode))
            m_lh.append(key.Key(k_obj.tonic.name, k_obj.mode))
            m_rh.append(meter.TimeSignature(ts_str))
            m_lh.append(meter.TimeSignature(ts_str))
            m_rh.append(tempo.MetronomeMark(number=round(bpm)))

        dyn_raw = str(m_spec.get("dynamic") or "").strip().lower()
        if dyn_raw in valid_dyn_levels:
            m_rh.append(dynamics.Dynamic(dyn_raw))
        elif dyn_raw in ("cresc.", "cresc", "dim.", "dim"):
            m_rh.append(expressions.TextExpression("cresc." if "cresc" in dyn_raw else "dim."))

        expr_raw = str(m_spec.get("expression") or "").strip()[:48]
        if expr_raw:
            m_rh.append(expressions.TextExpression(expr_raw))

        rh_events = m_spec.get("rh") if isinstance(m_spec.get("rh"), list) else []
        lh_events = m_spec.get("lh") if isinstance(m_spec.get("lh"), list) else []

        _fill_measure_voice(m_rh, rh_events, bar_q)
        _fill_measure_voice(m_lh, lh_events, bar_q)

        ped = m_spec.get("pedal")
        if ped:
            ped_on = expressions.TextExpression("Ped.")
            ped_on.placement = "below"
            ped_off = expressions.TextExpression("*")
            ped_off.placement = "below"
            m_lh.insert(0.0, ped_on)
            m_lh.insert(max(0.5, bar_q - 0.5), ped_off)

        rh.append(m_rh)
        lh.append(m_lh)

    sc.insert(0, rh)
    sc.insert(0, lh)
    from music21 import layout

    sc.insert(0, layout.StaffGroup([rh, lh], name="Piano", abbreviation="Pno.", symbol="brace", barTogether=True))

    xml_bytes = m21ToXml.GeneralObjectExporter(sc).parse()
    parsed = parse_score_bytes(xml_bytes, f"{sc.metadata.title}.musicxml")
    quality = judge_sheet_quality(parsed)
    summary = {
        "title": parsed.title,
        "composer": parsed.composer,
        "measureCount": parsed.measure_count,
        "noteCount": len(parsed.notes),
        "keySignature": parsed.key_signature,
        "timeSignature": parsed.time_signature,
        "tempoBpm": round(parsed.tempo_bpm, 1),
        "qaScore": parsed.qa_score,
        "qaIssues": [i.to_dict() for i in parsed.qa_issues[:8]],
    }
    return xml_bytes, summary, quality


def build_chopin_nocturne_op9_no1_study_musicxml() -> bytes:
    """
    Proper 24-measure concert-length Chopin Nocturne Op. 9 No. 1 in Bb Minor (6/4 Larghetto, A-B-A').
    Tests 5-flat key signature, 6/4 compound meter, ornamental cantabile arabesques, wide Nocturne
    LH broken-chord accompaniments, Db major lyrical B section, dynamic arcs, and syncopated pedaling.
    """
    measures: list[dict[str, Any]] = [
        # --- Section A: Bb Minor Cantabile Theme (m.1-8) ---
        {
            "dynamic": "p",
            "expression": "Larghetto, espressivo",
            "pedal": True,
            "rh": ["Bb4:1", "F5:2", "F5:1", "Gb5:1", "F5:1"],
            "lh": ["Bb1:1", "F2:1", "Bb2:1", "Db3:1", "F3:1", "Db3:1"],
        },
        {
            "pedal": True,
            "rh": ["Eb5:1", "F5:0.5", "Eb5:0.5", "D5:0.5", "Eb5:0.5", "Gb5:1", "F5:1", "Db5:1"],
            "lh": ["Bb1:1", "F2:1", "Bb2:1", "Db3:1", "F3:1", "Db3:1"],
        },
        {
            "dynamic": "mp",
            "pedal": True,
            "rh": ["C5:1.5", "Db5:0.5", "Eb5:1", "F5:0.5", "Gb5:0.5", "F5:0.5", "Eb5:0.5", "Db5:0.5", "C5:0.5"],
            "lh": ["F1:1", "C2:1", "F2:1", "A2:1", "Eb3:1", "C3:1"],
        },
        {
            "dynamic": "p",
            "pedal": True,
            "rh": ["Db5:2", "Bb4:1", "R:1", "Bb4:1", "C5:1"],
            "lh": ["Bb1:1", "F2:1", "Bb2:1", "Db3:1", "F3:1", "Bb2:1"],
        },
        {
            "dynamic": "mf",
            "expression": "con anima",
            "pedal": True,
            "rh": ["Db5:1", "Bb5:2", "A5:0.5", "Bb5:0.5", "C6:0.5", "Bb5:0.5", "Ab5:0.5", "Gb5:0.5"],
            "lh": ["Eb2:1", "Bb2:1", "Eb3:1", "Gb3:1", "Bb3:1", "Gb3:1"],
        },
        {
            "pedal": True,
            "rh": ["F5:1.5", "Gb5:0.5", "F5:1", "Eb5:1", "Db5:1", "C5:1"],
            "lh": ["Bb1:1", "F2:1", "Bb2:1", "Db3:1", "F3:1", "Db3:1"],
        },
        {
            "dynamic": "cresc.",
            "pedal": True,
            "rh": ["Db5:1", "Eb5:1", "F5:1", "Gb5:1", "F5:1", "Eb5:1"],
            "lh": ["F1:1", "C2:1", "F2:1", "A2:1", "Eb3:1", "F3:1"],
        },
        {
            "dynamic": "p",
            "expression": "rit.",
            "pedal": True,
            "rh": ["Db5:2", "C5:1", "Bb4:3"],
            "lh": ["Bb1:1", "F2:1", "Bb2:1", "Db3:1", "F3:2"],
        },
        # --- Section B: Db Major Lyrical Cantabile (m.9-16) ---
        {
            "dynamic": "pp",
            "expression": "a tempo, dolce",
            "pedal": True,
            "rh": ["F4+Db5:2", "Ab4+F5:1", "Gb4+Eb5:2", "F4+Db5:1"],
            "lh": ["Db2:1", "Ab2:1", "Db3:1", "F3:1", "Ab3:1", "F3:1"],
        },
        {
            "pedal": True,
            "rh": ["Eb4+C5:2", "F4+Db5:1", "Gb4+Eb5:2", "Ab4+F5:1"],
            "lh": ["Ab1:1", "Eb2:1", "Ab2:1", "C3:1", "Gb3:1", "Eb3:1"],
        },
        {
            "dynamic": "mp",
            "pedal": True,
            "rh": ["Bb4+Gb5:2", "Ab4+F5:1", "Gb4+Eb5:1.5", "F4+Db5:0.5", "Eb4+C5:1"],
            "lh": ["Gb1:1", "Db2:1", "Gb2:1", "Bb2:1", "Db3:1", "Bb2:1"],
        },
        {
            "pedal": True,
            "rh": ["F4+Db5:3", "Eb4+C5:2", "Db4+Bb4:1"],
            "lh": ["Db2:1", "Ab2:1", "Db3:1", "F3:1", "Ab3:1", "Db3:1"],
        },
        {
            "dynamic": "mf",
            "expression": "appassionato",
            "pedal": True,
            "rh": ["Ab4+F5:1.5", "Bb4+Gb5:0.5", "C5+Ab5:1", "Db5+Bb5:1.5", "C5+Ab5:0.5", "Bb4+Gb5:1"],
            "lh": ["Gb1:1", "Db2:1", "Gb2:1", "Bb2:1", "Eb3:1", "Bb2:1"],
        },
        {
            "dynamic": "f",
            "pedal": True,
            "rh": ["Ab4+F5:1", "C5+Ab5:1", "F5+Db6:2", "Eb5+C6:1", "Db5+Bb5:1"],
            "lh": ["Db2:1", "Ab2:1", "Db3:1", "F3:1", "Ab3:1", "F3:1"],
        },
        {
            "dynamic": "dim.",
            "pedal": True,
            "rh": ["C5+Ab5:1.5", "Bb4+Gb5:0.5", "Ab4+F5:1", "Gb4+Eb5:1", "F4+Db5:1", "Eb4+C5:1"],
            "lh": ["Ab1:1", "Eb2:1", "Ab2:1", "C3:1", "Gb3:1", "Eb3:1"],
        },
        {
            "dynamic": "p",
            "expression": "smorzando",
            "pedal": True,
            "rh": ["F4+Db5:3", "R:1", "C5:1", "Eb5:1"],
            "lh": ["Db2:1", "Ab2:1", "Db3:1", "F2:1", "C3:1", "A3:1"],
        },
        # --- Section A': Return in Bb Minor with Ornamental Arabesque & Coda (m.17-24) ---
        {
            "dynamic": "p",
            "expression": "Tempo I, espressivo",
            "pedal": True,
            "rh": ["Bb4:1", "F5:1.5", "Gb5:0.5", "F5:0.5", "E5:0.5", "F5:0.5", "Gb5:0.5", "Ab5:0.5", "F5:0.5"],
            "lh": ["Bb1:1", "F2:1", "Bb2:1", "Db3:1", "F3:1", "Db3:1"],
        },
        {
            "pedal": True,
            "rh": ["Eb5:1", "Db5:0.5", "C5:0.5", "Db5:0.5", "Eb5:0.5", "Gb5:1", "F5:1", "Db5:1"],
            "lh": ["Eb2:1", "Bb2:1", "Eb3:1", "Gb3:1", "Bb3:1", "Gb3:1"],
        },
        {
            "dynamic": "mf",
            "pedal": True,
            "rh": ["C5:1", "F5:1", "A5:1", "C6:1", "Bb5:1", "A5:1"],
            "lh": ["F1:1", "C2:1", "F2:1", "A2:1", "Eb3:1", "C3:1"],
        },
        {
            "dynamic": "f",
            "pedal": True,
            "rh": ["Bb5:2", "Ab5:0.5", "Gb5:0.5", "F5:1", "Eb5:1", "Db5:1"],
            "lh": ["Bb1:1", "F2:1", "Bb2:1", "Db3:1", "F3:1", "Db3:1"],
        },
        {
            "dynamic": "mp",
            "pedal": True,
            "rh": ["C5:1", "Db5:1", "Eb5:1", "F5:1", "Eb5:1", "C5:1"],
            "lh": ["Eb2:1", "Bb2:1", "Gb3:1", "F1:1", "C2:1", "A2:1"],
        },
        {
            "dynamic": "p",
            "expression": "dim. e rit.",
            "pedal": True,
            "rh": ["Db5:2", "C5:1", "Bb4:2", "F4:1"],
            "lh": ["Bb1:1", "F2:1", "Bb2:1", "Db3:1", "F3:1", "Db3:1"],
        },
        {
            "dynamic": "pp",
            "pedal": True,
            "rh": ["Gb4:2", "F4:1", "Eb4:2", "F4:1"],
            "lh": ["Bb1:1", "Gb2:1", "Bb2:1", "Eb3:1", "F2:1", "C3:1"],
        },
        {
            "dynamic": "ppp",
            "expression": "morendo",
            "pedal": True,
            "rh": ["D4+F4+Bb4:6"],
            "lh": ["Bb1+F2+Bb2:6"],
        },
    ]
    xml_bytes, _, _ = compose_musicxml_from_spec(
        title="Nocturne in Bb Minor, Op. 9 No. 1 (Concert Study)",
        composer="F. Chopin (Musix Public-Domain Concert Edition)",
        key_signature="Bb minor",
        time_signature="6/4",
        tempo_bpm=108.0,
        measures=measures,
    )
    return xml_bytes
