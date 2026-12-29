from __future__ import annotations

import asyncio
import json
import uuid
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, File, Form, HTTPException, Request, Response, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from music21 import converter
from music21.musicxml import m21ToXml
from pydantic import BaseModel
from sqlalchemy import desc, select

from services.mir_worker.aligner import align_performance_to_score
from services.mir_worker.audio_transcriber import (
    parse_live_midi_events,
    transcribe_audio_bytes,
    transcribe_midi_bytes,
)
from services.mir_worker.grader import grade_performance
from services.mir_worker.models import PerformedNote, PerformedPedal
from services.mir_worker.score_parser import _extract_musicxml_bytes, parse_score_bytes
from services.mir_worker.synth_test_utils import audio_to_wav_bytes, synthesize_piano_audio

from .ai_proxy import forward_ai_proxy_request
from .db import (
    EditionRow,
    OverlayRow,
    PracticeSessionRow,
    WorkRow,
    get_session_factory,
    init_db_and_seed,
    serialize_edition,
    serialize_overlay,
    serialize_work,
)
from .settings_store import load_settings_masked, load_settings_raw, save_settings_raw
from .storage import storage

MAX_SHEET_UPLOAD_BYTES = 15 * 1024 * 1024  # 15 MB
MAX_AUDIO_UPLOAD_BYTES = 25 * 1024 * 1024  # 25 MB

AUDIO_MIME_BY_EXT: dict[str, str] = {
    "wav": "audio/wav",
    "webm": "audio/webm",
    "mp3": "audio/mpeg",
    "m4a": "audio/mp4",
    "ogg": "audio/ogg",
    "opus": "audio/opus",
}


async def _read_bounded_upload(upload: UploadFile, max_bytes: int) -> bytes:
    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = await upload.read(512 * 1024)
        if not chunk:
            break
        total += len(chunk)
        if total > max_bytes:
            raise HTTPException(
                status_code=413,
                detail=f"Uploaded file exceeds maximum allowed size ({max_bytes // (1024 * 1024)} MB).",
            )
        chunks.append(chunk)
    return b"".join(chunks)


def _midi_to_canonical_xml(raw_bytes: bytes) -> bytes:
    m21_score = converter.parseData(raw_bytes, format="midi")
    return m21ToXml.GeneralObjectExporter(m21_score).parse()


@asynccontextmanager
async def lifespan(_app: FastAPI):
    await init_db_and_seed()
    yield


app = FastAPI(
    title="Musix Studio API",
    version="0.1.0",
    description="Device-agnostic AI piano practice analyzer and clean sheet music studio backend.",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://127.0.0.1:5173",
        "http://localhost:5173",
        "http://127.0.0.1:4173",
        "http://localhost:4173",
        "http://127.0.0.1:8081",
        "http://localhost:8081",
    ],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


class DemoTakeRequest(BaseModel):
    editionId: str
    scenario: str = "expressive"
    genreProfile: str | None = None


class MidiAnalyzeRequest(BaseModel):
    editionId: str
    genreProfile: str | None = None
    strictness: str | None = None
    events: list[dict]


class OverlayPatchRequest(BaseModel):
    visible: bool | None = None
    itemId: str | None = None
    status: str | None = None


class PresignUploadRequest(BaseModel):
    scope: str = "practice"
    filename: str
    contentType: str = "audio/wav"


@app.get("/api/health")
async def health():
    return {
        "ok": True,
        "service": "musix-api",
        "version": "0.1.0",
        "storage": storage.active_provider_info(),
    }


@app.get("/api/settings")
async def get_settings():
    return {
        "settings": load_settings_masked(),
        "storageInfo": storage.active_provider_info(),
    }


@app.post("/api/settings")
async def update_settings(request: Request):
    body = await request.json()
    incoming = body.get("settings") if isinstance(body, dict) and "settings" in body else body
    save_settings_raw(incoming if isinstance(incoming, dict) else {})
    return {
        "ok": True,
        "settings": load_settings_masked(),
        "storageInfo": storage.active_provider_info(),
    }


@app.post("/api/ai/proxy")
async def ai_proxy(request: Request):
    body = await request.json()
    status_code, data = await forward_ai_proxy_request(body if isinstance(body, dict) else {})
    return JSONResponse(status_code=status_code, content=data)


@app.post("/api/storage/presign-upload")
async def presign_upload(req: PresignUploadRequest):
    safe_name = "".join(c for c in req.filename if c.isalnum() or c in "._-")[:80] or "upload.bin"
    prefix = "sheets/uploads" if req.scope == "sheet" else "practices/uploads"
    key = f"{prefix}/{uuid.uuid4().hex[:12]}-{safe_name}"
    try:
        return await asyncio.to_thread(storage.create_presigned_upload, key, req.contentType)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


# ------------------------------------------------------------------
# Works, Editions & Sheet Library
# ------------------------------------------------------------------


@app.get("/api/works")
async def list_works():
    factory = get_session_factory()
    async with factory() as session:
        rows = (
            await session.execute(select(WorkRow).order_by(desc(WorkRow.created_at)))
        ).scalars().all()
        return {"works": [serialize_work(w) for w in rows]}


@app.get("/api/works/{work_id}")
async def get_work(work_id: str):
    factory = get_session_factory()
    async with factory() as session:
        row = await session.get(WorkRow, work_id)
        if not row:
            raise HTTPException(status_code=404, detail="Work not found")
        return {"work": serialize_work(row)}


@app.delete("/api/works/{work_id}")
async def delete_work(work_id: str):
    factory = get_session_factory()
    async with factory() as session:
        row = await session.get(WorkRow, work_id)
        if not row:
            raise HTTPException(status_code=404, detail="Work not found")

        keys_to_delete: list[str] = []
        edition_ids = [ed.id for ed in row.editions]
        for ed in row.editions:
            keys_to_delete.append(ed.storage_key)
            if ed.source_storage_key:
                keys_to_delete.append(ed.source_storage_key)

        if edition_ids:
            sess_rows = (
                await session.execute(
                    select(PracticeSessionRow).where(PracticeSessionRow.edition_id.in_(edition_ids))
                )
            ).scalars().all()
            for sr in sess_rows:
                if sr.audio_storage_key:
                    keys_to_delete.append(sr.audio_storage_key)

        await session.delete(row)
        await session.commit()

    for key in keys_to_delete:
        await asyncio.to_thread(storage.delete_key, key)
    return {"ok": True}


@app.post("/api/sheets/upload")
async def upload_sheet(
    file: UploadFile = File(...),
    title: str = Form(""),
    composer: str = Form(""),
    editionLabel: str = Form("Uploaded Edition"),
    genreProfile: str = Form("classical"),
    workId: str = Form(""),
):
    raw_bytes = await _read_bounded_upload(file, MAX_SHEET_UPLOAD_BYTES)
    if not raw_bytes:
        raise HTTPException(status_code=400, detail="Uploaded file is empty")
    filename = file.filename or "uploaded.musicxml"
    lower = filename.lower()

    if not lower.endswith((".xml", ".musicxml", ".mxl", ".mid", ".midi")):
        raise HTTPException(
            status_code=400,
            detail="Unsupported sheet format for direct upload (use .musicxml, .xml, .mxl, or .mid; use OMR endpoint for PDF/images).",
        )

    try:
        parsed = await asyncio.to_thread(parse_score_bytes, raw_bytes, filename)
    except Exception as exc:
        raise HTTPException(status_code=422, detail=f"Failed to parse sheet music: {exc}") from exc

    if lower.endswith((".mid", ".midi")):
        canonical_xml = await asyncio.to_thread(_midi_to_canonical_xml, raw_bytes)
        source_type = "midi"
    else:
        canonical_xml = await asyncio.to_thread(_extract_musicxml_bytes, raw_bytes, filename)
        source_type = "musicxml"

    factory = get_session_factory()
    async with factory() as session:
        target_work: WorkRow | None = None
        if workId:
            target_work = await session.get(WorkRow, workId)

        if target_work is None and parsed.pitch_contour_hash:
            match_ed = (
                await session.execute(
                    select(EditionRow)
                    .where(EditionRow.pitch_contour_hash == parsed.pitch_contour_hash)
                    .limit(1)
                )
            ).scalar_one_or_none()
            if match_ed is not None:
                target_work = await session.get(WorkRow, match_ed.work_id)

        if target_work is None:
            target_work = WorkRow(
                id=f"work-{uuid.uuid4().hex[:10]}",
                title=title.strip() or parsed.title,
                composer=composer.strip() or parsed.composer,
                genre_profile=(
                    genreProfile
                    if genreProfile in ("classical", "pop_acg", "jazz", "contemporary")
                    else "classical"
                ),
                difficulty="Custom",
            )
            session.add(target_work)

        edition_id = f"ed-{uuid.uuid4().hex[:10]}"
        storage_key = f"sheets/{target_work.id}/{edition_id}/canonical.musicxml"
        await asyncio.to_thread(
            storage.put_bytes,
            storage_key,
            canonical_xml,
            "application/vnd.recordare.musicxml+xml",
        )

        edition = EditionRow(
            id=edition_id,
            work_id=target_work.id,
            label=editionLabel.strip() or "Uploaded Edition",
            source_type=source_type,
            measure_count=parsed.measure_count,
            key_signature=parsed.key_signature,
            time_signature=parsed.time_signature,
            tempo_bpm=parsed.tempo_bpm,
            has_dynamics=len(parsed.dynamics) > 0,
            has_pedal_markings=len(parsed.pedal_marks) > 0,
            qa_score=parsed.qa_score,
            qa_issues_json=json.dumps([i.to_dict() for i in parsed.qa_issues]),
            pitch_contour_hash=parsed.pitch_contour_hash,
            storage_key=storage_key,
        )
        session.add(edition)
        await session.commit()
        reloaded_work = (
            await session.execute(select(WorkRow).where(WorkRow.id == target_work.id))
        ).scalar_one()
        reloaded_ed = (
            await session.execute(select(EditionRow).where(EditionRow.id == edition.id))
        ).scalar_one()
        return {
            "work": serialize_work(reloaded_work),
            "edition": serialize_edition(reloaded_ed),
        }


@app.get("/api/editions/{edition_id}/musicxml")
async def get_edition_musicxml(edition_id: str):
    factory = get_session_factory()
    async with factory() as session:
        edition = await session.get(EditionRow, edition_id)
        if not edition:
            raise HTTPException(status_code=404, detail="Edition not found")
        try:
            xml_bytes = await asyncio.to_thread(storage.get_bytes, edition.storage_key)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail="Stored MusicXML missing") from exc
        except Exception as exc:
            raise HTTPException(status_code=502, detail=f"Storage error: {exc}") from exc
        return Response(content=xml_bytes, media_type="application/xml")


@app.patch("/api/overlays/{overlay_id}")
async def patch_overlay(overlay_id: str, req: OverlayPatchRequest):
    factory = get_session_factory()
    async with factory() as session:
        overlay = await session.get(OverlayRow, overlay_id)
        if not overlay:
            raise HTTPException(status_code=404, detail="Overlay not found")
        if req.visible is not None:
            overlay.visible = req.visible
        if req.itemId and req.status in ("proposed", "accepted", "rejected"):
            items = json.loads(overlay.items_json or "[]")
            for item in items:
                if item.get("id") == req.itemId:
                    item["status"] = req.status
            overlay.items_json = json.dumps(items)
        await session.commit()
        await session.refresh(overlay)
        return {"overlay": serialize_overlay(overlay)}


VALID_OVERLAY_TYPES = {
    "ai_pedal",
    "reference_dynamics",
    "reference_tempo",
    "score_diff",
    "fingering",
    "practice_heatmap",
}

SCAN_MIME_BY_EXT: dict[str, str] = {
    "pdf": "application/pdf",
    "png": "image/png",
    "jpg": "image/jpeg",
    "jpeg": "image/jpeg",
    "webp": "image/webp",
}


class CreateOverlayRequest(BaseModel):
    layerType: str
    name: str
    source: str = "byok_vision"
    visible: bool = True
    items: list[dict]


@app.post("/api/editions/{edition_id}/overlays")
async def create_edition_overlay(edition_id: str, req: CreateOverlayRequest):
    if req.layerType not in VALID_OVERLAY_TYPES:
        raise HTTPException(
            status_code=400,
            detail=f"Invalid layerType '{req.layerType}'. Must be one of: {', '.join(sorted(VALID_OVERLAY_TYPES))}.",
        )
    if len(req.items) > 200:
        raise HTTPException(status_code=400, detail="Overlay cannot exceed 200 items.")

    normalized_items = []
    for idx, raw in enumerate(req.items):
        if not isinstance(raw, dict):
            continue
        status_val = str(raw.get("status") or "proposed")
        if status_val not in ("proposed", "accepted", "rejected"):
            status_val = "proposed"
        normalized_items.append(
            {
                "id": str(raw.get("id") or f"ov-item-{idx + 1}")[:64],
                "measure": max(1, int(raw.get("measure") or 1)),
                "beat": max(1.0, float(raw.get("beat") or 1.0)),
                "label": str(raw.get("label") or "").strip()[:120],
                "detail": str(raw.get("detail") or "").strip()[:300],
                "confidence": float(raw["confidence"]) if raw.get("confidence") is not None else None,
                "status": status_val,
                "originalNote": raw.get("originalNote"),
                "suggestedNote": raw.get("suggestedNote"),
            }
        )

    factory = get_session_factory()
    async with factory() as session:
        edition = await session.get(EditionRow, edition_id)
        if not edition:
            raise HTTPException(status_code=404, detail="Edition not found")
        overlay = OverlayRow(
            id=f"ov-{uuid.uuid4().hex[:10]}",
            edition_id=edition_id,
            layer_type=req.layerType,
            name=req.name.strip()[:255] or "Overlay Layer",
            source=req.source.strip()[:128] or "musix",
            visible=req.visible,
            items_json=json.dumps(normalized_items),
        )
        session.add(overlay)
        await session.commit()
        await session.refresh(overlay)
        return {"overlay": serialize_overlay(overlay)}


@app.post("/api/sheets/omr-import")
async def omr_import_sheet(
    file: UploadFile = File(...),
    title: str = Form(""),
    composer: str = Form(""),
    editionLabel: str = Form("OMR Clean Re-Engraving"),
    genreProfile: str = Form("classical"),
):
    from services.mir_worker.omr_engine import run_omr_pipeline

    raw_bytes = await _read_bounded_upload(file, MAX_AUDIO_UPLOAD_BYTES)
    if not raw_bytes:
        raise HTTPException(status_code=400, detail="Uploaded scan/PDF is empty")
    filename = file.filename or "scan.png"
    lower = filename.lower()
    if not lower.endswith((".pdf", ".png", ".jpg", ".jpeg", ".webp")):
        raise HTTPException(
            status_code=400,
            detail="Unsupported OMR scan format (upload .pdf, .png, .jpg, .jpeg, or .webp).",
        )

    try:
        omr = await asyncio.to_thread(
            run_omr_pipeline, raw_bytes, filename, title.strip(), composer.strip()
        )
        parsed = await asyncio.to_thread(
            parse_score_bytes, omr.musicxml_bytes, f"{title or filename}.musicxml"
        )
    except Exception as exc:
        raise HTTPException(status_code=422, detail=f"OMR processing failed: {exc}") from exc

    source_type = "pdf_omr" if lower.endswith(".pdf") else "image_omr"
    work_id = f"work-{uuid.uuid4().hex[:10]}"
    edition_id = f"ed-{uuid.uuid4().hex[:10]}"
    xml_key = f"sheets/{work_id}/{edition_id}/canonical.musicxml"
    scan_ext = Path(lower).suffix.lstrip(".") or "png"
    scan_key = f"sheets/{work_id}/{edition_id}/source.{scan_ext}"
    scan_mime = SCAN_MIME_BY_EXT.get(scan_ext, "application/octet-stream")

    written_keys: list[str] = []
    try:
        await asyncio.to_thread(
            storage.put_bytes,
            xml_key,
            omr.musicxml_bytes,
            "application/vnd.recordare.musicxml+xml",
        )
        written_keys.append(xml_key)
        await asyncio.to_thread(storage.put_bytes, scan_key, raw_bytes, scan_mime)
        written_keys.append(scan_key)

        factory = get_session_factory()
        async with factory() as session:
            work = WorkRow(
                id=work_id,
                title=title.strip() or parsed.title,
                composer=composer.strip() or parsed.composer,
                genre_profile=(
                    genreProfile
                    if genreProfile in ("classical", "pop_acg", "jazz", "contemporary")
                    else "classical"
                ),
                difficulty="OMR Import",
            )
            session.add(work)

            edition = EditionRow(
                id=edition_id,
                work_id=work.id,
                label=editionLabel.strip() or "OMR Clean Re-Engraving",
                source_type=source_type,
                measure_count=parsed.measure_count,
                key_signature=parsed.key_signature,
                time_signature=parsed.time_signature,
                tempo_bpm=parsed.tempo_bpm,
                has_dynamics=len(parsed.dynamics) > 0,
                has_pedal_markings=len(parsed.pedal_marks) > 0,
                qa_score=parsed.qa_score,
                qa_issues_json=json.dumps([i.to_dict() for i in parsed.qa_issues]),
                pitch_contour_hash=parsed.pitch_contour_hash,
                storage_key=xml_key,
                source_storage_key=scan_key,
            )
            session.add(edition)
            await session.commit()
            reloaded_work = (
                await session.execute(select(WorkRow).where(WorkRow.id == work.id))
            ).scalar_one()
            reloaded_ed = (
                await session.execute(select(EditionRow).where(EditionRow.id == edition.id))
            ).scalar_one()
    except Exception:
        for k in written_keys:
            await asyncio.to_thread(storage.delete_key, k)
        raise

    return {
        "work": serialize_work(reloaded_work),
        "edition": serialize_edition(reloaded_ed),
        "omr": {
            "pagesProcessed": omr.pages_processed,
            "stavesDetected": omr.staves_detected,
            "notesExtracted": omr.notes_extracted,
            "confidenceScore": omr.confidence_score,
            "previewImageBase64": omr.preview_image_base64,
            "diagnostics": omr.diagnostics,
        },
    }


@app.get("/api/practice/trends")
async def practice_trends(editionId: str | None = None):
    factory = get_session_factory()
    async with factory() as session:
        # Query newest 100 sessions DESC, then reverse chronologically so newest takes are never dropped
        stmt = select(PracticeSessionRow).order_by(desc(PracticeSessionRow.created_at))
        if editionId:
            stmt = stmt.where(PracticeSessionRow.edition_id == editionId)
        rows = list(reversed((await session.execute(stmt.limit(100))).scalars().all()))

        points = []
        for r in rows:
            rep = json.loads(r.report_json)
            sc = rep.get("scores", {})
            points.append(
                {
                    "sessionId": r.id,
                    "editionId": r.edition_id,
                    "workTitle": rep.get("workTitle", "Untitled"),
                    "createdAt": r.created_at.isoformat(),
                    "overall": float(sc.get("overall", r.overall_score)),
                    "pitch": float(sc.get("pitch", 0)),
                    "rhythm": float(sc.get("rhythm", 0)),
                    "dynamics": float(sc.get("dynamics", 0)),
                    "pedal": float(sc.get("pedal", 0)),
                }
            )

        delta_overall = (
            round(points[-1]["overall"] - points[0]["overall"], 1) if len(points) >= 2 else 0.0
        )
        avg_overall = (
            round(sum(p["overall"] for p in points) / len(points), 1) if points else 0.0
        )
        return {
            "points": points,
            "summary": {
                "totalSessions": len(points),
                "averageOverall": avg_overall,
                "latestOverall": points[-1]["overall"] if points else 0.0,
                "deltaOverall": delta_overall,
            },
        }


# ------------------------------------------------------------------
# Practice Analysis & Sessions
# ------------------------------------------------------------------


async def _run_and_persist_analysis(
    edition_id: str,
    performed_notes: list[PerformedNote],
    pedals: list[PerformedPedal],
    duration_sec: float,
    input_source: str,
    genre_profile: str | None = None,
    strictness: str | None = None,
    audio_bytes: bytes | None = None,
    audio_ext: str = "wav",
) -> dict:
    factory = get_session_factory()
    async with factory() as session:
        edition = await session.get(EditionRow, edition_id)
        if not edition:
            raise HTTPException(status_code=404, detail="Edition not found")
        work = await session.get(WorkRow, edition.work_id)
        try:
            xml_bytes = await asyncio.to_thread(storage.get_bytes, edition.storage_key)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail="Stored MusicXML missing") from exc
        except Exception as exc:
            raise HTTPException(status_code=502, detail=f"Storage read error: {exc}") from exc

        parsed = await asyncio.to_thread(
            parse_score_bytes, xml_bytes, f"{work.title if work else edition.id}.musicxml"
        )

        settings = load_settings_raw()
        effective_genre = genre_profile or (work.genre_profile if work else "classical")
        if effective_genre not in ("classical", "pop_acg", "jazz", "contemporary"):
            effective_genre = "classical"
        effective_strictness = strictness or settings["coach"].get("strictness", "balanced")

        session_id = f"sess-{uuid.uuid4().hex[:10]}"

        def _align_and_grade() -> dict:
            alignment = align_performance_to_score(parsed, performed_notes)
            return grade_performance(
                session_id=session_id,
                edition_id=edition_id,
                score=parsed,
                alignment=alignment,
                performed_notes=performed_notes,
                pedals=pedals,
                duration_sec=duration_sec,
                genre_profile=effective_genre,  # type: ignore[arg-type]
                input_source=input_source,
                strictness=effective_strictness,
            )

        report = await asyncio.to_thread(_align_and_grade)

        audio_key: str | None = None
        if audio_bytes:
            clean_ext = audio_ext if audio_ext in AUDIO_MIME_BY_EXT else "wav"
            audio_key = f"practices/{edition_id}/{session_id}/audio.{clean_ext}"
            content_type = AUDIO_MIME_BY_EXT[clean_ext]
            await asyncio.to_thread(storage.put_bytes, audio_key, audio_bytes, content_type)

        row = PracticeSessionRow(
            id=session_id,
            edition_id=edition_id,
            genre_profile=effective_genre,
            input_source=input_source,
            overall_score=float(report["scores"]["overall"]),
            duration_sec=float(duration_sec),
            audio_storage_key=audio_key,
            report_json=json.dumps(report),
        )
        session.add(row)
        await session.commit()

        return {
            "session": {
                "id": session_id,
                "editionId": edition_id,
                "workTitle": work.title if work else parsed.title,
                "editionLabel": edition.label,
                "genreProfile": effective_genre,
                "inputSource": input_source,
                "overallScore": report["scores"]["overall"],
                "scores": report["scores"],
                "durationSec": report["durationSec"],
                "audioUrl": f"/api/practice/sessions/{session_id}/audio" if audio_key else None,
                "createdAt": row.created_at.isoformat(),
                "report": report,
            }
        }


@app.post("/api/practice/analyze")
async def analyze_practice_file(
    file: UploadFile = File(...),
    editionId: str = Form(...),
    genreProfile: str = Form(""),
    strictness: str = Form(""),
    inputSource: str = Form("audio_upload"),
):
    raw_bytes = await _read_bounded_upload(file, MAX_AUDIO_UPLOAD_BYTES)
    if not raw_bytes:
        raise HTTPException(status_code=400, detail="Practice recording is empty")
    filename = file.filename or "take.wav"
    lower = filename.lower()

    try:
        if lower.endswith((".mid", ".midi")):
            notes, pedals, duration_sec = await asyncio.to_thread(transcribe_midi_bytes, raw_bytes)
            src = "midi_upload"
            audio_ext = "mid"
            replay_bytes = None
        else:
            notes, pedals, duration_sec = await asyncio.to_thread(
                transcribe_audio_bytes, raw_bytes, filename
            )
            src = inputSource if inputSource in ("audio_mic", "audio_upload") else "audio_upload"
            ext = Path(lower).suffix.lstrip(".")
            audio_ext = ext if ext in AUDIO_MIME_BY_EXT else "wav"
            replay_bytes = raw_bytes
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    return await _run_and_persist_analysis(
        edition_id=editionId,
        performed_notes=notes,
        pedals=pedals,
        duration_sec=duration_sec,
        input_source=src,
        genre_profile=genreProfile or None,
        strictness=strictness or None,
        audio_bytes=replay_bytes,
        audio_ext=audio_ext,
    )


@app.post("/api/practice/analyze-midi")
async def analyze_live_midi(req: MidiAnalyzeRequest):
    notes, pedals, duration_sec = parse_live_midi_events(req.events)
    if not notes:
        raise HTTPException(status_code=400, detail="No MIDI note events captured")

    def _synth_wav() -> bytes:
        audio, sr = synthesize_piano_audio(notes, pedals=pedals, sample_rate=22050)
        return audio_to_wav_bytes(audio, sr)

    wav_bytes = await asyncio.to_thread(_synth_wav)
    return await _run_and_persist_analysis(
        edition_id=req.editionId,
        performed_notes=notes,
        pedals=pedals,
        duration_sec=duration_sec,
        input_source="midi_live",
        genre_profile=req.genreProfile,
        strictness=req.strictness,
        audio_bytes=wav_bytes,
        audio_ext="wav",
    )


@app.post("/api/practice/demo-take")
async def generate_demo_practice_take(req: DemoTakeRequest):
    """Synthesize a real audio piano take and run the full unassisted acoustic MIR pipeline."""
    factory = get_session_factory()
    async with factory() as session:
        edition = await session.get(EditionRow, req.editionId)
        if not edition:
            raise HTTPException(status_code=404, detail="Edition not found")
        try:
            xml_bytes = await asyncio.to_thread(storage.get_bytes, edition.storage_key)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail="Stored MusicXML missing") from exc
        score = await asyncio.to_thread(parse_score_bytes, xml_bytes, f"{edition.id}.musicxml")

    def _synth_and_transcribe() -> tuple[bytes, list[PerformedNote], list[PerformedPedal], float]:
        sec_per_q = 60.0 / max(40.0, score.tempo_bpm)
        perf_notes: list[PerformedNote] = []
        for n in score.notes:
            onset = n.offset_quarters * sec_per_q + 0.15
            dur = n.duration_quarters * sec_per_q * (
                0.42 if "staccato" in n.articulations else 0.90
            )
            midi = n.midi
            if (
                req.scenario == "wrong_notes"
                and n.is_melody
                and n.measure in (3, 5)
                and abs(n.beat - 1.0) < 0.2
            ):
                midi = n.midi + 1
            if req.scenario == "flat_dynamics":
                vel = 64.0
            else:
                vel = 36.0 + n.expected_velocity_norm * 70.0 + (10.0 if n.is_melody else 0.0)
                vel = max(22.0, min(118.0, vel))
            perf_notes.append(
                PerformedNote(midi=midi, onset_sec=onset, offset_sec=onset + dur, velocity=vel)
            )

        sec_per_m = sec_per_q * 4.0
        if req.scenario == "blurred_pedal":
            pedals = [
                PerformedPedal(
                    onset_sec=0.12, offset_sec=max(4.0, score.measure_count * sec_per_m), depth=1.0
                )
            ]
        else:
            pedals = [
                PerformedPedal(
                    onset_sec=0.20 + m * sec_per_m,
                    offset_sec=0.17 + (m + 1) * sec_per_m,
                    depth=0.9,
                )
                for m in range(max(1, score.measure_count - 1))
            ]

        audio, sr = synthesize_piano_audio(perf_notes, pedals=pedals, sample_rate=22050)
        wav_bytes = audio_to_wav_bytes(audio, sr)
        # Pure acoustic transcription — ZERO ground-truth pedal substitution
        trans_notes, trans_pedals, dur_sec = transcribe_audio_bytes(wav_bytes, "demo.wav")
        return wav_bytes, trans_notes, trans_pedals, dur_sec

    wav_bytes, trans_notes, trans_pedals, dur_sec = await asyncio.to_thread(_synth_and_transcribe)

    return await _run_and_persist_analysis(
        edition_id=req.editionId,
        performed_notes=trans_notes,
        pedals=trans_pedals,
        duration_sec=dur_sec,
        input_source="audio_mic",
        genre_profile=req.genreProfile,
        audio_bytes=wav_bytes,
        audio_ext="wav",
    )


@app.get("/api/practice/sessions")
async def list_sessions(editionId: str | None = None):
    factory = get_session_factory()
    async with factory() as session:
        stmt = select(PracticeSessionRow).order_by(desc(PracticeSessionRow.created_at))
        if editionId:
            stmt = stmt.where(PracticeSessionRow.edition_id == editionId)
        rows = (await session.execute(stmt.limit(50))).scalars().all()
        out = []
        for r in rows:
            rep = json.loads(r.report_json)
            ed = r.edition
            out.append(
                {
                    "id": r.id,
                    "editionId": r.edition_id,
                    "workTitle": rep.get("workTitle", "Untitled"),
                    "editionLabel": ed.label if ed else "Edition",
                    "genreProfile": r.genre_profile,
                    "inputSource": r.input_source,
                    "overallScore": r.overall_score,
                    "scores": rep.get("scores", {}),
                    "durationSec": r.duration_sec,
                    "audioUrl": f"/api/practice/sessions/{r.id}/audio"
                    if r.audio_storage_key
                    else None,
                    "createdAt": r.created_at.isoformat(),
                    "report": rep,
                }
            )
        return {"sessions": out}


@app.get("/api/practice/sessions/{session_id}/audio")
async def get_session_audio(session_id: str):
    factory = get_session_factory()
    async with factory() as session:
        row = await session.get(PracticeSessionRow, session_id)
        if not row or not row.audio_storage_key:
            raise HTTPException(status_code=404, detail="Session audio not found")
        try:
            data = await asyncio.to_thread(storage.get_bytes, row.audio_storage_key)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail="Audio object missing") from exc
        ext = Path(row.audio_storage_key).suffix.lstrip(".").lower()
        media = AUDIO_MIME_BY_EXT.get(ext, "audio/wav")
        return Response(content=data, media_type=media)


@app.delete("/api/practice/sessions/{session_id}")
async def delete_session(session_id: str):
    factory = get_session_factory()
    async with factory() as session:
        row = await session.get(PracticeSessionRow, session_id)
        if not row:
            raise HTTPException(status_code=404, detail="Session not found")
        audio_key = row.audio_storage_key
        await session.delete(row)
        await session.commit()
    if audio_key:
        await asyncio.to_thread(storage.delete_key, audio_key)
    return {"ok": True}
