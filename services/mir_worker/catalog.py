from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from music21 import (
    chord,
    clef,
    dynamics,
    expressions,
    key,
    metadata,
    meter,
    note,
    stream,
    tempo,
)

from .sample_scores import (
    _stream_to_musicxml_bytes,
    build_ghibli_summer_reverie_musicxml,
    build_ghibli_waltz_study_musicxml,
    build_lyric_etude_musicxml,
    build_messy_unannotated_draft_musicxml,
    build_nocturne_study_musicxml,
    build_pop_acg_ballad_musicxml,
)


def _build_baroque_prelude_study() -> bytes:
    """8-bar Baroque broken-chord Prelude study in C major (Public-Domain OpenScore idiom)."""
    sc = stream.Score()
    sc.metadata = metadata.Metadata()
    sc.metadata.title = "Baroque Arpeggio Prelude in C"
    sc.metadata.composer = "OpenScore Conservatory Public Domain"

    rh = stream.Part(id="RH")
    lh = stream.Part(id="LH")
    rh.append(clef.TrebleClef())
    lh.append(clef.BassClef())

    bars = [
        (["G4", "C5", "E5", "G4", "C5", "E5", "C5", "E5"], ["C3", "E3"], "p"),
        (["A4", "D5", "F5", "A4", "D5", "F5", "D5", "F5"], ["C3", "D3"], None),
        (["G4", "D5", "F5", "G4", "D5", "F5", "D5", "F5"], ["B2", "D3"], "mp"),
        (["G4", "C5", "E5", "G4", "C5", "E5", "C5", "E5"], ["C3", "E3"], None),
        (["A4", "E5", "A5", "A4", "E5", "A5", "E5", "A5"], ["C3", "E3"], "mf"),
        (["F#4", "A4", "D5", "F#4", "A4", "D5", "A4", "D5"], ["C3", "D3"], None),
        (["G4", "B4", "D5", "G4", "B4", "D5", "B4", "D5"], ["B2", "D3"], "mp"),
        (["G4", "C5", "E5", "C5", "G4", "C5", "E5", "C5"], ["C3", "E3"], "p"),
    ]
    for idx, (rh_notes, lh_pair, dyn) in enumerate(bars):
        m_rh = stream.Measure(number=idx + 1)
        m_lh = stream.Measure(number=idx + 1)
        if idx == 0:
            m_rh.append(key.Key("C"))
            m_lh.append(key.Key("C"))
            m_rh.append(meter.TimeSignature("4/4"))
            m_lh.append(meter.TimeSignature("4/4"))
            m_rh.append(tempo.MetronomeMark(number=84))
        if dyn:
            m_rh.append(dynamics.Dynamic(dyn))
        for p_name in rh_notes:
            m_rh.append(note.Note(p_name, quarterLength=0.5))
        m_lh.append(chord.Chord(lh_pair, quarterLength=4.0))
        rh.append(m_rh)
        lh.append(m_lh)

    sc.insert(0, rh)
    sc.insert(0, lh)
    return _stream_to_musicxml_bytes(sc)


def _build_gymnopedie_idiom_study() -> bytes:
    """8-bar slow 3/4 modal French impressionist study (Satie / IMSLP Public-Domain idiom)."""
    sc = stream.Score()
    sc.metadata = metadata.Metadata()
    sc.metadata.title = "Lent et Douloureux (Modal 3/4 Study)"
    sc.metadata.composer = "IMSLP Public-Domain Study"

    rh = stream.Part(id="RH")
    lh = stream.Part(id="LH")
    rh.append(clef.TrebleClef())
    lh.append(clef.BassClef())

    rh_bars = [
        ([("F#5", 1.0), ("A5", 1.0), ("G5", 1.0)], "pp"),
        ([("F#5", 1.0), ("C#5", 1.0), ("B4", 1.0)], None),
        ([("C#5", 1.0), ("D5", 1.0), ("A4", 1.0)], "p"),
        ([("F#4", 3.0)], None),
        ([("F#5", 1.0), ("A5", 1.0), ("G5", 1.0)], "mp"),
        ([("F#5", 1.0), ("C#5", 1.0), ("B4", 1.0)], None),
        ([("C#5", 1.0), ("D5", 1.0), ("E5", 1.0)], "p"),
        ([("D5", 3.0)], "pp"),
    ]
    lh_alt = [
        (["G2"], ["B3", "D4", "F#4"]),
        (["D2"], ["A3", "C#4", "F#4"]),
    ]
    for idx, (notes_spec, dyn) in enumerate(rh_bars):
        m_rh = stream.Measure(number=idx + 1)
        m_lh = stream.Measure(number=idx + 1)
        if idx == 0:
            m_rh.append(key.Key("D"))
            m_lh.append(key.Key("D"))
            m_rh.append(meter.TimeSignature("3/4"))
            m_lh.append(meter.TimeSignature("3/4"))
            m_rh.append(tempo.MetronomeMark(number=72))
        if dyn:
            m_rh.append(dynamics.Dynamic(dyn))
        for p_name, dur in notes_spec:
            m_rh.append(note.Note(p_name, quarterLength=dur))

        bass, upper = lh_alt[idx % 2]
        m_lh.append(expressions.TextExpression("Ped."))
        m_lh.append(note.Note(bass[0], quarterLength=1.0))
        m_lh.append(chord.Chord(upper, quarterLength=2.0))
        m_lh.append(expressions.TextExpression("*"))
        rh.append(m_rh)
        lh.append(m_lh)

    sc.insert(0, rh)
    sc.insert(0, lh)
    return _stream_to_musicxml_bytes(sc)


@dataclass
class CatalogEntry:
    id: str
    title: str
    composer: str
    source: str
    license: str
    genre_profile: str
    difficulty: str
    key_signature: str
    time_signature: str
    tempo_bpm: int
    tags: list[str]
    description: str
    edition_label: str
    builder: Callable[[], bytes]


OPEN_CATALOG: list[CatalogEntry] = [
    CatalogEntry(
        id="cat-ghibli-waltz",
        title="Windmill Waltz in D Minor (Ghibli-Idiom Study)",
        composer="Musix Anime & Film Piano Atelier",
        source="Musix Open Studio (CC0)",
        license="CC0 / Royalty-Free Original",
        genre_profile="pop_acg",
        difficulty="Intermediate",
        key_signature="D minor",
        time_signature="3/4",
        tempo_bpm=114,
        tags=["ghibli", "anime", "waltz", "film", "rubato", "pedal", "3/4"],
        description="Original 3/4 nostalgic anime-film waltz featuring expressive rubato, singing cantabile phrasing, and rich harmonic pedaling.",
        edition_label="Expressive Rubato Edition",
        builder=build_ghibli_waltz_study_musicxml,
    ),
    CatalogEntry(
        id="cat-ghibli-reverie",
        title="Summer Cloud Reverie (Quartal Anime Ballad)",
        composer="Musix Anime & Film Piano Atelier",
        source="Musix Open Studio (CC0)",
        license="CC0 / Royalty-Free Original",
        genre_profile="pop_acg",
        difficulty="Intermediate",
        key_signature="F major",
        time_signature="4/4",
        tempo_bpm=82,
        tags=["ghibli", "anime", "ballad", "quartal", "add9", "film", "pedal"],
        description="Original lyrical anime piano ballad built on quartal/add9 harmonies with sustained left-hand arpeggios and clear melody voicing.",
        edition_label="Quartal Voicing Edition",
        builder=build_ghibli_summer_reverie_musicxml,
    ),
    CatalogEntry(
        id="cat-baroque-prelude",
        title="Baroque Arpeggio Prelude in C",
        composer="OpenScore Conservatory Public Domain",
        source="OpenScore / Public Domain",
        license="Public Domain (CC0)",
        genre_profile="classical",
        difficulty="Accessible",
        key_signature="C major",
        time_signature="4/4",
        tempo_bpm=84,
        tags=["baroque", "prelude", "bach", "classical", "arpeggio", "imslp"],
        description="Clean broken-chord Baroque study ideal for evenness of touch, voice clarity, and subtle terrace dynamics.",
        edition_label="OpenScore Clean Urtext",
        builder=_build_baroque_prelude_study,
    ),
    CatalogEntry(
        id="cat-modal-gymnopedie",
        title="Lent et Douloureux (Modal 3/4 Study)",
        composer="IMSLP Public-Domain Study",
        source="IMSLP / Public Domain",
        license="Public Domain",
        genre_profile="classical",
        difficulty="Accessible",
        key_signature="D major",
        time_signature="3/4",
        tempo_bpm=72,
        tags=["impressionist", "satie", "modal", "waltz", "pedal", "imslp", "slow"],
        description="Slow modal 3/4 meditation testing soft pianissimo voicing, delicate syncopated pedaling, and tranquil pulse stability.",
        edition_label="IMSLP Pedaled Study",
        builder=_build_gymnopedie_idiom_study,
    ),
    CatalogEntry(
        id="cat-messy-draft",
        title="Lyric Etude (Rough Community Draft)",
        composer="Community Upload — Needs Audio Refinement",
        source="Musix Refinement Benchmark",
        license="CC0",
        genre_profile="classical",
        difficulty="Refinement Test",
        key_signature="C major",
        time_signature="4/4",
        tempo_bpm=92,
        tags=["refinement", "dirty", "draft", "benchmark", "judge", "diff"],
        description="Deliberately unannotated draft containing 3 wrong notes, 0 dynamics, and 0 pedal marks — import to test Audio-Assisted Score Refinement & Sheet Quality Judging.",
        edition_label="Unannotated Rough Draft",
        builder=build_messy_unannotated_draft_musicxml,
    ),
    CatalogEntry(
        id="cat-nocturne-amin",
        title="Nocturne Study in A Minor",
        composer="Musix Repertoire Edition",
        source="Musix Conservatory (CC0)",
        license="CC0",
        genre_profile="classical",
        difficulty="Intermediate",
        key_signature="A minor",
        time_signature="4/4",
        tempo_bpm=76,
        tags=["nocturne", "romantic", "chopin", "cantabile", "pedal", "slur"],
        description="Lyrical minor-key nocturne with wide left-hand arpeggios, phrase slurs, and pp-to-f expressive shaping.",
        edition_label="Cantabile Pedaling Edition",
        builder=build_nocturne_study_musicxml,
    ),
    CatalogEntry(
        id="cat-starlight-harbor",
        title="Starlight Harbor (Pop/ACG Arrangement)",
        composer="Musix Modern Library",
        source="Musix Open Studio (CC0)",
        license="CC0",
        genre_profile="pop_acg",
        difficulty="Accessible",
        key_signature="G major",
        time_signature="4/4",
        tempo_bpm=104,
        tags=["pop", "acg", "anime", "modern", "ballad"],
        description="Bright Pop/ACG piano arrangement with driving bass patterns and clear dynamic phrasing.",
        edition_label="Clean Studio Arrangement",
        builder=build_pop_acg_ballad_musicxml,
    ),
    CatalogEntry(
        id="cat-lyric-etude",
        title="Lyric Etude in C Major",
        composer="Musix Conservatory Study",
        source="Musix Conservatory (CC0)",
        license="CC0",
        genre_profile="classical",
        difficulty="Intermediate",
        key_signature="C major",
        time_signature="4/4",
        tempo_bpm=92,
        tags=["classical", "etude", "urtext", "crescendo", "pedal"],
        description="Reference annotated Urtext study with dynamic hairpins, staccato articulation, and syncopated pedaling.",
        edition_label="Urtext Annotated Edition",
        builder=build_lyric_etude_musicxml,
    ),
]


def search_open_catalog(query: str = "", genre: str = "") -> list[dict]:
    q = query.strip().lower()
    g = genre.strip().lower()
    results = []
    for entry in OPEN_CATALOG:
        if g and g != "all" and entry.genre_profile.lower() != g:
            continue
        if q:
            haystack = " ".join(
                [
                    entry.title,
                    entry.composer,
                    entry.source,
                    entry.description,
                    entry.key_signature,
                    " ".join(entry.tags),
                ]
            ).lower()
            if not all(tok in haystack for tok in q.split()):
                continue
        results.append(
            {
                "id": entry.id,
                "title": entry.title,
                "composer": entry.composer,
                "source": entry.source,
                "license": entry.license,
                "genreProfile": entry.genre_profile,
                "difficulty": entry.difficulty,
                "keySignature": entry.key_signature,
                "timeSignature": entry.time_signature,
                "tempoBpm": entry.tempo_bpm,
                "tags": entry.tags,
                "description": entry.description,
                "editionLabel": entry.edition_label,
            }
        )
    return results


def get_catalog_entry(entry_id: str) -> CatalogEntry | None:
    return next((e for e in OPEN_CATALOG if e.id == entry_id), None)
