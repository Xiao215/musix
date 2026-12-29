from __future__ import annotations

import base64
import io
from dataclasses import dataclass

import numpy as np
import pypdfium2 as pdfium
from music21 import chord, clef, key, metadata, meter, note, stream, tempo
from music21.musicxml import m21ToXml
from PIL import Image, ImageDraw
from scipy.ndimage import binary_fill_holes, binary_opening, label, rotate, uniform_filter
from scipy.signal import find_peaks

MAX_OMR_PIXELS = 25_000_000  # 25 megapixels decompression-bomb safety cap
MAX_OMR_SIDE_PX = 1600

TREBLE_DIATONIC = [
    ("C", 3), ("D", 3), ("E", 3), ("F", 3), ("G", 3), ("A", 3), ("B", 3),
    ("C", 4), ("D", 4),
    ("E", 4), ("F", 4), ("G", 4), ("A", 4), ("B", 4), ("C", 5), ("D", 5), ("E", 5), ("F", 5),
    ("G", 5), ("A", 5), ("B", 5), ("C", 6), ("D", 6), ("E", 6),
]
TREBLE_ZERO_IDX = 9  # E4

BASS_DIATONIC = [
    ("E", 1), ("F", 1), ("G", 1), ("A", 1), ("B", 1),
    ("C", 2), ("D", 2), ("E", 2), ("F", 2),
    ("G", 2), ("A", 2), ("B", 2), ("C", 3), ("D", 3), ("E", 3), ("F", 3), ("G", 3), ("A", 3),
    ("B", 3), ("C", 4), ("D", 4), ("E", 4), ("F", 4),
]
BASS_ZERO_IDX = 9  # G2


@dataclass
class DetectedStaff:
    line_ys: list[float]
    staff_space: float
    y_top: float
    y_bottom: float
    clef_type: str  # "treble" | "bass"


@dataclass
class ExtractedOmrNote:
    x: float
    pitch_name: str
    duration_quarters: float
    hand: str  # "right" | "left"
    system_idx: int
    staff_space: float


@dataclass
class OmrResult:
    musicxml_bytes: bytes
    pages_processed: int
    staves_detected: int
    notes_extracted: int
    confidence_score: float
    preview_image_base64: str
    diagnostics: list[str]


def _load_page_images(
    raw_bytes: bytes,
    filename: str,
    max_pages: int = 6,
) -> tuple[list[Image.Image], list[str]]:
    lower = filename.lower()
    notes: list[str] = []
    if lower.endswith(".pdf") or raw_bytes[:4] == b"%PDF":
        pdf = pdfium.PdfDocument(raw_bytes)
        try:
            total_pages = len(pdf)
            if total_pages == 0:
                raise ValueError("PDF contains no readable pages.")
            if total_pages > max_pages:
                notes.append(f"PDF has {total_pages} pages; processed first {max_pages} pages.")
            pages: list[Image.Image] = []
            for idx in range(min(total_pages, max_pages)):
                page = pdf[idx]
                pw, ph = page.get_size()
                longest = max(1.0, float(pw), float(ph))
                # Clamp render scale so longest edge <= 1800px (prevents giant-page OOM)
                scale = min(2.2, 1800.0 / longest)
                bitmap = page.render(scale=max(0.5, scale))
                pages.append(bitmap.to_pil().convert("RGB"))
            return pages, notes
        finally:
            pdf.close()

    img = Image.open(io.BytesIO(raw_bytes))
    if img.width * img.height > MAX_OMR_PIXELS:
        raise ValueError(
            f"Image resolution ({img.width}x{img.height}) exceeds {MAX_OMR_PIXELS // 1_000_000}MP safety limit."
        )
    return [img.convert("RGB")], notes


def _adaptive_binarize(img: Image.Image) -> np.ndarray:
    """Resize both width & height BEFORE float32 conversion, then apply adaptive local thresholding."""
    gray_img = img.convert("L")
    w, h = gray_img.size
    longest = max(w, h)
    if longest > MAX_OMR_SIDE_PX:
        ratio = MAX_OMR_SIDE_PX / float(longest)
        gray_img = gray_img.resize(
            (max(64, int(round(w * ratio))), max(64, int(round(h * ratio)))),
            Image.Resampling.BILINEAR,
        )
    gray = np.asarray(gray_img, dtype=np.float32)
    local_mean = uniform_filter(gray, size=31)
    return (gray < local_mean - 14.0) & (gray < 210.0)


def _deskew_binary(ink: np.ndarray) -> tuple[np.ndarray, float]:
    """Find small rotation angle (-4..+4 deg) maximizing horizontal staff-line sharpness."""
    best_angle = 0.0
    best_score = float(np.var(np.sum(ink, axis=1)))
    small = ink[::2, ::2].astype(np.float32)
    for angle in (-4.0, -3.0, -2.0, -1.5, -1.0, -0.5, 0.5, 1.0, 1.5, 2.0, 3.0, 4.0):
        rot = rotate(small, angle, reshape=False, order=1, mode="constant", cval=0.0)
        score = float(np.var(np.sum(rot, axis=1)))
        if score > best_score * 1.03:
            best_score = score
            best_angle = angle
    if abs(best_angle) >= 0.5:
        rotated = rotate(
            ink.astype(np.float32), best_angle, reshape=False, order=1, mode="constant", cval=0.0
        )
        return rotated > 0.45, best_angle
    return ink, 0.0


def _detect_staves(ink: np.ndarray) -> list[DetectedStaff]:
    """Detect 5-line musical staves via horizontal ink projection peaks."""
    _h, w = ink.shape
    row_density = np.sum(ink, axis=1).astype(np.float32) / max(1, w)
    peak_rows, _ = find_peaks(row_density, height=0.28, distance=4)
    if len(peak_rows) < 5:
        peak_rows, _ = find_peaks(row_density, height=0.18, distance=4)
    if len(peak_rows) < 5:
        return []

    staves: list[DetectedStaff] = []
    i = 0
    while i <= len(peak_rows) - 5:
        window = [float(y) for y in peak_rows[i : i + 5]]
        diffs = np.diff(window)
        med = float(np.median(diffs))
        if 4.0 <= med <= 38.0 and float(np.max(np.abs(diffs - med))) <= max(2.5, med * 0.28):
            staves.append(
                DetectedStaff(
                    line_ys=window,
                    staff_space=med,
                    y_top=window[0],
                    y_bottom=window[-1],
                    clef_type="treble",
                )
            )
            i += 5
        else:
            i += 1

    if len(staves) >= 2 and len(staves) % 2 == 0:
        for idx, st in enumerate(staves):
            st.clef_type = "treble" if idx % 2 == 0 else "bass"
    else:
        for st in staves:
            st.clef_type = "treble"
    return staves


def _step_to_pitch_name(step: int, clef_type: str) -> str:
    if clef_type == "bass":
        idx = max(0, min(len(BASS_DIATONIC) - 1, BASS_ZERO_IDX + step))
        letter, octave = BASS_DIATONIC[idx]
    else:
        idx = max(0, min(len(TREBLE_DIATONIC) - 1, TREBLE_ZERO_IDX + step))
        letter, octave = TREBLE_DIATONIC[idx]
    return f"{letter}{octave}"


def _extract_notes_from_staff(
    ink: np.ndarray,
    staff: DetectedStaff,
    system_idx: int,
) -> list[ExtractedOmrNote]:
    """Strip horizontal staff lines, preserve hollow half-notes via hole filling, and extract diatonic pitches."""
    h, w = ink.shape
    sp = staff.staff_space
    margin = int(round(sp * 3.0))
    y0 = max(0, int(round(staff.y_top)) - margin)
    y1 = min(h, int(round(staff.y_bottom)) + margin)
    band = ink[y0:y1, :].copy()

    max_line_thick = max(2, int(round(sp * 0.36)))
    for ly in staff.line_ys:
        rel_y = int(round(ly)) - y0
        if not (0 <= rel_y < band.shape[0]):
            continue
        for dy in range(-max_line_thick // 2, max_line_thick // 2 + 1):
            ry = rel_y + dy
            if not (0 <= ry < band.shape[0]):
                continue
            above = band[max(0, ry - max_line_thick) : ry, :]
            below = band[ry + 1 : min(band.shape[0], ry + 1 + max_line_thick), :]
            has_body = (np.sum(above, axis=0) >= max(1, max_line_thick - 1)) | (
                np.sum(below, axis=0) >= max(1, max_line_thick - 1)
            )
            band[ry, ~has_body] = False

    # Fill enclosed hollow notehead interiors BEFORE opening so half/whole notes survive opening
    filled_band = binary_fill_holes(band)

    kh = max(3, int(round(sp * 0.52)))
    kw = max(3, int(round(sp * 0.62)))
    struct = np.ones((kh, kw), dtype=bool)
    cores = binary_opening(filled_band, structure=struct)

    labeled, n_comp = label(cores)
    if n_comp == 0:
        return []

    # Skip leftmost 10% of system width (clef/key/time signature area)
    x_min_music = w * 0.10
    extracted: list[ExtractedOmrNote] = []

    for cid in range(1, n_comp + 1):
        ys, xs = np.where(labeled == cid)
        if len(ys) < 6:
            continue
        bh = int(ys.max() - ys.min() + 1)
        bw = int(xs.max() - xs.min() + 1)
        cx = float(np.mean(xs))
        cy = float(np.mean(ys)) + y0

        if cx < x_min_music:
            continue
        if not (sp * 0.45 <= bh <= sp * 2.1 and sp * 0.50 <= bw <= sp * 2.6):
            continue

        half_steps = (staff.y_bottom - cy) / (sp * 0.5)
        step = int(round(half_steps))
        pitch_name = _step_to_pitch_name(step, staff.clef_type)

        # Compare pre-fill vs post-fill pixels to accurately distinguish hollow (half) vs filled (quarter)
        pre_box = band[int(ys.min()) : int(ys.max()) + 1, int(xs.min()) : int(xs.max()) + 1]
        post_box = filled_band[int(ys.min()) : int(ys.max()) + 1, int(xs.min()) : int(xs.max()) + 1]
        pre_fill = float(np.sum(pre_box))
        post_fill = float(np.sum(post_box)) + 1e-6
        hollow_ratio = pre_fill / post_fill
        dur_q = 2.0 if hollow_ratio < 0.72 else 1.0

        extracted.append(
            ExtractedOmrNote(
                x=cx,
                pitch_name=pitch_name,
                duration_quarters=dur_q,
                hand="right" if staff.clef_type == "treble" else "left",
                system_idx=system_idx,
                staff_space=sp,
            )
        )

    extracted.sort(key=lambda n: n.x)
    return extracted


def _build_musicxml_from_omr_notes(
    omr_notes: list[ExtractedOmrNote],
    title: str,
    composer: str,
    tempo_bpm: float = 92.0,
) -> bytes:
    """Build synchronized Grand-Staff MusicXML by aligning RH and LH on shared per-system x-columns."""
    sc = stream.Score()
    sc.metadata = metadata.Metadata()
    sc.metadata.title = title or "Scanned Piano Score"
    sc.metadata.composer = composer or "OMR Clean Re-Engraving"

    rh = stream.Part(id="RH")
    lh = stream.Part(id="LH")
    rh.append(clef.TrebleClef())
    lh.append(clef.BassClef())
    rh.append(key.Key("C"))
    lh.append(key.Key("C"))
    rh.append(meter.TimeSignature("4/4"))
    lh.append(meter.TimeSignature("4/4"))
    rh.append(tempo.MetronomeMark(number=tempo_bpm))

    # Group all notes across BOTH hands by shared (system_idx, x-column) scaled to staff_space
    ordered = sorted(omr_notes, key=lambda n: (n.system_idx, n.x))
    columns: list[list[ExtractedOmrNote]] = []
    for item in ordered:
        tol = max(10.0, item.staff_space * 1.15)
        if (
            columns
            and columns[-1][0].system_idx == item.system_idx
            and abs(columns[-1][0].x - item.x) <= tol
        ):
            columns[-1].append(item)
        else:
            columns.append([item])

    for col in columns:
        rh_col = [n for n in col if n.hand == "right"]
        lh_col = [n for n in col if n.hand == "left"]
        col_dur = min(n.duration_quarters for n in col)

        if not rh_col:
            rh.append(note.Rest(quarterLength=col_dur))
        elif len(rh_col) == 1:
            rh.append(note.Note(rh_col[0].pitch_name, quarterLength=col_dur))
        else:
            rh.append(chord.Chord(sorted({n.pitch_name for n in rh_col}), quarterLength=col_dur))

        if not lh_col:
            lh.append(note.Rest(quarterLength=col_dur))
        elif len(lh_col) == 1:
            lh.append(note.Note(lh_col[0].pitch_name, quarterLength=col_dur))
        else:
            lh.append(chord.Chord(sorted({n.pitch_name for n in lh_col}), quarterLength=col_dur))

    rh_m = rh.makeMeasures()
    lh_m = lh.makeMeasures()
    rh_count = len(rh_m.getElementsByClass(stream.Measure))
    lh_count = len(lh_m.getElementsByClass(stream.Measure))
    target_bars = max(1, rh_count, lh_count)
    for idx in range(rh_count, target_bars):
        m = stream.Measure(number=idx + 1)
        m.append(note.Rest(quarterLength=4.0))
        rh_m.append(m)
    for idx in range(lh_count, target_bars):
        m = stream.Measure(number=idx + 1)
        m.append(note.Rest(quarterLength=4.0))
        lh_m.append(m)

    sc.insert(0, rh_m)
    sc.insert(0, lh_m)
    return m21ToXml.GeneralObjectExporter(sc).parse()


def _make_preview_base64(img: Image.Image) -> str:
    thumb = img.copy()
    thumb.thumbnail((1100, 1400))
    buf = io.BytesIO()
    thumb.save(buf, format="JPEG", quality=78)
    return base64.b64encode(buf.getvalue()).decode("ascii")


def run_omr_pipeline(
    raw_bytes: bytes,
    filename: str = "scan.png",
    title: str = "",
    composer: str = "",
) -> OmrResult:
    """End-to-end PDF/photo optical sheet music recognition producing canonical MusicXML."""
    pages, page_notes = _load_page_images(raw_bytes, filename)
    all_notes: list[ExtractedOmrNote] = []
    total_staves = 0
    diagnostics: list[str] = list(page_notes)
    system_counter = 0

    for p_idx, page_img in enumerate(pages):
        ink = _adaptive_binarize(page_img)
        deskewed, angle = _deskew_binary(ink)
        if abs(angle) >= 0.5:
            diagnostics.append(f"Page {p_idx + 1}: auto-deskewed by {angle:+.1f}°.")
        staves = _detect_staves(deskewed)
        total_staves += len(staves)
        diagnostics.append(f"Page {p_idx + 1}: detected {len(staves)} staves.")

        pair_grand = len(staves) >= 2 and len(staves) % 2 == 0
        for s_idx, st in enumerate(staves):
            sys_id = system_counter + (s_idx // 2 if pair_grand else s_idx)
            extracted = _extract_notes_from_staff(deskewed, st, sys_id)
            all_notes.extend(extracted)
        system_counter += max(1, len(staves) // 2 if pair_grand else len(staves))

    if total_staves == 0 or not all_notes:
        raise ValueError(
            "No readable musical staves or noteheads were detected in this image/PDF. "
            "Try a sharper, well-lit photo or higher-resolution PDF scan."
        )

    confidence = round(
        min(96.0, 58.0 + min(22.0, total_staves * 5.5) + min(16.0, len(all_notes) * 0.6)), 1
    )

    xml_bytes = _build_musicxml_from_omr_notes(
        all_notes,
        title=title or filename.rsplit(".", 1)[0].replace("_", " ").replace("-", " ").title(),
        composer=composer or "OMR Re-Engraved Edition",
    )

    return OmrResult(
        musicxml_bytes=xml_bytes,
        pages_processed=len(pages),
        staves_detected=total_staves,
        notes_extracted=len(all_notes),
        confidence_score=confidence,
        preview_image_base64=_make_preview_base64(pages[0]),
        diagnostics=diagnostics,
    )


def render_synthetic_sheet_image(
    treble_steps: list[int],
    bass_steps: list[int] | None = None,
    skew_deg: float = 0.0,
    add_shadow: bool = False,
    hollow_treble_indices: set[int] | None = None,
) -> bytes:
    """Render a realistic grand-staff sheet PNG for deterministic OMR testing."""
    w, h = 1100, 620
    img = Image.new("RGB", (w, h), (250, 248, 244))
    draw = ImageDraw.Draw(img)

    sp = 16
    treble_top = 120
    bass_top = 340
    hollow_set = hollow_treble_indices or set()

    for top in (treble_top, bass_top):
        for i in range(5):
            y = top + i * sp
            draw.line([(70, y), (w - 70, y)], fill=(25, 25, 25), width=2)

    treble_bottom = treble_top + 4 * sp
    bass_bottom = bass_top + 4 * sp

    for idx, step in enumerate(treble_steps):
        cx = 175 + idx * 88
        cy = treble_bottom - step * (sp / 2.0)
        rx, ry = 10, 7
        if idx in hollow_set:
            draw.ellipse([(cx - rx, cy - ry), (cx + rx, cy + ry)], outline=(20, 20, 20), width=3)
        else:
            draw.ellipse([(cx - rx, cy - ry), (cx + rx, cy + ry)], fill=(20, 20, 20))
        draw.line([(cx + rx, cy), (cx + rx, cy - 42)], fill=(20, 20, 20), width=2)

    for idx, step in enumerate(bass_steps or []):
        cx = 175 + idx * 88
        cy = bass_bottom - step * (sp / 2.0)
        rx, ry = 10, 7
        draw.ellipse([(cx - rx, cy - ry), (cx + rx, cy + ry)], fill=(20, 20, 20))
        draw.line([(cx + rx, cy), (cx + rx, cy - 42)], fill=(20, 20, 20), width=2)

    if abs(skew_deg) > 0.05:
        img = img.rotate(skew_deg, resample=Image.Resampling.BILINEAR, fillcolor=(248, 246, 240))

    if add_shadow:
        arr = np.asarray(img, dtype=np.float32)
        grad = np.linspace(0.76, 1.0, w, dtype=np.float32)[None, :, None]
        arr = np.clip(arr * grad, 0, 255).astype(np.uint8)
        img = Image.fromarray(arr)

    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()
