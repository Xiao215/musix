from __future__ import annotations

import asyncio
import json
import uuid
import wave
from collections import OrderedDict
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, File, Form, HTTPException, Request, Response, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from music21 import converter
from music21.musicxml import m21ToXml
from pydantic import BaseModel, Field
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

ALLOWED_AUDIO_MIDI_EXTS = set(AUDIO_MIME_BY_EXT.keys()) | {"mid", "midi"}
_DECODE_ERRORS = (ValueError, EOFError, OSError, KeyError, RuntimeError, wave.Error)

# Bounded LRU cache for synthesized studio reference WAVs keyed by (edition_id, storage_key)
_REFERENCE_AUDIO_CACHE: OrderedDict[tuple[str, str], bytes] = OrderedDict()
_MAX_REF_AUDIO_CACHE = 16


def _validate_audio_or_midi_upload(filename: str, raw_bytes: bytes) -> str:
    if not raw_bytes:
        raise HTTPException(status_code=400, detail="Uploaded audio/MIDI file is empty.")
    ext = Path(filename.lower()).suffix.lstrip(".")
    if ext not in ALLOWED_AUDIO_MIDI_EXTS:
        raise HTTPException(
            status_code=400,
            detail=(
                f"Unsupported audio/MIDI format '.{ext or 'unknown'}'. "
                f"Supported formats: {', '.join(sorted(ALLOWED_AUDIO_MIDI_EXTS))}."
            ),
        )
    return ext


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
    bulkStatus: str | None = None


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
        target_work_id = target_work.id
        session.add(edition)
        await session.commit()
        session.expire_all()
        reloaded_work = (
            await session.execute(select(WorkRow).where(WorkRow.id == target_work_id))
        ).scalar_one()
        reloaded_ed = (
            await session.execute(select(EditionRow).where(EditionRow.id == edition_id))
        ).scalar_one()
        return {
            "work": serialize_work(reloaded_work),
            "edition": serialize_edition(reloaded_ed),
        }


@app.get("/api/editions/{edition_id}/musicxml")
async def get_edition_musicxml(edition_id: str, download: bool = False):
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
            raise HTTPException(status_code=502, detail=f"Storage error: {exc}") from exc
        headers = {}
        if download:
            base = (work.title if work else edition.label) or edition.id
            safe = "".join(c if c.isalnum() or c in "._-" else "_" for c in base).strip("_")[:64] or "score"
            headers["Content-Disposition"] = f'attachment; filename="{safe}.musicxml"'
        return Response(content=xml_bytes, media_type="application/xml", headers=headers)


@app.patch("/api/overlays/{overlay_id}")
async def patch_overlay(overlay_id: str, req: OverlayPatchRequest):
    factory = get_session_factory()
    async with factory() as session:
        overlay = await session.get(OverlayRow, overlay_id)
        if not overlay:
            raise HTTPException(status_code=404, detail="Overlay not found")
        if req.visible is not None:
            overlay.visible = req.visible
        if req.bulkStatus in ("accepted", "rejected"):
            items = json.loads(overlay.items_json or "[]")
            for item in items:
                if (item.get("status") or "proposed") == "proposed":
                    item["status"] = req.bulkStatus
            overlay.items_json = json.dumps(items)
        elif req.itemId and req.status in ("proposed", "accepted", "rejected"):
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
            session.expire_all()
            reloaded_work = (
                await session.execute(select(WorkRow).where(WorkRow.id == work_id))
            ).scalar_one()
            reloaded_ed = (
                await session.execute(select(EditionRow).where(EditionRow.id == edition_id))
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
    filename = file.filename or "take.wav"
    ext = _validate_audio_or_midi_upload(filename, raw_bytes)

    try:
        if ext in ("mid", "midi"):
            notes, pedals, duration_sec = await asyncio.to_thread(transcribe_midi_bytes, raw_bytes)
            src = "midi_upload"
            audio_ext = "mid"
            replay_bytes = None
        else:
            notes, pedals, duration_sec = await asyncio.to_thread(
                transcribe_audio_bytes, raw_bytes, filename
            )
            src = inputSource if inputSource in ("audio_mic", "audio_upload") else "audio_upload"
            audio_ext = ext if ext in AUDIO_MIME_BY_EXT else "wav"
            replay_bytes = raw_bytes
    except _DECODE_ERRORS as exc:
        raise HTTPException(status_code=422, detail=f"Could not decode audio/MIDI: {exc}") from exc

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

        beats_per_bar = (
            score.measures[0].expected_quarters
            if score.measures and score.measures[0].expected_quarters > 0
            else 4.0
        )
        sec_per_m = sec_per_q * beats_per_bar
        if req.scenario == "blurred_pedal":
            pedals = [
                PerformedPedal(
                    onset_sec=0.12, offset_sec=max(4.0, score.measure_count * sec_per_m), depth=1.0
                )
            ]
        elif score.pedal_marks:
            pedals = [
                PerformedPedal(
                    onset_sec=pm.offset_start_quarters * sec_per_q + 0.18,
                    offset_sec=max(
                        pm.offset_start_quarters * sec_per_q + 0.45,
                        pm.offset_end_quarters * sec_per_q + 0.12,
                    ),
                    depth=0.9,
                )
                for pm in score.pedal_marks
            ]
        else:
            pedals = []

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


def _range_audio_response(
    data: bytes,
    media_type: str,
    request: Request,
    cache_control: str = "private, no-cache",
) -> Response:
    """Serve audio bytes with full HTTP Range / 206 Partial Content support so browser seeking is instant and reliable."""
    total = len(data)
    base_headers = {
        "Accept-Ranges": "bytes",
        "Cache-Control": cache_control,
    }
    range_header = request.headers.get("range") or request.headers.get("Range")
    if not range_header or not range_header.lower().startswith("bytes=") or total == 0:
        return Response(content=data, media_type=media_type, headers=base_headers)

    spec = range_header.split("=", 1)[1].split(",", 1)[0].strip()
    start_s, _, end_s = spec.partition("-")
    try:
        if start_s == "":
            suffix_len = int(end_s)
            start = max(0, total - suffix_len)
            end = total - 1
        else:
            start = int(start_s)
            end = int(end_s) if end_s else total - 1
    except ValueError:
        return Response(content=data, media_type=media_type, headers=base_headers)

    if start < 0 or start >= total or end < start:
        return Response(
            status_code=416,
            headers={**base_headers, "Content-Range": f"bytes */{total}"},
        )
    end = min(end, total - 1)
    chunk = data[start : end + 1]
    return Response(
        content=chunk,
        status_code=206,
        media_type=media_type,
        headers={
            **base_headers,
            "Content-Range": f"bytes {start}-{end}/{total}",
            "Content-Length": str(len(chunk)),
        },
    )


@app.get("/api/practice/sessions/{session_id}/audio")
async def get_session_audio(session_id: str, request: Request):
    factory = get_session_factory()
    async with factory() as session:
        row = await session.get(PracticeSessionRow, session_id)
        if not row or not row.audio_storage_key:
            raise HTTPException(status_code=404, detail="Session audio not found")
        try:
            data = await asyncio.to_thread(storage.get_bytes, row.audio_storage_key)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail="Audio object missing") from exc
        except Exception as exc:
            raise HTTPException(status_code=502, detail=f"Storage error: {exc}") from exc
        ext = Path(row.audio_storage_key).suffix.lstrip(".").lower()
        media = AUDIO_MIME_BY_EXT.get(ext, "audio/wav")
        return _range_audio_response(data, media, request, cache_control="private, max-age=3600")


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


# ------------------------------------------------------------------
# Phase 3 & 5: Reference Audio A/B, Preview Plan, Auto-Annotate, Audio Refinement, Drafting & Catalog
# ------------------------------------------------------------------


def _synthesize_clean_reference_for_score(
    score,
) -> tuple[bytes, list[PerformedNote], list[PerformedPedal]]:
    sec_per_q = 60.0 / max(40.0, score.tempo_bpm)
    perf_notes: list[PerformedNote] = []
    for n in score.notes:
        onset = n.offset_quarters * sec_per_q + 0.12
        dur = n.duration_quarters * sec_per_q * (0.45 if "staccato" in n.articulations else 0.90)
        vel = 36.0 + n.expected_velocity_norm * 70.0 + (10.0 if n.is_melody else 0.0)
        vel = max(24.0, min(118.0, vel))
        perf_notes.append(
            PerformedNote(midi=n.midi, onset_sec=onset, offset_sec=onset + dur, velocity=vel)
        )
    pedals: list[PerformedPedal] = []
    if score.pedal_marks:
        for pm in score.pedal_marks:
            pedals.append(
                PerformedPedal(
                    onset_sec=pm.offset_start_quarters * sec_per_q + 0.16,
                    offset_sec=max(
                        pm.offset_start_quarters * sec_per_q + 0.45,
                        pm.offset_end_quarters * sec_per_q + 0.10,
                    ),
                    depth=0.9,
                )
            )
    audio, sr = synthesize_piano_audio(perf_notes, pedals=pedals, sample_rate=22050)
    return audio_to_wav_bytes(audio, sr), perf_notes, pedals


def _overlay_cache_signature(overlays: list[dict]) -> str:
    parts: list[str] = []
    for ov in overlays:
        if not ov.get("visible", True):
            continue
        items_sig = ",".join(
            f"{it.get('id')}:{it.get('status', 'proposed')}"
            for it in (ov.get("items") or [])
        )
        parts.append(f"{ov.get('id')}:{ov.get('layerType')}:{items_sig}")
    return "|".join(sorted(parts))


@app.get("/api/editions/{edition_id}/preview-plan")
async def get_edition_preview_plan(
    edition_id: str,
    hands: str = "both",
    applyOverlays: bool = True,
):
    """Return exact measure timings, chord symbols, dynamic contour, and pedal status for synced live score preview."""
    from services.mir_worker.piano_synth import build_preview_plan

    clean_hands = hands if hands in ("both", "right", "left") else "both"
    factory = get_session_factory()
    async with factory() as session:
        edition = await session.get(EditionRow, edition_id)
        if not edition:
            raise HTTPException(status_code=404, detail="Edition not found")
        work = await session.get(WorkRow, edition.work_id)
        overlays = [serialize_overlay(ov) for ov in edition.overlays]
        genre = work.genre_profile if work else "classical"
        try:
            xml_bytes = await asyncio.to_thread(storage.get_bytes, edition.storage_key)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail="Stored MusicXML missing") from exc
        except Exception as exc:
            raise HTTPException(status_code=502, detail=f"Storage error: {exc}") from exc

    def _plan():
        parsed = parse_score_bytes(xml_bytes, f"{edition_id}.musicxml")
        plan = build_preview_plan(
            parsed,
            overlays=overlays,
            hands=clean_hands,
            apply_overlays=applyOverlays,
            genre_profile=genre,
        )
        return parsed, plan

    try:
        parsed, plan = await asyncio.to_thread(_plan)
    except Exception as exc:
        raise HTTPException(status_code=422, detail=f"Unable to build preview plan: {exc}") from exc

    return {
        "editionId": edition_id,
        "hands": clean_hands,
        "applyOverlays": applyOverlays,
        "durationSec": round(plan.duration_sec, 3),
        "keySignature": parsed.key_signature,
        "timeSignature": parsed.time_signature,
        "tempoBpm": parsed.tempo_bpm,
        "usedOverlayPedals": plan.used_overlay_pedals,
        "usedOverlayDynamics": plan.used_overlay_dynamics,
        "usedOverlayTempos": plan.used_overlay_tempos,
        "measureTimings": [mt.to_dict() for mt in plan.measure_timings],
    }


@app.get("/api/editions/{edition_id}/reference-audio")
async def get_edition_reference_audio(
    edition_id: str,
    request: Request,
    hands: str = "both",
    applyOverlays: bool = True,
):
    """Synthesize (and LRU-cache) an expressive concert-piano preview WAV with HTTP Range seeking and no-cache invalidation."""
    from services.mir_worker.piano_synth import build_preview_plan, synthesize_expressive_piano_wav

    clean_hands = hands if hands in ("both", "right", "left") else "both"
    factory = get_session_factory()
    async with factory() as session:
        edition = await session.get(EditionRow, edition_id)
        if not edition:
            raise HTTPException(status_code=404, detail="Edition not found")
        work = await session.get(WorkRow, edition.work_id)
        overlays = [serialize_overlay(ov) for ov in edition.overlays]
        genre = work.genre_profile if work else "classical"
        ov_sig = _overlay_cache_signature(overlays) if applyOverlays else "raw"
        cache_key = (
            edition.id,
            f"{edition.storage_key}:{clean_hands}:{int(applyOverlays)}:{ov_sig}",
        )
        cached = _REFERENCE_AUDIO_CACHE.get(cache_key)
        if cached is not None:
            _REFERENCE_AUDIO_CACHE.move_to_end(cache_key)
            return _range_audio_response(cached, "audio/wav", request, cache_control="private, no-cache")
        try:
            xml_bytes = await asyncio.to_thread(storage.get_bytes, edition.storage_key)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail="Stored MusicXML missing") from exc
        except Exception as exc:
            raise HTTPException(status_code=502, detail=f"Storage error: {exc}") from exc

    def _build() -> bytes:
        parsed = parse_score_bytes(xml_bytes, f"{edition_id}.musicxml")
        plan = build_preview_plan(
            parsed,
            overlays=overlays,
            hands=clean_hands,
            apply_overlays=applyOverlays,
            genre_profile=genre,
        )
        return synthesize_expressive_piano_wav(plan, sample_rate=22050)

    try:
        wav_bytes = await asyncio.to_thread(_build)
    except Exception as exc:
        raise HTTPException(status_code=422, detail=f"Unable to synthesize preview audio: {exc}") from exc

    _REFERENCE_AUDIO_CACHE[cache_key] = wav_bytes
    while len(_REFERENCE_AUDIO_CACHE) > _MAX_REF_AUDIO_CACHE:
        _REFERENCE_AUDIO_CACHE.popitem(last=False)
    return _range_audio_response(wav_bytes, "audio/wav", request, cache_control="private, no-cache")


class AutoAnnotateRequest(BaseModel):
    genreProfile: str | None = None


@app.post("/api/sheets/{edition_id}/auto-annotate")
async def auto_annotate_sheet_edition(
    edition_id: str,
    req: AutoAnnotateRequest | None = None,
):
    """Run music-theory & harmonic analysis to add style-appropriate sustain pedal, dynamics, rubato, and fingering overlays."""
    from services.mir_worker.sheet_annotator import auto_annotate_score

    factory = get_session_factory()
    async with factory() as session:
        edition = await session.get(EditionRow, edition_id)
        if not edition:
            raise HTTPException(status_code=404, detail="Edition not found")
        work = await session.get(WorkRow, edition.work_id)
        genre = (
            req.genreProfile
            if req and req.genreProfile in ("classical", "pop_acg", "jazz", "contemporary")
            else (work.genre_profile if work else "classical")
        )
        try:
            xml_bytes = await asyncio.to_thread(storage.get_bytes, edition.storage_key)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail="Stored MusicXML missing") from exc
        except Exception as exc:
            raise HTTPException(status_code=502, detail=f"Storage error: {exc}") from exc

    def _run_auto():
        parsed = parse_score_bytes(xml_bytes, f"{edition_id}.musicxml")
        return auto_annotate_score(parsed, xml_bytes, genre_profile=genre)  # type: ignore[arg-type]

    try:
        result = await asyncio.to_thread(_run_auto)
    except Exception as exc:
        raise HTTPException(status_code=422, detail=f"Auto-annotation failed: {exc}") from exc
    source_tag = f"auto_theory:{genre}"
    layer_specs = [
        ("ai_pedal", "Smart Harmonic Pedal", result.ai_pedals),
        ("reference_dynamics", "Phrase-Arc Dynamics", result.reference_dynamics),
        ("reference_tempo", "Expressive Rubato & Breathing", result.reference_tempo),
        ("fingering", "Leap & Apex Fingering Hints", result.fingerings),
    ]

    async with factory() as session:
        ed = await session.get(EditionRow, edition_id)
        if not ed:
            raise HTTPException(status_code=404, detail="Edition not found")
        existing_ovs = (
            await session.execute(select(OverlayRow).where(OverlayRow.edition_id == edition_id))
        ).scalars().all()
        for ov in existing_ovs:
            if ov.source.startswith("auto_theory:"):
                await session.delete(ov)

        for l_type, l_name, items in layer_specs:
            if not items:
                continue
            ov = OverlayRow(
                id=f"ov-{uuid.uuid4().hex[:10]}",
                edition_id=edition_id,
                layer_type=l_type,
                name=l_name,
                source=source_tag,
                visible=True,
                items_json=json.dumps(items),
            )
            session.add(ov)

        await session.commit()
        session.expire_all()
        reloaded_ed = (
            await session.execute(select(EditionRow).where(EditionRow.id == edition_id))
        ).scalar_one()

    return {
        "edition": serialize_edition(reloaded_ed),
        "pedalingStyle": result.pedaling_style,
        "rationale": result.rationale,
        "beforeQuality": result.before_quality,
        "projectedAfterQuality": result.projected_after_quality,
        "summary": {
            "aiPedals": len(result.ai_pedals),
            "referenceDynamics": len(result.reference_dynamics),
            "referenceTempo": len(result.reference_tempo),
            "fingerings": len(result.fingerings),
        },
    }


@app.post("/api/sheets/{edition_id}/judge")
async def judge_sheet_edition(
    edition_id: str,
    file: UploadFile | None = File(default=None),
):
    """Evaluate a sheet edition's engraving cleanliness, expressive detail, playability, and optional audio fidelity."""
    from services.mir_worker.score_refiner import judge_sheet_quality

    factory = get_session_factory()
    async with factory() as session:
        edition = await session.get(EditionRow, edition_id)
        if not edition:
            raise HTTPException(status_code=404, detail="Edition not found")
        try:
            xml_bytes = await asyncio.to_thread(storage.get_bytes, edition.storage_key)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail="Stored MusicXML missing") from exc

    ref_bytes: bytes | None = None
    ref_filename = ""
    ref_ext = ""
    if file is not None and (file.filename or ""):
        ref_bytes = await _read_bounded_upload(file, MAX_AUDIO_UPLOAD_BYTES)
        ref_filename = file.filename or "reference.wav"
        ref_ext = _validate_audio_or_midi_upload(ref_filename, ref_bytes)

    def _run_judge() -> dict:
        parsed = parse_score_bytes(xml_bytes, f"{edition_id}.musicxml")
        ref_notes = None
        ref_pedals = None
        ref_dur = None
        if ref_bytes is not None:
            if ref_ext in ("mid", "midi"):
                ref_notes, ref_pedals, ref_dur = transcribe_midi_bytes(ref_bytes)
            else:
                ref_notes, ref_pedals, ref_dur = transcribe_audio_bytes(ref_bytes, ref_filename)
        return judge_sheet_quality(
            parsed,
            reference_notes=ref_notes,
            reference_pedals=ref_pedals,
            reference_duration_sec=ref_dur,
        )

    try:
        report = await asyncio.to_thread(_run_judge)
    except _DECODE_ERRORS as exc:
        raise HTTPException(status_code=422, detail=f"Could not decode reference audio/MIDI: {exc}") from exc

    return {"editionId": edition_id, "quality": report}


@app.post("/api/sheets/{edition_id}/refine-from-audio")
async def refine_sheet_from_audio(
    edition_id: str,
    file: UploadFile | None = File(default=None),
    demoReference: str = Form(""),
):
    """Align reference piano audio/MIDI to an edition and persist AI Pedal, Dynamics, Tempo, and Score Diff overlays."""
    from services.mir_worker.sample_scores import build_lyric_etude_musicxml
    from services.mir_worker.score_refiner import refine_score_with_audio

    factory = get_session_factory()
    async with factory() as session:
        edition = await session.get(EditionRow, edition_id)
        if not edition:
            raise HTTPException(status_code=404, detail="Edition not found")
        ed_label = edition.label
        ed_source_type = edition.source_type
        ed_source_key = edition.source_storage_key
        try:
            xml_bytes = await asyncio.to_thread(storage.get_bytes, edition.storage_key)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail="Stored MusicXML missing") from exc

    ref_bytes: bytes | None = None
    ref_filename = "reference.wav"
    ref_ext = ""
    if file is not None and (file.filename or ""):
        ref_bytes = await _read_bounded_upload(file, MAX_AUDIO_UPLOAD_BYTES)
        ref_filename = file.filename or "reference.wav"
        ref_ext = _validate_audio_or_midi_upload(ref_filename, ref_bytes)

    demo_mode = demoReference.strip().lower()
    if ref_bytes is None and demo_mode not in ("true", "1", "yes", "clean_lyric"):
        raise HTTPException(
            status_code=400,
            detail="Upload a reference piano audio/MIDI file or set demoReference=true.",
        )

    stored_audio_bytes: bytes | None = None
    stored_audio_ext = ""
    if ref_bytes is None and ed_source_type == "audio_draft" and ed_source_key:
        ext = Path(ed_source_key.lower()).suffix.lstrip(".")
        if ext in ALLOWED_AUDIO_MIDI_EXTS:
            try:
                stored_audio_bytes = await asyncio.to_thread(storage.get_bytes, ed_source_key)
                stored_audio_ext = ext
            except Exception:
                stored_audio_bytes = None

    def _run_refinement():
        parsed = parse_score_bytes(xml_bytes, f"{edition_id}.musicxml")
        if ref_bytes is not None:
            if ref_ext in ("mid", "midi"):
                notes, pedals, dur = transcribe_midi_bytes(ref_bytes)
            else:
                notes, pedals, dur = transcribe_audio_bytes(ref_bytes, ref_filename)
            source_tag = f"audio_ref:{ref_filename[:48]}"
        elif stored_audio_bytes is not None:
            # Refine audio_draft against its own original uploaded/drafted recording (never cross-contaminate!)
            if stored_audio_ext in ("mid", "midi"):
                notes, pedals, dur = transcribe_midi_bytes(stored_audio_bytes)
            else:
                notes, pedals, dur = transcribe_audio_bytes(
                    stored_audio_bytes, f"source.{stored_audio_ext}"
                )
            source_tag = "audio_ref:draft_source_audio"
        else:
            # Only substitute clean Lyric Etude for the explicit benchmark rough draft (never for other works/drafts!)
            is_lyric_benchmark = demo_mode == "clean_lyric" or (
                ed_label == "Unannotated Rough Draft"
                and parsed.title == "Lyric Etude (Rough Community Draft)"
            )
            ref_xml = build_lyric_etude_musicxml() if is_lyric_benchmark else xml_bytes
            ref_parsed = parse_score_bytes(ref_xml, "reference.musicxml")
            wav_bytes, _, _ = _synthesize_clean_reference_for_score(ref_parsed)
            notes, pedals, dur = transcribe_audio_bytes(wav_bytes, "studio_reference.wav")
            source_tag = "audio_ref:studio_reference"
        result = refine_score_with_audio(parsed, notes, pedals, dur)
        return result, source_tag

    try:
        ref_result, source_tag = await asyncio.to_thread(_run_refinement)
    except _DECODE_ERRORS as exc:
        raise HTTPException(
            status_code=422, detail=f"Could not decode reference audio/MIDI: {exc}"
        ) from exc

    layer_specs = [
        ("score_diff", "Audio Score Diff Proposals", ref_result.score_diffs),
        ("reference_dynamics", "Reference Audio Dynamics", ref_result.reference_dynamics),
        ("ai_pedal", "AI Reference Pedal", ref_result.ai_pedals),
        ("reference_tempo", "Reference Tempo & Rubato", ref_result.reference_tempo),
    ]

    async with factory() as session:
        ed = await session.get(EditionRow, edition_id)
        if not ed:
            raise HTTPException(status_code=404, detail="Edition not found")
        existing_ovs = (
            await session.execute(select(OverlayRow).where(OverlayRow.edition_id == edition_id))
        ).scalars().all()
        for ov in existing_ovs:
            if ov.source.startswith("audio_ref:"):
                await session.delete(ov)

        for l_type, l_name, items in layer_specs:
            if not items:
                continue
            ov = OverlayRow(
                id=f"ov-{uuid.uuid4().hex[:10]}",
                edition_id=edition_id,
                layer_type=l_type,
                name=l_name,
                source=source_tag,
                visible=True,
                items_json=json.dumps(items),
            )
            session.add(ov)

        await session.commit()
        session.expire_all()
        reloaded_ed = (
            await session.execute(select(EditionRow).where(EditionRow.id == edition_id))
        ).scalar_one()

    return {
        "edition": serialize_edition(reloaded_ed),
        "quality": ref_result.quality_report,
        "summary": {
            "scoreDiffs": len(ref_result.score_diffs),
            "aiPedals": len(ref_result.ai_pedals),
            "referenceDynamics": len(ref_result.reference_dynamics),
            "referenceTempo": len(ref_result.reference_tempo),
            "alignedMeasures": list(ref_result.aligned_measures),
        },
    }


class ApplyRefinementsRequest(BaseModel):
    editionLabel: str = "Audio-Refined Clean Edition"
    acceptAllProposed: bool = False
    includeDynamics: bool = True
    includePedals: bool = True
    includeTempos: bool = True


@app.post("/api/sheets/{edition_id}/apply-refinements")
async def apply_sheet_refinements(edition_id: str, req: ApplyRefinementsRequest):
    """Materialize accepted Score Diff, Dynamics, AI Pedal, and Tempo overlays into a new clean Edition."""
    from services.mir_worker.score_refiner import apply_refinements_to_musicxml, judge_sheet_quality

    factory = get_session_factory()
    async with factory() as session:
        edition = await session.get(EditionRow, edition_id)
        if not edition:
            raise HTTPException(status_code=404, detail="Edition not found")
        work = await session.get(WorkRow, edition.work_id)
        if not work:
            raise HTTPException(status_code=404, detail="Parent work not found")
        try:
            xml_bytes = await asyncio.to_thread(storage.get_bytes, edition.storage_key)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail="Stored MusicXML missing") from exc

        accepted_diffs: list[dict] = []
        accepted_dynamics: list[dict] = []
        accepted_pedals: list[dict] = []
        accepted_tempos: list[dict] = []
        allowed_statuses = {"accepted", "proposed"} if req.acceptAllProposed else {"accepted"}

        for ov in edition.overlays:
            items = json.loads(ov.items_json or "[]")
            chosen = [it for it in items if it.get("status", "proposed") in allowed_statuses]
            if ov.layer_type == "score_diff":
                accepted_diffs.extend(chosen)
            elif ov.layer_type == "reference_dynamics" and req.includeDynamics:
                accepted_dynamics.extend(chosen)
            elif ov.layer_type == "ai_pedal" and req.includePedals:
                accepted_pedals.extend(chosen)
            elif ov.layer_type == "reference_tempo" and req.includeTempos:
                accepted_tempos.extend(chosen)

    if not accepted_diffs and not accepted_dynamics and not accepted_pedals and not accepted_tempos:
        raise HTTPException(
            status_code=400,
            detail="No accepted refinement items found. Accept at least one overlay item (or enable acceptAllProposed).",
        )

    def _apply_and_parse():
        new_xml, changes = apply_refinements_to_musicxml(
            xml_bytes,
            accepted_diffs=accepted_diffs,
            accepted_dynamics=accepted_dynamics,
            accepted_pedals=accepted_pedals,
            accepted_tempos=accepted_tempos,
        )
        parsed = parse_score_bytes(new_xml, f"{work.title}.musicxml")
        quality = judge_sheet_quality(parsed)
        return new_xml, changes, parsed, quality

    try:
        new_xml, applied_changes, parsed, quality = await asyncio.to_thread(_apply_and_parse)
    except Exception as exc:
        raise HTTPException(status_code=422, detail=f"Failed to apply refinements: {exc}") from exc

    new_edition_id = f"ed-{uuid.uuid4().hex[:10]}"
    storage_key = f"sheets/{work.id}/{new_edition_id}/canonical.musicxml"
    await asyncio.to_thread(
        storage.put_bytes,
        storage_key,
        new_xml,
        "application/vnd.recordare.musicxml+xml",
    )

    try:
        work_id_str = work.id
        async with factory() as session:
            new_ed = EditionRow(
                id=new_edition_id,
                work_id=work_id_str,
                label=req.editionLabel.strip() or "Audio-Refined Clean Edition",
                source_type="musicxml",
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
            session.add(new_ed)
            await session.commit()
            session.expire_all()
            reloaded_work = (
                await session.execute(select(WorkRow).where(WorkRow.id == work_id_str))
            ).scalar_one()
            reloaded_ed = (
                await session.execute(select(EditionRow).where(EditionRow.id == new_edition_id))
            ).scalar_one()
    except Exception:
        await asyncio.to_thread(storage.delete_key, storage_key)
        raise

    return {
        "work": serialize_work(reloaded_work),
        "edition": serialize_edition(reloaded_ed),
        "appliedChanges": applied_changes,
        "quality": quality,
    }


@app.post("/api/sheets/draft-from-audio")
async def draft_sheet_from_audio(
    file: UploadFile | None = File(default=None),
    title: str = Form(""),
    composer: str = Form(""),
    genreProfile: str = Form("pop_acg"),
    timeSignatureHint: str = Form(""),
    demoSource: str = Form(""),
):
    """Transcribe solo piano audio/MIDI directly into a playable grand-staff MusicXML edition + fidelity report."""
    from services.mir_worker.audio_drafter import draft_score_from_audio
    from services.mir_worker.sample_scores import (
        build_ghibli_summer_reverie_musicxml,
        build_ghibli_waltz_study_musicxml,
        build_lyric_etude_musicxml,
    )

    raw_bytes: bytes | None = None
    filename = "piano_audio.wav"
    if file is not None and (file.filename or ""):
        raw_bytes = await _read_bounded_upload(file, MAX_AUDIO_UPLOAD_BYTES)
        filename = file.filename or "piano_audio.wav"
        _validate_audio_or_midi_upload(filename, raw_bytes)

    if raw_bytes is None and not demoSource:
        raise HTTPException(
            status_code=400,
            detail="Upload a solo piano WAV/audio/MIDI file or specify demoSource.",
        )

    def _run_draft():
        audio_bytes = raw_bytes
        eff_filename = filename
        eff_title = title.strip()
        eff_ts = timeSignatureHint.strip() or None

        if audio_bytes is None:
            demo_map = {
                "ghibli_waltz": (
                    build_ghibli_waltz_study_musicxml,
                    "Drafted Windmill Waltz (From Audio)",
                    "3/4",
                ),
                "ghibli_reverie": (
                    build_ghibli_summer_reverie_musicxml,
                    "Drafted Summer Reverie (From Audio)",
                    "4/4",
                ),
                "lyric_etude": (
                    build_lyric_etude_musicxml,
                    "Drafted Lyric Etude (From Audio)",
                    "4/4",
                ),
            }
            builder, default_title, default_ts = demo_map.get(
                demoSource, demo_map["ghibli_waltz"]
            )
            src_parsed = parse_score_bytes(builder(), "demo.musicxml")
            audio_bytes, _, _ = _synthesize_clean_reference_for_score(src_parsed)
            eff_filename = f"{demoSource or 'ghibli_waltz'}.wav"
            eff_title = eff_title or default_title
            eff_ts = eff_ts or default_ts

        draft = draft_score_from_audio(
            audio_bytes,
            eff_filename,
            title=eff_title,
            composer=composer.strip(),
            time_signature_hint=eff_ts,
        )
        parsed = parse_score_bytes(draft.musicxml_bytes, f"{eff_title or eff_filename}.musicxml")
        return draft, parsed, audio_bytes, eff_filename

    try:
        draft, parsed, src_audio_bytes, eff_filename = await asyncio.to_thread(_run_draft)
    except _DECODE_ERRORS as exc:
        raise HTTPException(
            status_code=422, detail=f"Could not transcribe uploaded audio/MIDI: {exc}"
        ) from exc

    work_id = f"work-{uuid.uuid4().hex[:10]}"
    edition_id = f"ed-{uuid.uuid4().hex[:10]}"
    xml_key = f"sheets/{work_id}/{edition_id}/canonical.musicxml"
    ext = Path(eff_filename.lower()).suffix.lstrip(".")
    src_ext = ext if ext in ALLOWED_AUDIO_MIDI_EXTS else "wav"
    src_key = f"sheets/{work_id}/{edition_id}/source.{src_ext}"
    src_mime = AUDIO_MIME_BY_EXT.get(
        src_ext, "audio/midi" if src_ext in ("mid", "midi") else "audio/wav"
    )

    written_keys: list[str] = []
    try:
        await asyncio.to_thread(
            storage.put_bytes,
            xml_key,
            draft.musicxml_bytes,
            "application/vnd.recordare.musicxml+xml",
        )
        written_keys.append(xml_key)
        await asyncio.to_thread(storage.put_bytes, src_key, src_audio_bytes, src_mime)
        written_keys.append(src_key)

        factory = get_session_factory()
        async with factory() as session:
            work = WorkRow(
                id=work_id,
                title=title.strip() or parsed.title,
                composer=composer.strip() or parsed.composer,
                genre_profile=(
                    genreProfile
                    if genreProfile in ("classical", "pop_acg", "jazz", "contemporary")
                    else "pop_acg"
                ),
                difficulty="Audio Draft",
            )
            session.add(work)

            edition = EditionRow(
                id=edition_id,
                work_id=work_id,
                label="Audio-to-Score Clean Draft",
                source_type="audio_draft",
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
                source_storage_key=src_key,
            )
            session.add(edition)
            await session.commit()
            session.expire_all()
            reloaded_work = (
                await session.execute(select(WorkRow).where(WorkRow.id == work_id))
            ).scalar_one()
            reloaded_ed = (
                await session.execute(select(EditionRow).where(EditionRow.id == edition_id))
            ).scalar_one()
    except Exception:
        for k in written_keys:
            await asyncio.to_thread(storage.delete_key, k)
        raise

    return {
        "work": serialize_work(reloaded_work),
        "edition": serialize_edition(reloaded_ed),
        "draft": {
            "estimatedBpm": draft.estimated_bpm,
            "estimatedKey": draft.estimated_key,
            "estimatedTimeSignature": draft.estimated_time_signature,
            "notesDrafted": draft.notes_drafted,
            "measuresDrafted": draft.measures_drafted,
            "diagnostics": draft.diagnostics,
            "quality": draft.quality_report,
        },
    }


@app.get("/api/catalog/search")
async def catalog_search(q: str = "", genre: str = ""):
    from services.mir_worker.catalog import search_open_catalog

    return {"items": search_open_catalog(query=q, genre=genre)}


class CatalogImportRequest(BaseModel):
    catalogId: str


@app.post("/api/catalog/import")
async def catalog_import(req: CatalogImportRequest):
    from services.mir_worker.catalog import get_catalog_entry
    from services.mir_worker.score_refiner import judge_sheet_quality

    entry = get_catalog_entry(req.catalogId)
    if entry is None:
        raise HTTPException(status_code=404, detail="Catalog entry not found")

    def _build_and_parse():
        xml_bytes = entry.builder()
        parsed = parse_score_bytes(xml_bytes, f"{entry.title}.musicxml")
        quality = judge_sheet_quality(parsed)
        return xml_bytes, parsed, quality

    xml_bytes, parsed, quality = await asyncio.to_thread(_build_and_parse)

    factory = get_session_factory()
    async with factory() as session:
        # Idempotent check: avoid duplicating an identical catalog edition already in the library
        existing_work = (
            await session.execute(
                select(WorkRow)
                .where(WorkRow.title == entry.title, WorkRow.composer == entry.composer)
                .limit(1)
            )
        ).scalar_one_or_none()
        if existing_work is not None:
            existing_ed = next(
                (
                    ed
                    for ed in existing_work.editions
                    if ed.label == entry.edition_label
                    or ed.pitch_contour_hash == parsed.pitch_contour_hash
                ),
                existing_work.editions[0] if existing_work.editions else None,
            )
            if existing_ed is not None:
                return {
                    "work": serialize_work(existing_work),
                    "edition": serialize_edition(existing_ed),
                    "quality": quality,
                    "alreadyImported": True,
                }

    work_id = f"work-{uuid.uuid4().hex[:10]}"
    edition_id = f"ed-{uuid.uuid4().hex[:10]}"
    xml_key = f"sheets/{work_id}/{edition_id}/canonical.musicxml"

    await asyncio.to_thread(
        storage.put_bytes,
        xml_key,
        xml_bytes,
        "application/vnd.recordare.musicxml+xml",
    )

    try:
        async with factory() as session:
            work = WorkRow(
                id=work_id,
                title=entry.title,
                composer=entry.composer,
                genre_profile=entry.genre_profile,
                difficulty=entry.difficulty,
            )
            session.add(work)

            edition = EditionRow(
                id=edition_id,
                work_id=work_id,
                label=entry.edition_label,
                source_type="catalog",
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
            )
            session.add(edition)
            await session.commit()
            session.expire_all()
            reloaded_work = (
                await session.execute(select(WorkRow).where(WorkRow.id == work_id))
            ).scalar_one()
            reloaded_ed = (
                await session.execute(select(EditionRow).where(EditionRow.id == edition_id))
            ).scalar_one()
    except Exception:
        await asyncio.to_thread(storage.delete_key, xml_key)
        raise

    return {
        "work": serialize_work(reloaded_work),
        "edition": serialize_edition(reloaded_ed),
        "quality": quality,
        "alreadyImported": False,
    }


class MusicAssistantRequest(BaseModel):
    question: str = Field(..., min_length=1, max_length=2000)
    editionIds: list[str] = Field(default_factory=list, max_length=4)
    measureStart: int | None = Field(default=None, ge=0, le=999)
    measureEnd: int | None = Field(default=None, ge=0, le=999)
    sessionId: str | None = Field(default=None, max_length=64)
    includeQualityJudge: bool = False


_ASSISTANT_SCORE_CACHE: OrderedDict[tuple[str, str], object] = OrderedDict()
_ASSISTANT_SCORE_CACHE_MAX = 32


@app.post("/api/ai/assistant")
async def ask_music_assistant(req: MusicAssistantRequest):
    """Grounded Music Theory & Sheet Reference Assistant for the Antigravity-style AI Side Panel."""
    from services.mir_worker.music_assistant import (
        AssistantEditionInput,
        build_music_assistant_response,
    )

    clean_question = req.question.strip()
    if not clean_question:
        raise HTTPException(status_code=422, detail="Question must not be empty.")
    if (
        req.measureStart is not None
        and req.measureEnd is not None
        and req.measureEnd < req.measureStart
    ):
        raise HTTPException(
            status_code=422, detail="measureEnd must be greater than or equal to measureStart."
        )
    if any(len(eid) > 64 for eid in req.editionIds):
        raise HTTPException(status_code=422, detail="Invalid edition ID length.")

    ed_ids = list(dict.fromkeys([eid.strip() for eid in req.editionIds if eid.strip()]))[:4]
    factory = get_session_factory()
    loaded_raw: list[tuple[EditionRow, WorkRow, bytes, list[dict]]] = []
    session_report: dict | None = None

    async with factory() as session:
        for eid in ed_ids:
            ed = await session.get(EditionRow, eid)
            if not ed:
                continue
            work = await session.get(WorkRow, ed.work_id)
            if not work:
                continue
            try:
                xml_bytes = await asyncio.to_thread(storage.get_bytes, ed.storage_key)
            except Exception:
                continue
            ov_list = serialize_edition(ed)["overlays"]
            loaded_raw.append((ed, work, xml_bytes, ov_list))

        if req.sessionId:
            s_row = await session.get(PracticeSessionRow, req.sessionId)
            if s_row and s_row.report_json:
                try:
                    session_report = json.loads(s_row.report_json)
                except Exception:
                    session_report = None

    def _run_assistant() -> dict:
        edition_inputs: list[AssistantEditionInput] = []
        for ed, work, xml_bytes, ov_list in loaded_raw:
            cache_key = (ed.id, ed.storage_key)
            parsed = _ASSISTANT_SCORE_CACHE.get(cache_key)
            if parsed is not None:
                _ASSISTANT_SCORE_CACHE.move_to_end(cache_key)
            else:
                try:
                    parsed = parse_score_bytes(xml_bytes, f"{ed.id}.musicxml")
                except Exception:
                    continue
                _ASSISTANT_SCORE_CACHE[cache_key] = parsed
                while len(_ASSISTANT_SCORE_CACHE) > _ASSISTANT_SCORE_CACHE_MAX:
                    _ASSISTANT_SCORE_CACHE.popitem(last=False)
            edition_inputs.append(
                AssistantEditionInput(
                    edition_id=ed.id,
                    work_title=work.title,
                    composer=work.composer,
                    edition_label=ed.label,
                    genre_profile=work.genre_profile,
                    score=parsed,  # type: ignore[arg-type]
                    overlays=ov_list,
                )
            )
        return build_music_assistant_response(
            question=clean_question,
            editions=edition_inputs,
            measure_start=req.measureStart,
            measure_end=req.measureEnd,
            session_report=session_report,
            include_quality_judge=req.includeQualityJudge,
        )

    return await asyncio.to_thread(_run_assistant)




