from __future__ import annotations

from music21 import (
    articulations,
    chord,
    clef,
    dynamics,
    expressions,
    key,
    metadata,
    meter,
    note,
    spanner,
    stream,
    tempo,
)


def _stream_to_musicxml_bytes(s: stream.Score) -> bytes:
    from music21 import layout
    from music21.musicxml import m21ToXml

    # Ensure proper Piano Grand Staff curly brace & standard below-staff Ped./* placement
    parts = list(s.parts)
    if len(parts) == 2 and not list(s.recurse().getElementsByClass(layout.StaffGroup)):
        s.insert(0, layout.StaffGroup(parts, name="Piano", abbreviation="Pno.", symbol="brace", barTogether=True))
    for te in s.recurse().getElementsByClass(expressions.TextExpression):
        txt = (te.content or "").strip().lower()
        if "ped" in txt or txt == "*":
            te.placement = "below"

    exporter = m21ToXml.GeneralObjectExporter(s)
    return exporter.parse()


def build_lyric_etude_musicxml() -> bytes:
    """8-bar classical piano study with p -> cresc. -> f dynamics, Ped. marks, and harmony shifts."""
    sc = stream.Score()
    sc.metadata = metadata.Metadata()
    sc.metadata.title = "Lyric Etude in C Major"
    sc.metadata.composer = "Musix Conservatory Study"

    rh = stream.Part(id="RH")
    lh = stream.Part(id="LH")
    rh.append(clef.TrebleClef())
    lh.append(clef.BassClef())

    # 8 measures: C | G7 | Am | F | Dm | G7 | Em | C
    rh_measures = [
        (["E5", "G5", "C6", "G5"], "p", None),
        (["F5", "G5", "B5", "G5"], None, None),
        (["E5", "A5", "C6", "A5"], None, "cresc"),
        (["F5", "A5", "C6", "A5"], None, None),
        (["D5", "F5", "A5", "F5"], "f", None),
        (["D5", "G5", "B5", "G5"], None, None),
        (["E5", "G5", "B5", "G5"], "mp", None),
        (["E5", "G5", "C6", "C6"], "p", "staccato_last"),
    ]
    lh_chords = [
        (["C3", "G3"], True),
        (["G2", "F3"], True),
        (["A2", "E3"], True),
        (["F2", "C3"], True),
        (["D3", "A3"], True),
        (["G2", "D3"], True),
        (["E2", "B2"], True),
        (["C3", "G3"], False),
    ]

    cresc_notes: list[note.Note] = []

    for idx in range(8):
        m_rh = stream.Measure(number=idx + 1)
        m_lh = stream.Measure(number=idx + 1)
        if idx == 0:
            m_rh.append(key.Key("C"))
            m_lh.append(key.Key("C"))
            m_rh.append(meter.TimeSignature("4/4"))
            m_lh.append(meter.TimeSignature("4/4"))
            m_rh.append(tempo.MetronomeMark(number=92))

        pitches, dyn_mark, tag = rh_measures[idx]
        if dyn_mark:
            m_rh.append(dynamics.Dynamic(dyn_mark))

        for beat_idx, p_name in enumerate(pitches):
            n = note.Note(p_name, quarterLength=1.0)
            if tag == "staccato_last" and beat_idx == 3:
                n.articulations.append(articulations.Staccato())
            m_rh.append(n)
            if idx in (2, 3):
                cresc_notes.append(n)

        lh_pitches, has_ped = lh_chords[idx]
        if has_ped:
            m_lh.append(expressions.TextExpression("Ped."))
        c1 = chord.Chord(lh_pitches, quarterLength=2.0)
        c2 = chord.Chord(lh_pitches, quarterLength=2.0)
        m_lh.append(c1)
        m_lh.append(c2)
        if has_ped:
            m_lh.append(expressions.TextExpression("*"))

        rh.append(m_rh)
        lh.append(m_lh)

    if len(cresc_notes) >= 2:
        rh.insert(0, dynamics.Crescendo(cresc_notes))

    sc.insert(0, rh)
    sc.insert(0, lh)
    return _stream_to_musicxml_bytes(sc)


def build_nocturne_study_musicxml() -> bytes:
    """8-bar cantabile Nocturne study in A minor with slur phrasing, pp/mf/dim., and wide arpeggios."""
    sc = stream.Score()
    sc.metadata = metadata.Metadata()
    sc.metadata.title = "Nocturne Study in A Minor"
    sc.metadata.composer = "Musix Repertoire Edition"

    rh = stream.Part(id="RH")
    lh = stream.Part(id="LH")
    rh.append(clef.TrebleClef())
    lh.append(clef.BassClef())

    rh_data = [
        ([("E5", 2.0), ("F5", 1.0), ("E5", 1.0)], "pp"),
        ([("D5", 2.0), ("C5", 2.0)], None),
        ([("B4", 2.0), ("E5", 2.0)], "mp"),
        ([("A5", 2.0), ("G#5", 1.0), ("A5", 1.0)], "mf"),
        ([("C6", 2.0), ("B5", 1.0), ("A5", 1.0)], "f"),
        ([("G5", 2.0), ("F5", 2.0)], None),
        ([("E5", 2.0), ("D5", 1.0), ("B4", 1.0)], "p"),
        ([("A4", 4.0)], "pp"),
    ]
    lh_arps = [
        ["A2", "E3", "A3", "C4"],
        ["D3", "A3", "D4", "F4"],
        ["E2", "B2", "E3", "G#3"],
        ["A2", "E3", "A3", "C4"],
        ["F2", "C3", "F3", "A3"],
        ["D2", "A2", "D3", "F3"],
        ["E2", "B2", "E3", "G#3"],
        ["A2", "E3", "A3", "E3"],
    ]

    phrase_notes: list[note.Note] = []
    for idx in range(8):
        m_rh = stream.Measure(number=idx + 1)
        m_lh = stream.Measure(number=idx + 1)
        if idx == 0:
            m_rh.append(key.Key("a"))
            m_lh.append(key.Key("a"))
            m_rh.append(meter.TimeSignature("4/4"))
            m_lh.append(meter.TimeSignature("4/4"))
            m_rh.append(tempo.MetronomeMark(number=76))

        notes_spec, dyn_mark = rh_data[idx]
        if dyn_mark:
            m_rh.append(dynamics.Dynamic(dyn_mark))
        for p_name, dur in notes_spec:
            n = note.Note(p_name, quarterLength=dur)
            m_rh.append(n)
            if idx < 4:
                phrase_notes.append(n)

        m_lh.append(expressions.TextExpression("Ped."))
        for p_name in lh_arps[idx]:
            m_lh.append(note.Note(p_name, quarterLength=1.0))
        m_lh.append(expressions.TextExpression("*"))

        rh.append(m_rh)
        lh.append(m_lh)

    if len(phrase_notes) >= 2:
        rh.insert(0, spanner.Slur(phrase_notes))

    sc.insert(0, rh)
    sc.insert(0, lh)
    return _stream_to_musicxml_bytes(sc)


def build_pop_acg_ballad_musicxml() -> bytes:
    """8-bar modern Pop / ACG piano arrangement in G major (I - V - vi - IV progression)."""
    sc = stream.Score()
    sc.metadata = metadata.Metadata()
    sc.metadata.title = "Starlight Harbor (Pop/ACG Arrangement)"
    sc.metadata.composer = "Musix Modern Library"

    rh = stream.Part(id="RH")
    lh = stream.Part(id="LH")
    rh.append(clef.TrebleClef())
    lh.append(clef.BassClef())

    rh_bars = [
        (["B4", "D5", "G5", "F#5"], "mp"),
        (["D5", "F#5", "A5", "G5"], None),
        (["E5", "G5", "B5", "A5"], "mf"),
        (["C5", "E5", "G5", "F#5"], None),
        (["B4", "D5", "G5", "A5"], "f"),
        (["A5", "F#5", "D5", "E5"], None),
        (["G5", "E5", "C5", "D5"], "mf"),
        (["D5", "B4", "G4", "G4"], "p"),
    ]
    lh_bars = [
        ["G2", "D3", "G3", "D3"],
        ["D2", "A2", "D3", "A2"],
        ["E2", "B2", "E3", "B2"],
        ["C2", "G2", "C3", "G2"],
        ["G2", "D3", "G3", "D3"],
        ["D2", "A2", "D3", "A2"],
        ["C2", "G2", "C3", "G2"],
        ["G2", "D3", "G3", "B3"],
    ]

    for idx in range(8):
        m_rh = stream.Measure(number=idx + 1)
        m_lh = stream.Measure(number=idx + 1)
        if idx == 0:
            m_rh.append(key.Key("G"))
            m_lh.append(key.Key("G"))
            m_rh.append(meter.TimeSignature("4/4"))
            m_lh.append(meter.TimeSignature("4/4"))
            m_rh.append(tempo.MetronomeMark(number=104))
        pitches, dyn_mark = rh_bars[idx]
        if dyn_mark:
            m_rh.append(dynamics.Dynamic(dyn_mark))
        for p_name in pitches:
            m_rh.append(note.Note(p_name, quarterLength=1.0))
        for p_name in lh_bars[idx]:
            m_lh.append(note.Note(p_name, quarterLength=1.0))
        rh.append(m_rh)
        lh.append(m_lh)

    sc.insert(0, rh)
    sc.insert(0, lh)
    return _stream_to_musicxml_bytes(sc)


def build_ghibli_waltz_study_musicxml() -> bytes:
    """8-bar original 3/4 nostalgic waltz in D minor (Ghibli film-score idiom) with lush rubato dynamics & Ped."""
    sc = stream.Score()
    sc.metadata = metadata.Metadata()
    sc.metadata.title = "Windmill Waltz in D Minor (Ghibli-Idiom Study)"
    sc.metadata.composer = "Musix Anime & Film Piano Atelier"

    rh = stream.Part(id="RH")
    lh = stream.Part(id="LH")
    rh.append(clef.TrebleClef())
    lh.append(clef.BassClef())

    # 3/4 nostalgic anime waltz: Dm | Bbmaj7 | Gm7 | A7 | F | C/E | Dm7 | A7 -> Dm
    rh_bars = [
        ([("A4", 1.0), ("D5", 1.0), ("F5", 1.0)], "pp"),
        ([("E5", 2.0), ("D5", 1.0)], None),
        ([("G5", 1.0), ("F5", 1.0), ("E5", 1.0)], "mp"),
        ([("E5", 2.0), ("C#5", 1.0)], None),
        ([("A5", 1.0), ("G5", 1.0), ("F5", 1.0)], "mf"),
        ([("E5", 1.0), ("G5", 1.0), ("C6", 1.0)], "f"),
        ([("A5", 2.0), ("F5", 1.0)], "mp"),
        ([("E5", 1.0), ("D5", 2.0)], "pp"),
    ]
    lh_bars = [
        (["D3"], ["A3", "F4"], ["A3", "F4"]),
        (["Bb2"], ["F3", "D4"], ["F3", "D4"]),
        (["G2"], ["D3", "Bb3"], ["D3", "Bb3"]),
        (["A2"], ["E3", "C#4"], ["E3", "C#4"]),
        (["F2"], ["C3", "A3"], ["C3", "A3"]),
        (["E2"], ["C3", "G3"], ["C3", "G3"]),
        (["D2"], ["A2", "F3"], ["A2", "F3"]),
        (["A2"], ["E3", "C#4"], ["D3", "A3"]),
    ]

    cresc_notes: list[note.Note] = []
    phrase_notes: list[note.Note] = []

    for idx in range(8):
        m_rh = stream.Measure(number=idx + 1)
        m_lh = stream.Measure(number=idx + 1)
        if idx == 0:
            m_rh.append(key.Key("d"))
            m_lh.append(key.Key("d"))
            m_rh.append(meter.TimeSignature("3/4"))
            m_lh.append(meter.TimeSignature("3/4"))
            m_rh.append(tempo.MetronomeMark(number=114))

        notes_spec, dyn_mark = rh_bars[idx]
        if dyn_mark:
            m_rh.append(dynamics.Dynamic(dyn_mark))
        for p_name, dur in notes_spec:
            n = note.Note(p_name, quarterLength=dur)
            m_rh.append(n)
            if idx in (2, 3, 4):
                cresc_notes.append(n)
            if idx < 4:
                phrase_notes.append(n)

        m_lh.append(expressions.TextExpression("Ped."))
        for ch_pitches in lh_bars[idx]:
            if len(ch_pitches) == 1:
                m_lh.append(note.Note(ch_pitches[0], quarterLength=1.0))
            else:
                m_lh.append(chord.Chord(ch_pitches, quarterLength=1.0))
        m_lh.append(expressions.TextExpression("*"))

        rh.append(m_rh)
        lh.append(m_lh)

    if len(cresc_notes) >= 2:
        rh.insert(0, dynamics.Crescendo(cresc_notes))
    if len(phrase_notes) >= 2:
        rh.insert(0, spanner.Slur(phrase_notes))

    sc.insert(0, rh)
    sc.insert(0, lh)
    return _stream_to_musicxml_bytes(sc)


def build_ghibli_summer_reverie_musicxml() -> bytes:
    """8-bar original 4/4 quartal/add9 anime piano ballad in F major with lyrical voicing & pedaling."""
    sc = stream.Score()
    sc.metadata = metadata.Metadata()
    sc.metadata.title = "Summer Cloud Reverie (Quartal Anime Ballad)"
    sc.metadata.composer = "Musix Anime & Film Piano Atelier"

    rh = stream.Part(id="RH")
    lh = stream.Part(id="LH")
    rh.append(clef.TrebleClef())
    lh.append(clef.BassClef())

    rh_bars = [
        ([("C5", 1.0), ("G5", 1.0), ("A5", 1.0), ("G5", 1.0)], "p"),
        ([("E5", 2.0), ("D5", 1.0), ("C5", 1.0)], None),
        ([("A4", 1.0), ("E5", 1.0), ("F5", 1.0), ("E5", 1.0)], "mp"),
        ([("D5", 2.0), ("C5", 2.0)], None),
        ([("G5", 1.0), ("A5", 1.0), ("C6", 1.0), ("A5", 1.0)], "mf"),
        ([("G5", 2.0), ("F5", 1.0), ("E5", 1.0)], "f"),
        ([("D5", 1.0), ("F5", 1.0), ("A5", 1.0), ("G5", 1.0)], "mp"),
        ([("G5", 1.0), ("F5", 3.0)], "pp"),
    ]
    lh_arps = [
        ["F2", "C3", "G3", "A3"],
        ["E2", "C3", "G3", "C4"],
        ["D2", "A2", "E3", "F3"],
        ["Bb2", "F3", "C4", "D4"],
        ["G2", "D3", "A3", "Bb3"],
        ["C2", "G2", "D3", "F3"],
        ["A2", "E3", "G3", "C4"],
        ["F2", "C3", "G3", "F3"],
    ]

    for idx in range(8):
        m_rh = stream.Measure(number=idx + 1)
        m_lh = stream.Measure(number=idx + 1)
        if idx == 0:
            m_rh.append(key.Key("F"))
            m_lh.append(key.Key("F"))
            m_rh.append(meter.TimeSignature("4/4"))
            m_lh.append(meter.TimeSignature("4/4"))
            m_rh.append(tempo.MetronomeMark(number=82))

        notes_spec, dyn_mark = rh_bars[idx]
        if dyn_mark:
            m_rh.append(dynamics.Dynamic(dyn_mark))
        for p_name, dur in notes_spec:
            m_rh.append(note.Note(p_name, quarterLength=dur))

        m_lh.append(expressions.TextExpression("Ped."))
        for p_name in lh_arps[idx]:
            m_lh.append(note.Note(p_name, quarterLength=1.0))
        m_lh.append(expressions.TextExpression("*"))

        rh.append(m_rh)
        lh.append(m_lh)

    sc.insert(0, rh)
    sc.insert(0, lh)
    return _stream_to_musicxml_bytes(sc)


def build_messy_unannotated_draft_musicxml() -> bytes:
    """Deliberately bare/typo-ridden edition of Lyric Etude (3 wrong notes, 0 dynamics, 0 pedals) for refinement testing."""
    sc = stream.Score()
    sc.metadata = metadata.Metadata()
    sc.metadata.title = "Lyric Etude (Rough Community Draft)"
    sc.metadata.composer = "Community Upload — Needs Audio Refinement"

    rh = stream.Part(id="RH")
    lh = stream.Part(id="LH")
    rh.append(clef.TrebleClef())
    lh.append(clef.BassClef())

    # 3 deliberate wrong notes vs clean Lyric Etude:
    # m.2 beat 2: G#5 instead of G5; m.4 beat 3: C#6 instead of C6; m.6 beat 2: F#5 instead of G5
    rh_measures = [
        ["E5", "G5", "C6", "G5"],
        ["F5", "G#5", "B5", "G5"],
        ["E5", "A5", "C6", "A5"],
        ["F5", "A5", "C#6", "A5"],
        ["D5", "F5", "A5", "F5"],
        ["D5", "F#5", "B5", "G5"],
        ["E5", "G5", "B5", "G5"],
        ["E5", "G5", "C6", "C6"],
    ]
    lh_chords = [
        ["C3", "G3"],
        ["G2", "F3"],
        ["A2", "E3"],
        ["F2", "C3"],
        ["D3", "A3"],
        ["G2", "D3"],
        ["E2", "B2"],
        ["C3", "G3"],
    ]

    for idx in range(8):
        m_rh = stream.Measure(number=idx + 1)
        m_lh = stream.Measure(number=idx + 1)
        if idx == 0:
            m_rh.append(key.Key("C"))
            m_lh.append(key.Key("C"))
            m_rh.append(meter.TimeSignature("4/4"))
            m_lh.append(meter.TimeSignature("4/4"))
            m_rh.append(tempo.MetronomeMark(number=92))
        for p_name in rh_measures[idx]:
            m_rh.append(note.Note(p_name, quarterLength=1.0))
        m_lh.append(chord.Chord(lh_chords[idx], quarterLength=2.0))
        m_lh.append(chord.Chord(lh_chords[idx], quarterLength=2.0))
        rh.append(m_rh)
        lh.append(m_lh)

    sc.insert(0, rh)
    sc.insert(0, lh)
    return _stream_to_musicxml_bytes(sc)


CURATED_SEED_WORKS = [
    {
        "title": "Lyric Etude in C Major",
        "composer": "Musix Conservatory Study",
        "genre_profile": "classical",
        "difficulty": "Intermediate",
        "edition_label": "Urtext Annotated Edition",
        "builder": build_lyric_etude_musicxml,
    },
    {
        "title": "Windmill Waltz in D Minor (Ghibli-Idiom Study)",
        "composer": "Musix Anime & Film Piano Atelier",
        "genre_profile": "pop_acg",
        "difficulty": "Intermediate",
        "edition_label": "Expressive Rubato Edition",
        "builder": build_ghibli_waltz_study_musicxml,
    },
    {
        "title": "Nocturne Study in A Minor",
        "composer": "Musix Repertoire Edition",
        "genre_profile": "classical",
        "difficulty": "Intermediate",
        "edition_label": "Cantabile Pedaling Edition",
        "builder": build_nocturne_study_musicxml,
    },
    {
        "title": "Starlight Harbor (Pop/ACG Arrangement)",
        "composer": "Musix Modern Library",
        "genre_profile": "pop_acg",
        "difficulty": "Accessible",
        "edition_label": "Clean Studio Arrangement",
        "builder": build_pop_acg_ballad_musicxml,
    },
]

