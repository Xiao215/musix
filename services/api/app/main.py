from __future__ import annotations

import asyncio
import json
import uuid
import wave
from collections import OrderedDict
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path

from fastapi import FastAPI, File, Form, HTTPException, Request, Response, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, RedirectResponse, StreamingResponse
from music21 import converter
from music21.musicxml import m21ToXml
from pydantic import BaseModel, Field
from sqlalchemy import desc, or_, select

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
from .auth import (
    OAUTH_STATE_COOKIE_NAME,
    OAUTH_STATE_TTL_SEC,
    SESSION_COOKIE_NAME,
    SESSION_TTL_SEC,
    build_google_auth_url,
    create_oauth_pkce_bundle,
    create_session_token,
    decrypt_secret,
    encrypt_secret,
    exchange_google_code,
    get_current_user_id,
    get_google_oauth_config,
    is_google_oauth_configured,
    revoke_google_token,
    verify_oauth_pkce_bundle,
)
from .config import config
from .db import (
    EditionRow,
    OverlayRow,
    PracticeSessionRow,
    TagRow,
    UserRow,
    WorkRow,
    WorkTagRow,
    get_session_factory,
    init_db_and_seed,
    serialize_edition,
    serialize_overlay,
    serialize_tag,
    serialize_user,
    serialize_work,
)
from .google_drive import (
    DriveAuthRequiredError,
    sync_user_library_with_drive,
    sync_work_to_drive_best_effort,
    trash_drive_files_best_effort,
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
_BG_DRIVE_TASKS: set[asyncio.Task] = set()


def _spawn_drive_task(coro) -> None:
    try:
        task = asyncio.create_task(coro)
    except RuntimeError:
        return
    _BG_DRIVE_TASKS.add(task)
    task.add_done_callback(_BG_DRIVE_TASKS.discard)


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


# ------------------------------------------------------------------
# Google OAuth 2.0 (PKCE) & Google Drive Bidirectional Sheet Sync
# ------------------------------------------------------------------


class GoogleOAuthConfigRequest(BaseModel):
    clientId: str = Field(default="", max_length=256)
    clientSecret: str = Field(default="", max_length=256)


@app.get("/api/auth/me")
async def auth_me(request: Request):
    uid = get_current_user_id(request)
    user_payload = None
    if uid:
        factory = get_session_factory()
        async with factory() as session:
            user = await session.get(UserRow, uid)
            if user is not None:
                user_payload = serialize_user(user)
    cid, _, redirect_uri, source = get_google_oauth_config()
    return {
        "user": user_payload,
        "googleOAuthConfigured": is_google_oauth_configured(),
        "googleOAuthSource": source,
        "googleClientId": cid if source == "settings" else "",
        "redirectUri": redirect_uri,
    }


@app.post("/api/auth/google/config")
async def auth_google_config(req: GoogleOAuthConfigRequest):
    """Save or clear Google OAuth 2.0 Client ID & Secret in local 0600 settings without restarting."""
    cid = req.clientId.strip()
    csec = req.clientSecret.strip()
    if cid and not cid.endswith(".apps.googleusercontent.com"):
        raise HTTPException(
            status_code=400,
            detail="Google Client ID should end with .apps.googleusercontent.com.",
        )
    patch: dict[str, str] = {"clientId": cid}
    if csec or not cid:
        patch["clientSecret"] = csec
    save_settings_raw({"google": patch})
    resolved_cid, _, redirect_uri, source = get_google_oauth_config()
    return {
        "ok": True,
        "googleOAuthConfigured": is_google_oauth_configured(),
        "googleOAuthSource": source,
        "googleClientId": resolved_cid if source == "settings" else "",
        "redirectUri": redirect_uri,
    }


@app.get("/api/auth/google/login")
async def auth_google_login():
    _, _, redirect_uri, _ = get_google_oauth_config()
    if not is_google_oauth_configured():
        raise HTTPException(
            status_code=503,
            detail=(
                "Google Sign-In is not configured yet. Enter your Google OAuth Client ID and "
                "Client Secret in Settings (or set MUSIX_GOOGLE_CLIENT_ID and "
                "MUSIX_GOOGLE_CLIENT_SECRET in .env) and add "
                f"{redirect_uri} as an authorized redirect URI."
            ),
        )
    state, code_challenge, state_cookie = create_oauth_pkce_bundle()
    resp = RedirectResponse(url=build_google_auth_url(state, code_challenge), status_code=302)
    resp.set_cookie(
        key=OAUTH_STATE_COOKIE_NAME,
        value=state_cookie,
        max_age=OAUTH_STATE_TTL_SEC,
        httponly=True,
        samesite="lax",
    )
    return resp


@app.get("/api/auth/google/callback")
async def auth_google_callback(request: Request, code: str = "", state: str = "", error: str = ""):
    frontend = config.musix_frontend_origin.rstrip("/")
    if error:
        return RedirectResponse(url=f"{frontend}/?auth_error={error}", status_code=302)
    cookie_state = request.cookies.get(OAUTH_STATE_COOKIE_NAME)
    code_verifier = verify_oauth_pkce_bundle(cookie_state, state)
    if not code or code_verifier is None:
        raise HTTPException(status_code=400, detail="Invalid or expired Google OAuth state.")

    try:
        profile = await exchange_google_code(code, code_verifier=code_verifier)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Google sign-in failed: {exc}") from exc

    now = datetime.now(UTC)
    expires_at = now + timedelta(seconds=max(60, int(profile.get("expires_in") or 3600)))
    access_enc = encrypt_secret(profile.get("access_token", ""))
    refresh_enc = encrypt_secret(profile.get("refresh_token", ""))

    factory = get_session_factory()
    async with factory() as session:
        user = (
            await session.execute(select(UserRow).where(UserRow.google_sub == profile["sub"]))
        ).scalar_one_or_none()

        if user is None:
            user = UserRow(
                id=f"usr-{uuid.uuid4().hex[:10]}",
                google_sub=profile["sub"],
                email=profile["email"],
                name=profile["name"],
                avatar_url=profile["avatar_url"],
                google_access_token_enc=access_enc,
                google_refresh_token_enc=refresh_enc,
                google_token_expires_at=expires_at,
            )
            session.add(user)
        else:
            user.email = profile["email"]
            user.name = profile["name"]
            user.avatar_url = profile["avatar_url"]
            if access_enc:
                user.google_access_token_enc = access_enc
                user.google_token_expires_at = expires_at
            if refresh_enc:
                user.google_refresh_token_enc = refresh_enc
        await session.commit()
        user_id = user.id

    # Kick off an initial non-blocking sync with Google Drive right after sign-in
    if access_enc or refresh_enc:
        _spawn_drive_task(sync_user_library_with_drive(user_id, bind_unowned=True))

    token = create_session_token(user_id)
    resp = RedirectResponse(url=f"{frontend}/?auth_connected=1", status_code=302)
    resp.delete_cookie(OAUTH_STATE_COOKIE_NAME)
    resp.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=token,
        max_age=SESSION_TTL_SEC,
        httponly=True,
        samesite="lax",
    )
    return resp


@app.post("/api/auth/logout")
async def auth_logout(request: Request):
    uid = get_current_user_id(request)
    if uid:
        factory = get_session_factory()
        async with factory() as session:
            user = await session.get(UserRow, uid)
            if user is not None:
                tok = decrypt_secret(user.google_refresh_token_enc) or decrypt_secret(
                    user.google_access_token_enc
                )
                user.google_access_token_enc = ""
                user.google_refresh_token_enc = ""
                user.google_token_expires_at = None
                await session.commit()
                if tok:
                    _spawn_drive_task(revoke_google_token(tok))
    resp = JSONResponse({"ok": True})
    resp.delete_cookie(SESSION_COOKIE_NAME)
    return resp


@app.post("/api/drive/sync")
async def drive_sync(request: Request):
    """Run a full bidirectional Google Drive sync (push local changes + pull remote sheets)."""
    uid = get_current_user_id(request)
    if not uid:
        raise HTTPException(status_code=401, detail="Sign in with Google first.")
    try:
        return await sync_user_library_with_drive(uid, bind_unowned=True)
    except DriveAuthRequiredError as exc:
        raise HTTPException(status_code=401, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Google Drive sync failed: {exc}") from exc


@app.post("/api/auth/bind-local")
async def auth_bind_local(request: Request):
    """Bind all unowned local works to the signed-in Google account and sync with Google Drive."""
    uid = get_current_user_id(request)
    if not uid:
        raise HTTPException(status_code=401, detail="Sign in with Google first.")
    factory = get_session_factory()
    async with factory() as session:
        unowned_works = (
            await session.execute(select(WorkRow).where(WorkRow.owner_user_id.is_(None)))
        ).scalars().all()
        for w in unowned_works:
            w.owner_user_id = uid
        unowned_sessions = (
            await session.execute(
                select(PracticeSessionRow).where(PracticeSessionRow.owner_user_id.is_(None))
            )
        ).scalars().all()
        for s in unowned_sessions:
            s.owner_user_id = uid
        await session.commit()
        user = await session.get(UserRow, uid)
        has_drive = bool(
            user and (user.google_refresh_token_enc or user.google_access_token_enc)
        )

    drive_summary = None
    if has_drive:
        try:
            drive_summary = await sync_user_library_with_drive(uid, bind_unowned=False)
        except DriveAuthRequiredError as exc:
            raise HTTPException(status_code=401, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(status_code=502, detail=f"Google Drive sync failed: {exc}") from exc

    return {
        "ok": True,
        "boundWorks": len(unowned_works),
        "boundSessions": len(unowned_sessions),
        "driveSync": drive_summary,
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
async def list_works(request: Request):
    uid = get_current_user_id(request)
    factory = get_session_factory()
    async with factory() as session:
        stmt = select(WorkRow).order_by(desc(WorkRow.created_at))
        if uid:
            stmt = stmt.where(or_(WorkRow.owner_user_id == uid, WorkRow.owner_user_id.is_(None)))
        rows = (await session.execute(stmt)).scalars().all()
        return {"works": [serialize_work(w) for w in rows]}


@app.get("/api/works/{work_id}")
async def get_work(work_id: str):
    factory = get_session_factory()
    async with factory() as session:
        row = await session.get(WorkRow, work_id)
        if not row:
            raise HTTPException(status_code=404, detail="Work not found")
        return {"work": serialize_work(row)}


# ------------------------------------------------------------------
# Sheet Tag System (flat colored tags + AI auto-tagging, selfmp3-style)
# ------------------------------------------------------------------


class CreateTagRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=60)
    hue: int | None = Field(default=None, ge=0, le=359)


class PatchTagRequest(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=60)
    hue: int | None = Field(default=None, ge=0, le=359)


class PatchWorkTagsRequest(BaseModel):
    add: list[str] = Field(default_factory=list)
    remove: list[str] = Field(default_factory=list)


async def _get_or_create_tag(session, raw_name: str, hue: int | None = None) -> TagRow:
    from services.mir_worker.tag_service import new_tag_hue, normalize_tag_name

    clean_name = normalize_tag_name(raw_name)
    lower = clean_name.lower()
    existing = (
        await session.execute(select(TagRow).where(TagRow.name_lower == lower))
    ).scalar_one_or_none()
    if existing is not None:
        return existing
    all_hues = [
        int(h) for h in (await session.execute(select(TagRow.hue))).scalars().all()
    ]
    chosen_hue = new_tag_hue(clean_name, hue, all_hues)
    row = TagRow(
        id=f"tag-{uuid.uuid4().hex[:10]}",
        name=clean_name,
        name_lower=lower,
        hue=chosen_hue,
    )
    session.add(row)
    await session.flush()
    return row


async def _list_tags_with_counts(session) -> list[dict]:
    tags = (await session.execute(select(TagRow))).scalars().all()
    joins = (await session.execute(select(WorkTagRow))).scalars().all()
    counts: dict[str, int] = {}
    for j in joins:
        counts[j.tag_id] = counts.get(j.tag_id, 0) + 1
    out = [serialize_tag(t, counts.get(t.id, 0)) for t in tags]
    out.sort(key=lambda item: (-item["sheetCount"], item["name"].lower()))
    return out


async def _apply_work_tag_delta(
    session,
    work_id: str,
    add_tokens: list[str],
    remove_tokens: list[str],
    source: str = "user",
) -> WorkRow:
    work = await session.get(WorkRow, work_id)
    if work is None:
        raise HTTPException(status_code=404, detail="Work not found")

    # Resolve removals (accept either tag ID or tag name case-insensitively)
    if remove_tokens:
        rem_lower = {t.strip().lower() for t in remove_tokens if t.strip()}
        existing_joins = (
            await session.execute(select(WorkTagRow).where(WorkTagRow.work_id == work_id))
        ).scalars().all()
        for wt in existing_joins:
            t_name = wt.tag.name_lower if wt.tag else ""
            if wt.tag_id.lower() in rem_lower or t_name in rem_lower:
                await session.delete(wt)

    # Resolve additions (accept existing tag ID or create-by-name)
    if add_tokens:
        current_tag_ids = {
            r[0]
            for r in (
                await session.execute(
                    select(WorkTagRow.tag_id).where(WorkTagRow.work_id == work_id)
                )
            ).all()
        }
        for tok in add_tokens:
            clean_tok = tok.strip()
            if not clean_tok:
                continue
            tag_row = await session.get(TagRow, clean_tok)
            if tag_row is None:
                try:
                    tag_row = await _get_or_create_tag(session, clean_tok)
                except ValueError:
                    continue
            if tag_row.id not in current_tag_ids:
                session.add(WorkTagRow(work_id=work_id, tag_id=tag_row.id, source=source))
                current_tag_ids.add(tag_row.id)

    await session.commit()
    session.expire_all()
    reloaded = (await session.execute(select(WorkRow).where(WorkRow.id == work_id))).scalar_one()
    return reloaded


@app.get("/api/tags")
async def list_tags():
    factory = get_session_factory()
    async with factory() as session:
        return {"tags": await _list_tags_with_counts(session)}


@app.post("/api/tags")
async def create_tag(req: CreateTagRequest):
    factory = get_session_factory()
    async with factory() as session:
        try:
            row = await _get_or_create_tag(session, req.name, req.hue)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        await session.commit()
        tags = await _list_tags_with_counts(session)
        created = next((t for t in tags if t["id"] == row.id), serialize_tag(row, 0))
        return {"tag": created, "tags": tags}


@app.patch("/api/tags/{tag_id}")
async def update_tag(tag_id: str, req: PatchTagRequest):
    from services.mir_worker.tag_service import normalize_tag_name

    factory = get_session_factory()
    async with factory() as session:
        row = await session.get(TagRow, tag_id)
        if not row:
            raise HTTPException(status_code=404, detail="Tag not found")
        if req.name is not None:
            try:
                clean = normalize_tag_name(req.name)
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
            clash = (
                await session.execute(
                    select(TagRow).where(TagRow.name_lower == clean.lower(), TagRow.id != tag_id)
                )
            ).scalar_one_or_none()
            if clash is not None:
                raise HTTPException(status_code=409, detail=f'A tag called "{clean}" already exists.')
            row.name = clean
            row.name_lower = clean.lower()
        if req.hue is not None:
            row.hue = int(req.hue) % 360
        await session.commit()
        tags = await _list_tags_with_counts(session)
        updated = next((t for t in tags if t["id"] == tag_id), serialize_tag(row, 0))
        return {"tag": updated, "tags": tags}


@app.delete("/api/tags/{tag_id}")
async def delete_tag(tag_id: str):
    factory = get_session_factory()
    async with factory() as session:
        row = await session.get(TagRow, tag_id)
        if not row:
            raise HTTPException(status_code=404, detail="Tag not found")
        await session.delete(row)
        await session.commit()
        return {"ok": True, "tags": await _list_tags_with_counts(session)}


@app.patch("/api/works/{work_id}/tags")
async def patch_work_tags(work_id: str, req: PatchWorkTagsRequest, request: Request):
    uid = get_current_user_id(request)
    factory = get_session_factory()
    async with factory() as session:
        reloaded = await _apply_work_tag_delta(session, work_id, req.add, req.remove, source="user")
        tags = await _list_tags_with_counts(session)
        if uid:
            _spawn_drive_task(sync_work_to_drive_best_effort(uid, work_id))
        return {"work": serialize_work(reloaded), "tags": tags}


@app.post("/api/works/{work_id}/auto-tag")
async def auto_tag_work(work_id: str):
    """Use connected AI (or music-knowledge fallback) to tag a sheet based on composer, form, and mood."""
    from services.mir_worker.tag_service import suggest_tags_for_works

    factory = get_session_factory()
    async with factory() as session:
        row = await session.get(WorkRow, work_id)
        if not row:
            raise HTTPException(status_code=404, detail="Work not found")
        work_data = serialize_work(row)
        existing_tags = await _list_tags_with_counts(session)

    ed0 = work_data["editions"][0] if work_data["editions"] else {}
    meta = [
        {
            "id": work_data["id"],
            "title": work_data["title"],
            "composer": work_data["composer"],
            "keySignature": ed0.get("keySignature", ""),
            "timeSignature": ed0.get("timeSignature", ""),
            "tempoBpm": ed0.get("tempoBpm", 96),
            "measureCount": ed0.get("measureCount", 0),
            "currentTags": [t["name"] for t in work_data.get("tags", [])],
        }
    ]
    ai_cfg = (load_settings_raw().get("ai") or {})
    suggestions, source = await suggest_tags_for_works(
        meta, existing_tags, proxy_fn=forward_ai_proxy_request, ai_settings=ai_cfg
    )
    added_names, reason = suggestions.get(work_id, ([], ""))

    async with factory() as session:
        reloaded = await _apply_work_tag_delta(session, work_id, added_names, [], source="ai")
        tags = await _list_tags_with_counts(session)
        return {
            "work": serialize_work(reloaded),
            "addedTags": added_names,
            "reason": reason,
            "source": source,
            "tags": tags,
        }


@app.post("/api/tags/auto-tag-untagged")
async def auto_tag_untagged_works(request: Request):
    """Automatically tag all sheets in the vault that currently have no tags."""
    from services.mir_worker.tag_service import suggest_tags_for_works

    uid = get_current_user_id(request)
    factory = get_session_factory()
    async with factory() as session:
        stmt = select(WorkRow).order_by(desc(WorkRow.created_at))
        if uid:
            stmt = stmt.where(or_(WorkRow.owner_user_id == uid, WorkRow.owner_user_id.is_(None)))
        rows = (await session.execute(stmt)).scalars().all()
        existing_tags = await _list_tags_with_counts(session)
        untagged_meta = []
        for r in rows:
            w = serialize_work(r)
            if not w.get("tags"):
                ed0 = w["editions"][0] if w["editions"] else {}
                untagged_meta.append(
                    {
                        "id": w["id"],
                        "title": w["title"],
                        "composer": w["composer"],
                        "keySignature": ed0.get("keySignature", ""),
                        "timeSignature": ed0.get("timeSignature", ""),
                        "tempoBpm": ed0.get("tempoBpm", 96),
                        "measureCount": ed0.get("measureCount", 0),
                        "currentTags": [],
                    }
                )

    if not untagged_meta:
        async with factory() as session:
            all_rows = (await session.execute(select(WorkRow).order_by(desc(WorkRow.created_at)))).scalars().all()
            return {
                "taggedCount": 0,
                "source": "none",
                "works": [serialize_work(w) for w in all_rows],
                "tags": await _list_tags_with_counts(session),
            }

    ai_cfg = (load_settings_raw().get("ai") or {})
    suggestions, source = await suggest_tags_for_works(
        untagged_meta, existing_tags, proxy_fn=forward_ai_proxy_request, ai_settings=ai_cfg
    )

    tagged_count = 0
    async with factory() as session:
        for wid, (tag_names, _reason) in suggestions.items():
            if tag_names:
                await _apply_work_tag_delta(session, wid, tag_names, [], source="ai")
                tagged_count += 1
        stmt = select(WorkRow).order_by(desc(WorkRow.created_at))
        if uid:
            stmt = stmt.where(or_(WorkRow.owner_user_id == uid, WorkRow.owner_user_id.is_(None)))
        all_rows = (await session.execute(stmt)).scalars().all()
        tags = await _list_tags_with_counts(session)
        return {
            "taggedCount": tagged_count,
            "source": source,
            "works": [serialize_work(w) for w in all_rows],
            "tags": tags,
        }


@app.delete("/api/works/{work_id}")
async def delete_work(work_id: str, request: Request):
    uid = get_current_user_id(request)
    factory = get_session_factory()
    async with factory() as session:
        row = await session.get(WorkRow, work_id)
        if not row:
            raise HTTPException(status_code=404, detail="Work not found")

        keys_to_delete: list[str] = []
        drive_ids_to_trash: list[str] = []
        edition_ids = [ed.id for ed in row.editions]
        for ed in row.editions:
            keys_to_delete.append(ed.storage_key)
            if ed.source_storage_key:
                keys_to_delete.append(ed.source_storage_key)
            if ed.drive_file_id:
                drive_ids_to_trash.append(ed.drive_file_id)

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

    # Evict cached reference audio and parsed scores for deleted editions
    if edition_ids:
        ed_set = set(edition_ids)
        for k in [k for k in _REFERENCE_AUDIO_CACHE if k[0] in ed_set]:
            _REFERENCE_AUDIO_CACHE.pop(k, None)
        for k in [k for k in _ASSISTANT_SCORE_CACHE if k[0] in ed_set]:
            _ASSISTANT_SCORE_CACHE.pop(k, None)

    for key in keys_to_delete:
        await asyncio.to_thread(storage.delete_key, key)
    if uid and drive_ids_to_trash:
        _spawn_drive_task(trash_drive_files_best_effort(uid, drive_ids_to_trash))
    return {"ok": True}


@app.post("/api/sheets/upload")
async def upload_sheet(
    request: Request,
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
                owner_user_id=get_current_user_id(request),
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

        try:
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
        except Exception:
            await asyncio.to_thread(storage.delete_key, storage_key)
            raise
        session.expire_all()
        reloaded_work = (
            await session.execute(select(WorkRow).where(WorkRow.id == target_work_id))
        ).scalar_one()
        reloaded_ed = (
            await session.execute(select(EditionRow).where(EditionRow.id == edition_id))
        ).scalar_one()
        uid = get_current_user_id(request)
        if uid:
            _spawn_drive_task(sync_work_to_drive_best_effort(uid, target_work_id))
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


@app.delete("/api/overlays/{overlay_id}")
async def delete_overlay(overlay_id: str):
    factory = get_session_factory()
    async with factory() as session:
        overlay = await session.get(OverlayRow, overlay_id)
        if not overlay:
            raise HTTPException(status_code=404, detail="Overlay not found")
        ed_id = overlay.edition_id
        await session.delete(overlay)
        await session.commit()
    return {"ok": True, "overlayId": overlay_id, "editionId": ed_id}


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
    request: Request,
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

    uid = get_current_user_id(request)
    if uid:
        _spawn_drive_task(sync_work_to_drive_best_effort(uid, work_id))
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

        try:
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
        except Exception:
            if audio_key:
                await asyncio.to_thread(storage.delete_key, audio_key)
            raise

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


class CoachPatchRequest(BaseModel):
    coach: dict


@app.patch("/api/practice/sessions/{session_id}/coach")
async def patch_session_coach(session_id: str, req: CoachPatchRequest):
    """Persist BYOK AI-enhanced coaching feedback onto an existing practice session."""
    if not isinstance(req.coach, dict) or not str(req.coach.get("summary") or "").strip():
        raise HTTPException(status_code=422, detail="Coach payload must include a non-empty summary.")
    factory = get_session_factory()
    async with factory() as session:
        row = await session.get(PracticeSessionRow, session_id)
        if not row:
            raise HTTPException(status_code=404, detail="Session not found")
        report = json.loads(row.report_json)
        report["coach"] = req.coach
        row.report_json = json.dumps(report)
        await session.commit()
        return {"ok": True, "sessionId": session_id, "coach": req.coach}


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
        "notes": [
            {
                "midi": int(n.midi),
                "onsetSec": round(n.onset_sec, 4),
                "offsetSec": round(n.offset_sec, 4),
                "velocity": round(n.velocity, 1),
            }
            for n in plan.notes
        ],
        "pedals": [
            {
                "onsetSec": round(p.onset_sec, 4),
                "offsetSec": round(p.offset_sec, 4),
                "depth": round(p.depth, 2),
            }
            for p in plan.pedals
        ],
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
    includeFingerings: bool = True


@app.post("/api/sheets/{edition_id}/apply-refinements")
async def apply_sheet_refinements(edition_id: str, req: ApplyRefinementsRequest):
    """Materialize accepted Score Diff, Dynamics, AI Pedal, Tempo, and Fingering overlays into a new clean Edition."""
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
        accepted_fingerings: list[dict] = []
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
            elif ov.layer_type == "fingering" and req.includeFingerings:
                accepted_fingerings.extend(chosen)

    if (
        not accepted_diffs
        and not accepted_dynamics
        and not accepted_pedals
        and not accepted_tempos
        and not accepted_fingerings
    ):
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
            accepted_fingerings=accepted_fingerings,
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
    request: Request,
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

    from services.mir_worker.piano_confidence import LowConfidenceExtractionError

    try:
        draft, parsed, src_audio_bytes, eff_filename = await asyncio.to_thread(_run_draft)
    except LowConfidenceExtractionError as exc:
        return JSONResponse(
            status_code=422,
            content={
                "detail": str(exc),
                "code": "LOW_PIANO_CONFIDENCE",
                "confidence": exc.report.to_dict(),
            },
        )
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

    uid = get_current_user_id(request)
    if uid:
        _spawn_drive_task(sync_work_to_drive_best_effort(uid, work_id))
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


class DraftFromVideoRequest(BaseModel):
    url: str = Field(..., min_length=10, max_length=2000)
    title: str = ""
    composer: str = ""
    timeSignatureHint: str = ""
    allowLowConfidence: bool = False


async def _persist_video_draft_result(
    *,
    request: Request,
    extracted,
    eff_title: str,
    eff_composer: str,
    draft,
    parsed,
) -> dict:
    work_id = f"work-{uuid.uuid4().hex[:10]}"
    edition_id = f"ed-{uuid.uuid4().hex[:10]}"
    xml_key = f"sheets/{work_id}/{edition_id}/canonical.musicxml"
    src_key = f"sheets/{work_id}/{edition_id}/source.wav"

    written_keys: list[str] = []
    try:
        await asyncio.to_thread(
            storage.put_bytes,
            xml_key,
            draft.musicxml_bytes,
            "application/vnd.recordare.musicxml+xml",
        )
        written_keys.append(xml_key)
        await asyncio.to_thread(storage.put_bytes, src_key, extracted.wav_bytes, "audio/wav")
        written_keys.append(src_key)

        factory = get_session_factory()
        async with factory() as session:
            work = WorkRow(
                id=work_id,
                owner_user_id=get_current_user_id(request),
                title=eff_title,
                composer=eff_composer,
                genre_profile="classical",
                difficulty="Video Transcription",
            )
            session.add(work)

            edition = EditionRow(
                id=edition_id,
                work_id=work_id,
                label=f"{extracted.platform.capitalize()} Piano Extraction",
                source_type="video_draft",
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

    uid = get_current_user_id(request)
    if uid:
        _spawn_drive_task(sync_work_to_drive_best_effort(uid, work_id))
    return {
        "work": serialize_work(reloaded_work),
        "edition": serialize_edition(reloaded_ed),
        "sourceVideo": {
            "title": extracted.title,
            "channel": extracted.channel,
            "platform": extracted.platform,
            "durationSec": extracted.duration_sec,
        },
        "draft": {
            "estimatedBpm": draft.estimated_bpm,
            "estimatedKey": draft.estimated_key,
            "estimatedTimeSignature": draft.estimated_time_signature,
            "notesDrafted": draft.notes_drafted,
            "measuresDrafted": draft.measures_drafted,
            "diagnostics": draft.diagnostics,
            "quality": draft.quality_report,
            "confidence": draft.extraction_confidence,
        },
    }


@app.post("/api/sheets/draft-from-video")
async def draft_sheet_from_video(req: DraftFromVideoRequest, request: Request):
    """Extract piano audio from a YouTube or Bilibili video URL via yt-dlp and transcribe into grand-staff MusicXML."""
    from services.mir_worker.audio_drafter import draft_score_from_audio
    from services.mir_worker.piano_confidence import LowConfidenceExtractionError
    from services.mir_worker.sheet_metadata import normalize_sheet_metadata_with_ai
    from services.mir_worker.video_extractor import extract_video_piano_audio

    try:
        extracted = await asyncio.to_thread(extract_video_piano_audio, req.url)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc

    if req.title.strip() and req.composer.strip():
        eff_title = req.title.strip()
        eff_composer = req.composer.strip()
    else:
        meta = await normalize_sheet_metadata_with_ai(
            raw_title=req.title.strip() or extracted.title,
            channel=extracted.channel,
            platform=extracted.platform,
        )
        eff_title = req.title.strip() or meta.title
        eff_composer = req.composer.strip() or meta.credit_line

    def _draft_extracted():
        draft = draft_score_from_audio(
            extracted.wav_bytes,
            f"{extracted.platform}.wav",
            title=eff_title,
            composer=eff_composer,
            time_signature_hint=req.timeSignatureHint.strip() or None,
            allow_low_confidence=req.allowLowConfidence,
        )
        parsed = parse_score_bytes(draft.musicxml_bytes, f"{eff_title}.musicxml")
        return draft, parsed

    try:
        draft, parsed = await asyncio.to_thread(_draft_extracted)
    except LowConfidenceExtractionError as exc:
        return JSONResponse(
            status_code=422,
            content={
                "detail": str(exc),
                "code": "LOW_PIANO_CONFIDENCE",
                "confidence": exc.report.to_dict(),
            },
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except _DECODE_ERRORS as exc:
        raise HTTPException(
            status_code=422, detail=f"Could not transcribe extracted video audio: {exc}"
        ) from exc

    return await _persist_video_draft_result(
        request=request,
        extracted=extracted,
        eff_title=eff_title,
        eff_composer=eff_composer,
        draft=draft,
        parsed=parsed,
    )


def _format_sse(event: str, payload: dict) -> str:
    return f"event: {event}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"


@app.post("/api/sheets/draft-from-video-stream")
async def draft_sheet_from_video_stream(req: DraftFromVideoRequest, request: Request):
    """Stream real-time video audio extraction, chunk-by-chunk neural note transcription, and engraving over SSE."""
    from services.mir_worker.audio_drafter import draft_score_from_audio
    from services.mir_worker.piano_confidence import LowConfidenceExtractionError
    from services.mir_worker.sheet_metadata import normalize_sheet_metadata_with_ai
    from services.mir_worker.video_extractor import extract_video_piano_audio

    async def _event_stream():
        queue: asyncio.Queue[tuple[str, dict] | None] = asyncio.Queue()
        loop = asyncio.get_running_loop()

        def _push_sync(ev: str, data: dict) -> None:
            loop.call_soon_threadsafe(queue.put_nowait, (ev, data))

        async def _run_pipeline() -> None:
            try:
                await queue.put(
                    (
                        "stage",
                        {
                            "stage": "downloading",
                            "label": "Fetching piano audio from video...",
                            "progress": 0.05,
                        },
                    )
                )
                extracted = await asyncio.to_thread(extract_video_piano_audio, req.url)

                if req.title.strip() and req.composer.strip():
                    eff_title = req.title.strip()
                    eff_composer = req.composer.strip()
                else:
                    meta = await normalize_sheet_metadata_with_ai(
                        raw_title=req.title.strip() or extracted.title,
                        channel=extracted.channel,
                        platform=extracted.platform,
                    )
                    eff_title = req.title.strip() or meta.title
                    eff_composer = req.composer.strip() or meta.credit_line

                await queue.put(
                    (
                        "metadata",
                        {
                            "stage": "transcribing",
                            "label": "Listening & transcribing piano notes...",
                            "progress": 0.14,
                            "title": eff_title,
                            "composer": eff_composer,
                            "platform": extracted.platform,
                            "durationSec": round(float(extracted.duration_sec), 2),
                        },
                    )
                )

                def _on_progress(info: dict) -> None:
                    ev_type = str(info.get("type") or "stage")
                    if ev_type == "chunk":
                        raw_p = float(info.get("progress", 0.0))
                        overall_p = round(0.14 + raw_p * 0.70, 4)
                        _push_sync(
                            "chunk",
                            {
                                "stage": "transcribing",
                                "label": "Listening & transcribing piano notes...",
                                "progress": overall_p,
                                "chunkIndex": info.get("chunkIndex"),
                                "totalChunks": info.get("totalChunks"),
                                "windowEndSec": info.get("windowEndSec"),
                                "durationSec": info.get("durationSec"),
                                "totalNotesSoFar": info.get("totalNotesSoFar"),
                                "notes": info.get("notes") or [],
                            },
                        )
                    elif ev_type == "stats":
                        _push_sync(
                            "stats",
                            {
                                "stage": "engraving",
                                "label": info.get("label") or "Engraving grand-staff sheet...",
                                "progress": float(info.get("progress", 0.92)),
                                "estimatedKey": info.get("estimatedKey"),
                                "estimatedBpm": info.get("estimatedBpm"),
                                "estimatedTimeSignature": info.get("estimatedTimeSignature"),
                                "measuresDrafted": info.get("measuresDrafted"),
                                "notesTotal": info.get("notesTotal"),
                            },
                        )
                    elif ev_type == "confidence":
                        _push_sync(
                            "confidence",
                            {
                                "confidence": info.get("confidence"),
                            },
                        )
                    else:
                        _push_sync(
                            "stage",
                            {
                                "stage": info.get("stage") or "analyzing",
                                "label": info.get("label") or "Analyzing harmony & rhythm...",
                                "progress": float(info.get("progress", 0.85)),
                            },
                        )

                def _draft_extracted():
                    draft = draft_score_from_audio(
                        extracted.wav_bytes,
                        f"{extracted.platform}.wav",
                        title=eff_title,
                        composer=eff_composer,
                        time_signature_hint=req.timeSignatureHint.strip() or None,
                        on_progress=_on_progress,
                        allow_low_confidence=req.allowLowConfidence,
                    )
                    parsed = parse_score_bytes(draft.musicxml_bytes, f"{eff_title}.musicxml")
                    return draft, parsed

                draft, parsed = await asyncio.to_thread(_draft_extracted)
                await queue.put(
                    (
                        "stage",
                        {
                            "stage": "saving",
                            "label": "Saving engraved sheet to vault...",
                            "progress": 0.97,
                        },
                    )
                )
                result = await _persist_video_draft_result(
                    request=request,
                    extracted=extracted,
                    eff_title=eff_title,
                    eff_composer=eff_composer,
                    draft=draft,
                    parsed=parsed,
                )
                await queue.put(("complete", {"progress": 1.0, **result}))
            except LowConfidenceExtractionError as exc:
                await queue.put(
                    (
                        "error",
                        {
                            "detail": str(exc),
                            "code": "LOW_PIANO_CONFIDENCE",
                            "confidence": exc.report.to_dict(),
                            "status": 422,
                        },
                    )
                )
            except ValueError as exc:
                await queue.put(("error", {"detail": str(exc), "status": 400}))
            except RuntimeError as exc:
                await queue.put(("error", {"detail": str(exc), "status": 502}))
            except Exception as exc:
                await queue.put(
                    ("error", {"detail": f"Could not extract sheet from video: {exc}", "status": 422})
                )
            finally:
                await queue.put(None)

        worker = asyncio.create_task(_run_pipeline())
        try:
            while True:
                item = await queue.get()
                if item is None:
                    break
                if await request.is_disconnected():
                    worker.cancel()
                    break
                ev_name, payload = item
                yield _format_sse(ev_name, payload)
        finally:
            if not worker.done():
                worker.cancel()

    return StreamingResponse(
        _event_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


_CATALOG_PREVIEW_CACHE: dict[str, dict] = {}


@app.get("/api/catalog/search")
async def catalog_search(q: str = "", genre: str = ""):
    from services.mir_worker.catalog import search_open_catalog

    return {"items": search_open_catalog(query=q, genre=genre)}


@app.get("/api/catalog/{catalog_id}/preview")
async def catalog_preview(catalog_id: str):
    """Return MusicXML and concert-grand preview notes for a catalog score before importing."""
    from services.mir_worker.catalog import fetch_catalog_entry_xml, get_catalog_entry
    from services.mir_worker.piano_synth import build_preview_plan

    entry = get_catalog_entry(catalog_id)
    if entry is None:
        raise HTTPException(status_code=404, detail="Catalog entry not found")

    cached = _CATALOG_PREVIEW_CACHE.get(entry.id)
    if cached is not None:
        return cached

    cache_dir = Path(config.musix_data_dir) / "catalog_cache"

    def _build_preview() -> dict:
        xml_bytes = fetch_catalog_entry_xml(entry, cache_dir=cache_dir)
        parsed = parse_score_bytes(xml_bytes, f"{entry.title}.musicxml")
        plan = build_preview_plan(
            parsed,
            overlays=[],
            hands="both",
            apply_overlays=False,
            genre_profile=entry.genre_profile,
        )
        return {
            "catalogId": entry.id,
            "title": entry.title,
            "composer": entry.composer,
            "keySignature": entry.key_signature or parsed.key_signature,
            "timeSignature": parsed.time_signature,
            "tempoBpm": round(parsed.tempo_bpm, 1),
            "measureCount": parsed.measure_count,
            "durationSec": round(plan.duration_sec, 3),
            "measureTimings": [mt.to_dict() for mt in plan.measure_timings],
            "musicXml": xml_bytes.decode("utf-8", errors="replace"),
            "notes": [
                {
                    "midi": int(n.midi),
                    "onsetSec": round(n.onset_sec, 4),
                    "offsetSec": round(n.offset_sec, 4),
                    "velocity": round(n.velocity, 1),
                }
                for n in plan.notes
            ],
            "pedals": [
                {
                    "onsetSec": round(p.onset_sec, 4),
                    "offsetSec": round(p.offset_sec, 4),
                    "depth": round(p.depth, 2),
                }
                for p in plan.pedals
            ],
        }

    try:
        payload = await asyncio.to_thread(_build_preview)
    except RuntimeError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=422, detail=f"Unable to preview catalog score: {exc}") from exc

    if len(_CATALOG_PREVIEW_CACHE) >= 32:
        _CATALOG_PREVIEW_CACHE.pop(next(iter(_CATALOG_PREVIEW_CACHE)))
    _CATALOG_PREVIEW_CACHE[entry.id] = payload
    return payload


class CatalogImportRequest(BaseModel):
    catalogId: str


class CatalogImportUrlRequest(BaseModel):
    url: str = Field(..., min_length=8, max_length=2000)
    title: str = ""
    composer: str = ""
    genreProfile: str = "classical"


@app.post("/api/catalog/import")
async def catalog_import(req: CatalogImportRequest, request: Request):
    from services.mir_worker.catalog import fetch_catalog_entry_xml, get_catalog_entry
    from services.mir_worker.score_refiner import judge_sheet_quality

    uid = get_current_user_id(request)

    entry = get_catalog_entry(req.catalogId)
    if entry is None:
        raise HTTPException(status_code=404, detail="Catalog entry not found")

    cache_dir = Path(config.musix_data_dir) / "catalog_cache"

    def _build_and_parse():
        xml_bytes = fetch_catalog_entry_xml(entry, cache_dir=cache_dir)
        parsed = parse_score_bytes(xml_bytes, f"{entry.title}.musicxml")
        quality = judge_sheet_quality(parsed)
        return xml_bytes, parsed, quality

    try:
        xml_bytes, parsed, quality = await asyncio.to_thread(_build_and_parse)
    except RuntimeError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=422, detail=f"Unable to import catalog score: {exc}") from exc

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
                owner_user_id=uid,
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
                key_signature=entry.key_signature or parsed.key_signature,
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

    if uid:
        _spawn_drive_task(sync_work_to_drive_best_effort(uid, work_id))
    return {
        "work": serialize_work(reloaded_work),
        "edition": serialize_edition(reloaded_ed),
        "quality": quality,
        "alreadyImported": False,
    }


@app.post("/api/catalog/import-url")
async def catalog_import_url(req: CatalogImportUrlRequest, request: Request):
    """Import any public HTTPS .mxl / .musicxml / .xml sheet music URL (OpenScore, GitHub, PDMX, etc.)."""
    uid = get_current_user_id(request)
    from services.mir_worker.catalog import fetch_remote_musicxml_url
    from services.mir_worker.score_refiner import judge_sheet_quality

    def _fetch_and_parse():
        xml_bytes, filename = fetch_remote_musicxml_url(req.url)
        parsed = parse_score_bytes(xml_bytes, filename)
        quality = judge_sheet_quality(parsed)
        return xml_bytes, filename, parsed, quality

    try:
        xml_bytes, filename, parsed, quality = await asyncio.to_thread(_fetch_and_parse)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Failed to download or parse score URL: {exc}") from exc

    clean_title = req.title.strip() or (
        parsed.title if parsed.title and parsed.title != Path(filename).stem else Path(filename).stem.replace("_", " ").strip()
    )
    clean_composer = req.composer.strip() or parsed.composer or "Public Domain"
    clean_genre = (
        req.genreProfile
        if req.genreProfile in ("classical", "pop_acg", "jazz", "contemporary")
        else "classical"
    )

    work_id = f"work-{uuid.uuid4().hex[:10]}"
    edition_id = f"ed-{uuid.uuid4().hex[:10]}"
    xml_key = f"sheets/{work_id}/{edition_id}/canonical.musicxml"

    await asyncio.to_thread(
        storage.put_bytes,
        xml_key,
        xml_bytes,
        "application/vnd.recordare.musicxml+xml",
    )

    factory = get_session_factory()
    try:
        async with factory() as session:
            work = WorkRow(
                id=work_id,
                title=clean_title,
                composer=clean_composer,
                genre_profile=clean_genre,
                difficulty="Imported",
            )
            session.add(work)

            edition = EditionRow(
                id=edition_id,
                work_id=work_id,
                label="Web URL Import",
                source_type="url_import",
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

    if uid:
        _spawn_drive_task(sync_work_to_drive_best_effort(uid, work_id))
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


class MusicAgentRequest(BaseModel):
    question: str = Field(..., min_length=1, max_length=2000)
    editionIds: list[str] = Field(default_factory=list, max_length=4)
    measureStart: int | None = Field(default=None, ge=0, le=999)
    measureEnd: int | None = Field(default=None, ge=0, le=999)
    sessionId: str | None = Field(default=None, max_length=64)
    includeQualityJudge: bool = False
    history: list[dict] = Field(default_factory=list, max_length=12)
    useByok: bool = True
    maxToolRounds: int = Field(default=5, ge=1, le=8)


@app.post("/api/ai/agent")
async def run_studio_music_agent(req: MusicAgentRequest):
    """Multi-turn tool-calling Music Studio Agent powered by the user's BYOK LLM / CLI Bridge with local fallback."""
    from services.mir_worker.music_agent import (
        LoadedEditionContext,
        MusicAgentHooks,
        run_music_agent,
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

    async def _load_edition(edition_id: str) -> LoadedEditionContext | None:
        async with factory() as session:
            ed = await session.get(EditionRow, edition_id)
            if not ed:
                return None
            work = await session.get(WorkRow, ed.work_id)
            if not work:
                return None
            try:
                xml_bytes = await asyncio.to_thread(storage.get_bytes, ed.storage_key)
            except Exception:
                return None
            ov_list = serialize_edition(ed)["overlays"]
            cache_key = (ed.id, ed.storage_key)
            parsed = _ASSISTANT_SCORE_CACHE.get(cache_key)
            if parsed is not None:
                _ASSISTANT_SCORE_CACHE.move_to_end(cache_key)
            else:
                try:
                    parsed = await asyncio.to_thread(parse_score_bytes, xml_bytes, f"{ed.id}.musicxml")
                except Exception:
                    return None
                _ASSISTANT_SCORE_CACHE[cache_key] = parsed
                while len(_ASSISTANT_SCORE_CACHE) > _ASSISTANT_SCORE_CACHE_MAX:
                    _ASSISTANT_SCORE_CACHE.popitem(last=False)
            return LoadedEditionContext(
                edition_id=ed.id,
                work_id=work.id,
                work_title=work.title,
                composer=work.composer,
                edition_label=ed.label,
                genre_profile=work.genre_profile,
                score=parsed,  # type: ignore[arg-type]
                xml_bytes=xml_bytes,
                overlays=ov_list,
            )

    async def _list_works_hook() -> list[dict]:
        async with factory() as session:
            rows = (
                await session.execute(select(WorkRow).order_by(desc(WorkRow.created_at)))
            ).scalars().all()
            return [serialize_work(w) for w in rows]

    async def _load_session_hook(sess_id: str | None, edition_id: str | None) -> dict | None:
        async with factory() as session:
            row: PracticeSessionRow | None = None
            if sess_id:
                row = await session.get(PracticeSessionRow, sess_id)
            elif edition_id:
                row = (
                    await session.execute(
                        select(PracticeSessionRow)
                        .where(PracticeSessionRow.edition_id == edition_id)
                        .order_by(desc(PracticeSessionRow.created_at))
                        .limit(1)
                    )
                ).scalar_one_or_none()
            if row and row.report_json:
                try:
                    return json.loads(row.report_json)
                except Exception:
                    return None
            return None

    async def _list_sessions_hook(edition_id: str | None) -> list[dict]:
        async with factory() as session:
            stmt = select(PracticeSessionRow).order_by(desc(PracticeSessionRow.created_at))
            if edition_id:
                stmt = stmt.where(PracticeSessionRow.edition_id == edition_id)
            rows = (await session.execute(stmt.limit(30))).scalars().all()
            out = []
            for r in rows:
                rep = json.loads(r.report_json)
                out.append(
                    {
                        "id": r.id,
                        "editionId": r.edition_id,
                        "workTitle": rep.get("workTitle", "Untitled"),
                        "overallScore": r.overall_score,
                        "scores": rep.get("scores", {}),
                        "createdAt": r.created_at.isoformat(),
                    }
                )
            return out

    async def _auto_annotate_hook(edition_id: str, genre_profile: str | None) -> dict:
        return await auto_annotate_sheet_edition(
            edition_id,
            AutoAnnotateRequest(genreProfile=genre_profile) if genre_profile else None,
        )

    async def _save_overlay_hook(
        edition_id: str, layer_type: str, name: str, items: list[dict]
    ) -> dict:
        async with factory() as session:
            ed = await session.get(EditionRow, edition_id)
            if not ed:
                raise ValueError(f"Edition '{edition_id}' not found.")
            existing_ovs = (
                await session.execute(
                    select(OverlayRow).where(
                        OverlayRow.edition_id == edition_id,
                        OverlayRow.layer_type == layer_type,
                        OverlayRow.source == "ai_agent",
                        OverlayRow.name == name,
                    )
                )
            ).scalars().all()
            for old_ov in existing_ovs:
                await session.delete(old_ov)
            ov = OverlayRow(
                id=f"ov-{uuid.uuid4().hex[:10]}",
                edition_id=edition_id,
                layer_type=layer_type,
                name=name[:255],
                source="ai_agent",
                visible=True,
                items_json=json.dumps(items),
            )
            session.add(ov)
            await session.commit()
            await session.refresh(ov)
            return serialize_overlay(ov)

    attached_editions: list[LoadedEditionContext] = []
    for eid in ed_ids:
        loaded = await _load_edition(eid)
        if loaded is not None:
            attached_editions.append(loaded)

    session_report = (
        await _load_session_hook(req.sessionId, ed_ids[0] if ed_ids else None)
        if req.sessionId
        else None
    )

    async def _manage_overlay_hook(overlay_id: str, action: str) -> dict:
        async with factory() as session:
            ov = await session.get(OverlayRow, overlay_id)
            if not ov:
                raise ValueError(f"Overlay '{overlay_id}' not found.")
            ed_id = ov.edition_id
            if action == "delete":
                await session.delete(ov)
                await session.commit()
                return {"deleted": True, "editionId": ed_id}
            if action == "toggle_visibility":
                ov.visible = not ov.visible
            elif action in ("accept_all", "reject_all"):
                target_status = "accepted" if action == "accept_all" else "rejected"
                items = json.loads(ov.items_json or "[]")
                for it in items:
                    if (it.get("status") or "proposed") == "proposed":
                        it["status"] = target_status
                ov.items_json = json.dumps(items)
            await session.commit()
            await session.refresh(ov)
            return serialize_overlay(ov)

    async def _create_edition_hook(
        title: str, composer: str, edition_label: str, genre_profile: str, xml_bytes: bytes
    ) -> dict:
        parsed = await asyncio.to_thread(parse_score_bytes, xml_bytes, f"{title}.musicxml")
        work_id = f"work-{uuid.uuid4().hex[:10]}"
        edition_id = f"ed-{uuid.uuid4().hex[:10]}"
        storage_key = f"sheets/{work_id}/{edition_id}/canonical.musicxml"
        await asyncio.to_thread(
            storage.put_bytes,
            storage_key,
            xml_bytes,
            "application/vnd.recordare.musicxml+xml",
        )
        try:
            async with factory() as session:
                work = WorkRow(
                    id=work_id,
                    title=title or parsed.title,
                    composer=composer or parsed.composer,
                    genre_profile=(
                        genre_profile
                        if genre_profile in ("classical", "pop_acg", "jazz", "contemporary")
                        else "classical"
                    ),
                    difficulty="Concert Study",
                )
                session.add(work)
                edition = EditionRow(
                    id=edition_id,
                    work_id=work_id,
                    label=edition_label or "AI Engraved Edition",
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
                session.add(edition)
                await session.commit()
                session.expire_all()
                reloaded_work = (
                    await session.execute(select(WorkRow).where(WorkRow.id == work_id))
                ).scalar_one()
                reloaded_ed = (
                    await session.execute(select(EditionRow).where(EditionRow.id == edition_id))
                ).scalar_one()
                return {
                    "work": serialize_work(reloaded_work),
                    "edition": serialize_edition(reloaded_ed),
                }
        except Exception:
            await asyncio.to_thread(storage.delete_key, storage_key)
            raise

    async def _manage_tags_hook(work_id: str, add: list[str], remove: list[str]) -> dict:
        async with factory() as session:
            reloaded = await _apply_work_tag_delta(session, work_id, add, remove, source="ai")
            return {"work": serialize_work(reloaded)}

    hooks = MusicAgentHooks(
        list_works=_list_works_hook,
        load_edition=_load_edition,
        load_session=_load_session_hook,
        list_sessions=_list_sessions_hook,
        auto_annotate_edition=_auto_annotate_hook,
        save_overlay=_save_overlay_hook,
        manage_overlay=_manage_overlay_hook,
        create_edition=_create_edition_hook,
        manage_tags=_manage_tags_hook,
    )

    settings = load_settings_raw()
    ai_cfg = settings.get("ai") or {}
    base_url = str(ai_cfg.get("baseUrl") or "").strip().rstrip("/")
    model = str(ai_cfg.get("coachModel") or "").strip()
    api_key = str(ai_cfg.get("apiKey") or "").strip()
    preset_id = str(ai_cfg.get("providerPreset") or "gemini").strip().lower()
    protocol = "anthropic" if preset_id == "anthropic" else "openai_compat"
    needs_key = preset_id in ("gemini", "anthropic", "openai", "openrouter")
    can_use_llm = bool(req.useByok and base_url and model and (not needs_key or api_key))

    llm_call = None
    if can_use_llm:

        async def _llm_call(proto: str, payload: dict) -> tuple[int, dict]:
            endpoint = f"{base_url}/messages" if proto == "anthropic" else f"{base_url}/chat/completions"
            try:
                return await forward_ai_proxy_request(
                    {
                        "url": endpoint,
                        "method": "POST",
                        "protocol": proto,
                        "apiKey": api_key,
                        "payload": payload,
                    }
                )
            except HTTPException as exc:
                return exc.status_code, {"detail": exc.detail}

        llm_call = _llm_call

    return await run_music_agent(
        question=clean_question,
        attached_editions=attached_editions,
        hooks=hooks,
        llm_call=llm_call,
        protocol=protocol,
        model=model,
        measure_start=req.measureStart,
        measure_end=req.measureEnd,
        session_id=req.sessionId,
        session_report=session_report,
        include_quality_judge=req.includeQualityJudge,
        history=req.history,
        max_tool_rounds=req.maxToolRounds,
    )




