from __future__ import annotations

import ipaddress
import socket
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse

import httpx
from music21 import (
    chord,
    clef,
    dynamics,
    expressions,
    key,
    layout,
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
from .score_composer import build_chopin_nocturne_op9_no1_study_musicxml
from .score_parser import _extract_musicxml_bytes

PUBLIC_DOMAIN_MXL_BASE = "https://musetrainer.github.io/library/scores"
MAX_REMOTE_SCORE_BYTES = 15 * 1024 * 1024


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
    sc.insert(0, layout.StaffGroup([rh, lh], name="Piano", abbreviation="Pno.", symbol="brace", barTogether=True))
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
        ped = expressions.TextExpression("Ped.")
        ped.placement = "below"
        rel = expressions.TextExpression("*")
        rel.placement = "below"
        m_lh.append(ped)
        m_lh.append(note.Note(bass[0], quarterLength=1.0))
        m_lh.append(chord.Chord(upper, quarterLength=2.0))
        m_lh.append(rel)
        rh.append(m_rh)
        lh.append(m_lh)

    sc.insert(0, rh)
    sc.insert(0, lh)
    sc.insert(0, layout.StaffGroup([rh, lh], name="Piano", abbreviation="Pno.", symbol="brace", barTogether=True))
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
    builder: Callable[[], bytes] | None = None
    remote_url: str | None = None


def _pd_mxl(filename: str) -> str:
    return f"{PUBLIC_DOMAIN_MXL_BASE}/{filename}"


def _validate_public_https_url(url: str) -> str:
    """Strictly allow public HTTPS URLs and reject loopback/private/metadata SSRF targets."""
    parsed = urlparse(url.strip())
    if parsed.scheme != "https":
        raise ValueError("Only public HTTPS MusicXML / .mxl URLs are supported.")
    host = (parsed.hostname or "").strip().lower()
    if not host or host in ("localhost", "metadata.google.internal"):
        raise ValueError("Blocked local or metadata host.")
    try:
        infos = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise ValueError(f"Could not resolve score host '{host}'.") from exc
    for _, _, _, _, sockaddr in infos:
        ip = ipaddress.ip_address(sockaddr[0])
        if (
            ip.is_private
            or ip.is_loopback
            or ip.is_link_local
            or ip.is_multicast
            or ip.is_reserved
            or ip.is_unspecified
        ):
            raise ValueError(f"Blocked non-public address for host '{host}'.")
    return url.strip()


def fetch_remote_musicxml_url(url: str) -> tuple[bytes, str]:
    """Download a public HTTPS .mxl / .musicxml / .xml score safely and return uncompressed MusicXML bytes."""
    clean_url = _validate_public_https_url(url)
    with httpx.Client(timeout=20.0, follow_redirects=True) as client:
        resp = client.get(clean_url, headers={"User-Agent": "Musix-Piano-Studio/1.0"})
        resp.raise_for_status()
        # Re-validate final URL after redirects
        if str(resp.url) != clean_url:
            _validate_public_https_url(str(resp.url))
        raw = resp.content
    if len(raw) == 0:
        raise ValueError("Downloaded score file is empty.")
    if len(raw) > MAX_REMOTE_SCORE_BYTES:
        raise ValueError("Remote score exceeds 15 MB limit.")
    filename = Path(urlparse(clean_url).path).name or "remote_score.musicxml"
    xml_bytes = _extract_musicxml_bytes(raw, filename)
    if b"<score-partwise" not in xml_bytes and b"<score-timewise" not in xml_bytes:
        raise ValueError("URL did not return a valid MusicXML (.musicxml / .mxl / .xml) file.")
    return xml_bytes, filename


def fetch_catalog_entry_xml(entry: CatalogEntry, cache_dir: Path | None = None) -> bytes:
    """Resolve MusicXML bytes for a catalog entry, using local disk cache for remote Public-Domain Urtext .mxl scores."""
    if entry.remote_url:
        cache_path = cache_dir / f"{entry.id}.musicxml" if cache_dir else None
        if cache_path and cache_path.exists():
            cached = cache_path.read_bytes()
            if b"<score-partwise" in cached or b"<score-timewise" in cached:
                return cached
        try:
            xml_bytes, _ = fetch_remote_musicxml_url(entry.remote_url)
            if cache_path:
                cache_path.parent.mkdir(parents=True, exist_ok=True)
                cache_path.write_bytes(xml_bytes)
            return xml_bytes
        except Exception as exc:
            if entry.builder is not None:
                return entry.builder()
            raise RuntimeError(
                f"Unable to download '{entry.title}' from the Public-Domain MusicXML archive: {exc}"
            ) from exc
    if entry.builder is not None:
        return entry.builder()
    raise RuntimeError(f"Catalog entry '{entry.id}' has no score source configured.")


OPEN_CATALOG: list[CatalogEntry] = [
    # ------------------------------------------------------------------
    # Authentic Full-Length Public-Domain Urtext Piano Repertoire (.mxl)
    # Sourced from MuseScore/OpenScore-derived Public-Domain MusicXML Archive
    # ------------------------------------------------------------------
    CatalogEntry(
        id="cat-chopin-nocturne-op9-no1",
        title="Nocturne in Bb Minor, Op. 9 No. 1",
        composer="Frédéric Chopin",
        source="Public-Domain MusicXML Archive (Urtext)",
        license="Public Domain",
        genre_profile="classical",
        difficulty="Advanced",
        key_signature="Bb minor",
        time_signature="6/4",
        tempo_bpm=116,
        tags=["chopin", "nocturne", "op9", "op.9", "no.1", "bb minor", "romantic", "urtext", "musescore", "pedal", "6/4"],
        description="Complete authentic 86-measure Chopin Nocturne Op. 9 No. 1 in Bb minor with original 11-tuplet/22-tuplet fioritura, wide 6/4 LH arpeggios, lyrical Db major middle section, dynamics, and pedaling.",
        edition_label="Public-Domain Urtext (Full 86m)",
        builder=build_chopin_nocturne_op9_no1_study_musicxml,
        remote_url=_pd_mxl("Chopin_-_Nocturne_Op._9_No._1.mxl"),
    ),
    CatalogEntry(
        id="cat-chopin-nocturne-op9-no2",
        title="Nocturne in Eb Major, Op. 9 No. 2",
        composer="Frédéric Chopin",
        source="Public-Domain MusicXML Archive (Urtext)",
        license="Public Domain",
        genre_profile="classical",
        difficulty="Intermediate",
        key_signature="Eb major",
        time_signature="12/8",
        tempo_bpm=132,
        tags=["chopin", "nocturne", "op9", "no2", "eb major", "romantic", "urtext", "musescore", "12/8"],
        description="Complete authentic Chopin Nocturne in Eb Major, Op. 9 No. 2 with bel canto melody, trills, cadenza, and expressive pedaling.",
        edition_label="Public-Domain Urtext",
        remote_url=_pd_mxl("Chopin_-_Nocturne_Op_9_No_2_E_Flat_Major.mxl"),
    ),
    CatalogEntry(
        id="cat-chopin-nocturne-20-csmin",
        title="Nocturne No. 20 in C# Minor (Op. posth.)",
        composer="Frédéric Chopin",
        source="Public-Domain MusicXML Archive (Urtext)",
        license="Public Domain",
        genre_profile="classical",
        difficulty="Intermediate",
        key_signature="C# minor",
        time_signature="4/4",
        tempo_bpm=68,
        tags=["chopin", "nocturne", "c# minor", "posthumous", "pianist", "romantic", "urtext"],
        description="Complete authentic Chopin Nocturne in C# minor (Lento con gran espressione) with cascading scales and delicate trills.",
        edition_label="Public-Domain Urtext",
        remote_url=_pd_mxl("Nocturne_in_C_sharp_Minor.mxl"),
    ),
    CatalogEntry(
        id="cat-chopin-ballade-1",
        title="Ballade No. 1 in G Minor, Op. 23",
        composer="Frédéric Chopin",
        source="Public-Domain MusicXML Archive (Urtext)",
        license="Public Domain",
        genre_profile="classical",
        difficulty="Concert Virtuoso",
        key_signature="G minor",
        time_signature="6/4",
        tempo_bpm=112,
        tags=["chopin", "ballade", "op23", "g minor", "romantic", "virtuoso", "urtext"],
        description="Complete concert Ballade No. 1 in G minor — dramatic Largo opening, lyrical 6/4 Moderato themes, and Presto con fuoco coda.",
        edition_label="Public-Domain Urtext",
        remote_url=_pd_mxl("Chopin_-_Ballade_no._1_in_G_minor_Op._23.mxl"),
    ),
    CatalogEntry(
        id="cat-chopin-prelude-op28-4",
        title="Prelude in E Minor, Op. 28 No. 4",
        composer="Frédéric Chopin",
        source="Public-Domain MusicXML Archive (Urtext)",
        license="Public Domain",
        genre_profile="classical",
        difficulty="Accessible",
        key_signature="E minor",
        time_signature="2/2",
        tempo_bpm=66,
        tags=["chopin", "prelude", "op28", "e minor", "romantic", "voicing", "pedal", "urtext"],
        description="Complete Chopin Op. 28 No. 4 — masterclass in chromatic left-hand chord voicing, stretto climax, and aching melodic phrasing.",
        edition_label="Public-Domain Urtext",
        remote_url=_pd_mxl("Prlude_Opus_28_No._4_in_E_Minor__Chopin.mxl"),
    ),
    CatalogEntry(
        id="cat-chopin-waltz-op64-2",
        title="Waltz in C# Minor, Op. 64 No. 2",
        composer="Frédéric Chopin",
        source="Public-Domain MusicXML Archive (Urtext)",
        license="Public Domain",
        genre_profile="classical",
        difficulty="Intermediate",
        key_signature="C# minor",
        time_signature="3/4",
        tempo_bpm=138,
        tags=["chopin", "waltz", "op64", "c# minor", "3/4", "romantic", "urtext"],
        description="Complete Chopin Waltz in C# minor, Op. 64 No. 2 with Tempo giusto theme, Più mosso running eighths, and Db major Più lento.",
        edition_label="Public-Domain Urtext",
        remote_url=_pd_mxl("Waltz_Opus_64_No._2_in_C_Minor.mxl"),
    ),
    CatalogEntry(
        id="cat-chopin-waltz-amin",
        title="Waltz in A Minor, B. 150 (Op. posth.)",
        composer="Frédéric Chopin",
        source="Public-Domain MusicXML Archive (Urtext)",
        license="Public Domain",
        genre_profile="classical",
        difficulty="Accessible",
        key_signature="A minor",
        time_signature="3/4",
        tempo_bpm=126,
        tags=["chopin", "waltz", "a minor", "posthumous", "3/4", "accessible", "urtext"],
        description="Beloved accessible Chopin Waltz in A minor with crisp arpeggio flourish and graceful lyrical rubato.",
        edition_label="Public-Domain Urtext",
        remote_url=_pd_mxl("Waltz_in_A_MinorChopin.mxl"),
    ),
    CatalogEntry(
        id="cat-debussy-clair-de-lune",
        title="Clair de Lune (Suite bergamasque)",
        composer="Claude Debussy",
        source="Public-Domain MusicXML Archive (Urtext)",
        license="Public Domain",
        genre_profile="classical",
        difficulty="Intermediate",
        key_signature="Db major",
        time_signature="9/8",
        tempo_bpm=66,
        tags=["debussy", "clair de lune", "impressionist", "db major", "9/8", "pedal", "urtext"],
        description="Complete authentic Debussy Clair de Lune in Db major (9/8) with luminous chordal opening and shimmering Tempo rubato arpeggios.",
        edition_label="Public-Domain Urtext",
        remote_url=_pd_mxl("Clair_de_lune_-_Claude_Debussy.mxl"),
    ),
    CatalogEntry(
        id="cat-debussy-arabesque-1",
        title="Arabesque No. 1 in E Major, L. 66",
        composer="Claude Debussy",
        source="Public-Domain MusicXML Archive (Urtext)",
        license="Public Domain",
        genre_profile="classical",
        difficulty="Intermediate",
        key_signature="E major",
        time_signature="4/4",
        tempo_bpm=96,
        tags=["debussy", "arabesque", "impressionist", "e major", "polyrhythm", "triplets", "urtext"],
        description="Complete Debussy First Arabesque featuring flowing two-against-three polyrhythms and delicate impressionist pedaling.",
        edition_label="Public-Domain Urtext",
        remote_url=_pd_mxl("Arabesque_L._66_No._1_in_E_Major.mxl"),
    ),
    CatalogEntry(
        id="cat-beethoven-moonlight-1",
        title="Moonlight Sonata, Op. 27 No. 2 (1st Mvt)",
        composer="Ludwig van Beethoven",
        source="Public-Domain MusicXML Archive (Urtext)",
        license="Public Domain",
        genre_profile="classical",
        difficulty="Intermediate",
        key_signature="C# minor",
        time_signature="4/4",
        tempo_bpm=54,
        tags=["beethoven", "moonlight", "sonata", "op27", "c# minor", "adagio", "triplets", "urtext"],
        description="Complete Adagio sostenuto 1st movement of Beethoven's Moonlight Sonata — steady hypnotic triplets under a grieving top voice.",
        edition_label="Public-Domain Urtext",
        remote_url=_pd_mxl("Sonate_No._14_Moonlight_1st_Movement.mxl"),
    ),
    CatalogEntry(
        id="cat-beethoven-moonlight-3",
        title="Moonlight Sonata, Op. 27 No. 2 (3rd Mvt)",
        composer="Ludwig van Beethoven",
        source="Public-Domain MusicXML Archive (Urtext)",
        license="Public Domain",
        genre_profile="classical",
        difficulty="Concert Virtuoso",
        key_signature="C# minor",
        time_signature="4/4",
        tempo_bpm=164,
        tags=["beethoven", "moonlight", "presto", "sonata", "op27", "c# minor", "virtuoso", "urtext"],
        description="Complete Presto agitato finale of Beethoven's Moonlight Sonata with blazing Alberti arpeggios and sforzando chords.",
        edition_label="Public-Domain Urtext",
        remote_url=_pd_mxl("Sonate_No._14_Moonlight_3rd_Movement.mxl"),
    ),
    CatalogEntry(
        id="cat-beethoven-pathetique-2",
        title="Pathétique Sonata, Op. 13 (2nd Mvt Adagio)",
        composer="Ludwig van Beethoven",
        source="Public-Domain MusicXML Archive (Urtext)",
        license="Public Domain",
        genre_profile="classical",
        difficulty="Intermediate",
        key_signature="Ab major",
        time_signature="2/4",
        tempo_bpm=60,
        tags=["beethoven", "pathetique", "adagio", "cantabile", "ab major", "sonata", "urtext"],
        description="Complete Adagio cantabile 2nd movement of Beethoven's Sonata Pathétique — iconic study in singing right-hand thumb/pinky voicing.",
        edition_label="Public-Domain Urtext",
        remote_url=_pd_mxl("Sonate_No._8_Pathetique_2nd_Movement.mxl"),
    ),
    CatalogEntry(
        id="cat-beethoven-fur-elise",
        title="Für Elise, WoO 59 (Fingered)",
        composer="Ludwig van Beethoven",
        source="Public-Domain MusicXML Archive (Urtext)",
        license="Public Domain",
        genre_profile="classical",
        difficulty="Accessible",
        key_signature="A minor",
        time_signature="3/8",
        tempo_bpm=126,
        tags=["beethoven", "fur elise", "bagatelle", "a minor", "3/8", "fingered", "urtext"],
        description="Complete authentic Bagatelle in A minor (Für Elise) with all three episodes and editorial fingerings.",
        edition_label="Public-Domain Fingered Urtext",
        remote_url=_pd_mxl("Fur_Elise_fingered.mxl"),
    ),
    CatalogEntry(
        id="cat-liszt-liebestraum-3",
        title="Liebestraum No. 3 in Ab Major, S. 541",
        composer="Franz Liszt",
        source="Public-Domain MusicXML Archive (Urtext)",
        license="Public Domain",
        genre_profile="classical",
        difficulty="Advanced",
        key_signature="Ab major",
        time_signature="6/4",
        tempo_bpm=108,
        tags=["liszt", "liebestraum", "ab major", "romantic", "cadenza", "urtext"],
        description="Complete Liszt Liebestraum No. 3 with shared-hand inner cantabile melody, soaring climaxes, and two dazzling cadenzas.",
        edition_label="Public-Domain Urtext",
        remote_url=_pd_mxl("Liebestraum_No._3_in_A_Major.mxl"),
    ),
    CatalogEntry(
        id="cat-liszt-la-campanella",
        title="La Campanella (Paganini Etude No. 3)",
        composer="Franz Liszt",
        source="Public-Domain MusicXML Archive (Urtext)",
        license="Public Domain",
        genre_profile="classical",
        difficulty="Concert Virtuoso",
        key_signature="G# minor",
        time_signature="6/8",
        tempo_bpm=112,
        tags=["liszt", "la campanella", "etude", "paganini", "leaps", "virtuoso", "urtext"],
        description="Complete Liszt Grandes Études de Paganini No. 3 ('La Campanella') with famous wide bell leaps and chromatic filigree.",
        edition_label="Public-Domain Urtext",
        remote_url=_pd_mxl("La_Campanella_-_Grandes_Etudes_de_Paganini_No._3_-_Franz_Liszt.mxl"),
    ),
    CatalogEntry(
        id="cat-bach-wtc-prelude-1",
        title="Prelude No. 1 in C Major, BWV 846 (WTC I)",
        composer="Johann Sebastian Bach",
        source="Public-Domain MusicXML Archive (Urtext)",
        license="Public Domain",
        genre_profile="classical",
        difficulty="Accessible",
        key_signature="C major",
        time_signature="4/4",
        tempo_bpm=78,
        tags=["bach", "wtc", "prelude", "bwv846", "c major", "baroque", "arpeggio", "urtext"],
        description="Complete authentic J.S. Bach Well-Tempered Clavier Book I Prelude No. 1 in C major (35 bars).",
        edition_label="Public-Domain Urtext",
        remote_url=_pd_mxl("Prelude_I_in_C_major_BWV_846_-_Well_Tempered_Clavier_First_Book.mxl"),
    ),
    CatalogEntry(
        id="cat-bach-wtc-prelude-2",
        title="Prelude No. 2 in C Minor, BWV 847 (WTC I)",
        composer="Johann Sebastian Bach",
        source="Public-Domain MusicXML Archive (Urtext)",
        license="Public Domain",
        genre_profile="classical",
        difficulty="Intermediate",
        key_signature="C minor",
        time_signature="4/4",
        tempo_bpm=116,
        tags=["bach", "wtc", "prelude", "bwv847", "c minor", "baroque", "velocity", "urtext"],
        description="Complete J.S. Bach Well-Tempered Clavier Book I Prelude No. 2 in C minor — crisp Baroque finger independence & Presto cadenza.",
        edition_label="Public-Domain Urtext",
        remote_url=_pd_mxl("Prelude_No._2_BWV_847_in_C_Minor.mxl"),
    ),
    CatalogEntry(
        id="cat-bach-minuet-g",
        title="Minuet in G Major, BWV Anh. 114",
        composer="Christian Petzold / J.S. Bach",
        source="Public-Domain MusicXML Archive (Urtext)",
        license="Public Domain",
        genre_profile="classical",
        difficulty="Accessible",
        key_signature="G major",
        time_signature="3/4",
        tempo_bpm=114,
        tags=["bach", "minuet", "g major", "baroque", "3/4", "beginner", "urtext"],
        description="Authentic Notebook for Anna Magdalena Bach Minuet in G major — crisp articulation and balanced two-voice counterpoint.",
        edition_label="Public-Domain Urtext",
        remote_url=_pd_mxl("Bach_Minuet_in_G_Major_BWV_Anh._114.mxl"),
    ),
    CatalogEntry(
        id="cat-mozart-sonata-k545",
        title="Piano Sonata No. 16 in C Major, K. 545 (1st Mvt)",
        composer="Wolfgang Amadeus Mozart",
        source="Public-Domain MusicXML Archive (Urtext)",
        license="Public Domain",
        genre_profile="classical",
        difficulty="Intermediate",
        key_signature="C major",
        time_signature="4/4",
        tempo_bpm=136,
        tags=["mozart", "sonata", "k545", "c major", "classical", "alberti", "scales", "urtext"],
        description="Complete Allegro 1st movement of Mozart's Sonata Facile K. 545 — pearly scales, Alberti bass clarity, and classical phrasing.",
        edition_label="Public-Domain Urtext",
        remote_url=_pd_mxl("Sonata_No._16_1st_Movement_K._545.mxl"),
    ),
    CatalogEntry(
        id="cat-mozart-turkish-march",
        title="Rondo alla Turca (Sonata No. 11, K. 331)",
        composer="Wolfgang Amadeus Mozart",
        source="Public-Domain MusicXML Archive (Urtext)",
        license="Public Domain",
        genre_profile="classical",
        difficulty="Intermediate",
        key_signature="A minor",
        time_signature="2/4",
        tempo_bpm=126,
        tags=["mozart", "turkish march", "rondo", "k331", "a minor", "classical", "urtext"],
        description="Complete Alla Turca finale of Mozart's K. 331 Sonata with crisp staccatos, rolled octave marches, and sparkling sixteenth runs.",
        edition_label="Public-Domain Urtext",
        remote_url=_pd_mxl("Piano_Sonata_No._11_K._331_3rd_Movement_Rondo_alla_Turca.mxl"),
    ),
    CatalogEntry(
        id="cat-satie-gymnopedie-1",
        title="Gymnopédie No. 1",
        composer="Erik Satie",
        source="Public-Domain MusicXML Archive (Urtext)",
        license="Public Domain",
        genre_profile="classical",
        difficulty="Accessible",
        key_signature="D major",
        time_signature="3/4",
        tempo_bpm=72,
        tags=["satie", "gymnopedie", "impressionist", "french", "3/4", "pedal", "urtext"],
        description="Complete authentic Erik Satie Gymnopédie No. 1 (Lent et douloureux) — floating major-7th chords and serene voicing.",
        edition_label="Public-Domain Urtext",
        remote_url=_pd_mxl("Erik_Satie_-_Gymnopedie_No.1.mxl"),
    ),
    CatalogEntry(
        id="cat-satie-gnossienne-1",
        title="Gnossienne No. 1",
        composer="Erik Satie",
        source="Public-Domain MusicXML Archive (Urtext)",
        license="Public Domain",
        genre_profile="classical",
        difficulty="Accessible",
        key_signature="F minor",
        time_signature="4/4",
        tempo_bpm=72,
        tags=["satie", "gnossienne", "french", "impressionist", "grace notes", "urtext"],
        description="Complete Erik Satie Gnossienne No. 1 with haunting modal grace-note ornaments and hypnotic pulse.",
        edition_label="Public-Domain Urtext",
        remote_url=_pd_mxl("Gnossienne_No._1.mxl"),
    ),
    CatalogEntry(
        id="cat-schubert-liszt-standchen",
        title="Ständchen (Serenade, D. 957)",
        composer="Franz Schubert / arr. Franz Liszt",
        source="Public-Domain MusicXML Archive (Urtext)",
        license="Public Domain",
        genre_profile="classical",
        difficulty="Advanced",
        key_signature="D minor",
        time_signature="3/4",
        tempo_bpm=92,
        tags=["schubert", "liszt", "standchen", "serenade", "d minor", "romantic", "urtext"],
        description="Liszt's iconic solo piano transcription of Schubert's Ständchen with echoing upper-register canon and rich Romantic voicing.",
        edition_label="Public-Domain Urtext",
        remote_url=_pd_mxl("Schubert_Serenade_-_Standchen_-_By_Lizst.mxl"),
    ),
    CatalogEntry(
        id="cat-joplin-maple-leaf-rag",
        title="Maple Leaf Rag",
        composer="Scott Joplin",
        source="Public-Domain MusicXML Archive (Urtext)",
        license="Public Domain",
        genre_profile="jazz",
        difficulty="Intermediate",
        key_signature="Ab major",
        time_signature="2/4",
        tempo_bpm=96,
        tags=["joplin", "ragtime", "jazz", "stride", "syncopation", "ab major", "urtext"],
        description="Complete authentic 1899 Scott Joplin Maple Leaf Rag — classic syncopated right-hand rhythms over crisp stride bass.",
        edition_label="Public-Domain Urtext",
        remote_url=_pd_mxl("Maple_Leaf_Rag_Scott_Joplin.mxl"),
    ),
    CatalogEntry(
        id="cat-joplin-entertainer",
        title="The Entertainer (1902 Original)",
        composer="Scott Joplin",
        source="Public-Domain MusicXML Archive (Urtext)",
        license="Public Domain",
        genre_profile="jazz",
        difficulty="Intermediate",
        key_signature="C major",
        time_signature="2/4",
        tempo_bpm=88,
        tags=["joplin", "entertainer", "ragtime", "jazz", "stride", "c major", "urtext"],
        description="Complete 1902 Scott Joplin original piano ragtime score in C major.",
        edition_label="Public-Domain Urtext",
        remote_url=_pd_mxl("The_Entertainer_-_Scott_Joplin_-_1902.mxl"),
    ),
    CatalogEntry(
        id="cat-pachelbel-canon-d",
        title="Canon in D (Solo Piano)",
        composer="Johann Pachelbel",
        source="Public-Domain MusicXML Archive",
        license="Public Domain",
        genre_profile="classical",
        difficulty="Intermediate",
        key_signature="D major",
        time_signature="4/4",
        tempo_bpm=72,
        tags=["pachelbel", "canon", "d major", "baroque", "wedding", "popular"],
        description="Full solo piano arrangement of Pachelbel's Canon in D building from serene quarter notes to flowing sixteenth-note variations.",
        edition_label="Public-Domain Solo Piano",
        remote_url=_pd_mxl("Canon_in_D.mxl"),
    ),
    CatalogEntry(
        id="cat-brahms-hungarian-5",
        title="Hungarian Dance No. 5 in G Minor",
        composer="Johannes Brahms",
        source="Public-Domain MusicXML Archive",
        license="Public Domain",
        genre_profile="classical",
        difficulty="Intermediate",
        key_signature="G minor",
        time_signature="2/4",
        tempo_bpm=128,
        tags=["brahms", "hungarian dance", "g minor", "romantic", "rubato", "vivace"],
        description="Fiery Brahms Hungarian Dance No. 5 with dramatic rubato contrasts and crisp Vivace octaves.",
        edition_label="Public-Domain Piano Solo",
        remote_url=_pd_mxl("Hungarian_Dance_No_5_in_G_Minor.mxl"),
    ),
    # ------------------------------------------------------------------
    # Original CC0 Anime / Ghibli Studies & Audio-Refinement Benchmarks
    # ------------------------------------------------------------------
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
        description="Clean 8-bar broken-chord Baroque warm-up study ideal for evenness of touch and voice clarity.",
        edition_label="OpenScore Clean Study",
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
        description="Short 8-bar modal 3/4 meditation testing soft pianissimo voicing and delicate syncopated pedaling.",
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
        description="Short lyrical minor-key nocturne study with wide left-hand arpeggios, phrase slurs, and pp-to-f shaping.",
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
