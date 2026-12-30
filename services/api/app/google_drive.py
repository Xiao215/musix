from __future__ import annotations

import hashlib
import json
import logging
import re
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from services.mir_worker.score_parser import parse_score_bytes
from services.mir_worker.tag_service import new_tag_hue, normalize_tag_name

from .auth import decrypt_secret, encrypt_secret, refresh_google_access_token
from .db import EditionRow, TagRow, UserRow, WorkRow, WorkTagRow, get_session_factory
from .storage import storage

logger = logging.getLogger(__name__)

DRIVE_API_BASE = "https://www.googleapis.com/drive/v3"
DRIVE_UPLOAD_BASE = "https://www.googleapis.com/upload/drive/v3"
MUSIX_DRIVE_FOLDER_NAME = "Musix Sheets"
MUSICXML_MIME = "application/vnd.recordare.musicxml+xml"


class DriveAuthRequiredError(RuntimeError):
    """Raised when the user's Google Drive token is missing, expired, or revoked."""


def _sanitize_drive_filename(title: str, edition_id: str) -> str:
    clean = re.sub(r'[\\/:*?"<>|]+', " ", (title or "Piano Sheet").strip())
    clean = re.sub(r"\s+", " ", clean).strip()[:90] or f"sheet-{edition_id}"
    return f"{clean}.musicxml"


def _compute_sync_hash(xml_bytes: bytes, metadata: dict[str, Any]) -> str:
    h = hashlib.sha256()
    h.update(xml_bytes)
    h.update(b"\n::meta::\n")
    h.update(json.dumps(metadata, sort_keys=True, ensure_ascii=False).encode("utf-8"))
    return h.hexdigest()


def _build_multipart_body(metadata: dict[str, Any], content: bytes, mime_type: str) -> tuple[bytes, str]:
    boundary = f"musix_drive_{uuid.uuid4().hex}"
    meta_json = json.dumps(metadata, ensure_ascii=False).encode("utf-8")
    body = b"".join(
        [
            f"--{boundary}\r\n".encode("ascii"),
            b"Content-Type: application/json; charset=UTF-8\r\n\r\n",
            meta_json,
            f"\r\n--{boundary}\r\n".encode("ascii"),
            f"Content-Type: {mime_type}\r\n\r\n".encode("ascii"),
            content,
            f"\r\n--{boundary}--\r\n".encode("ascii"),
        ]
    )
    return body, f"multipart/related; boundary={boundary}"


async def ensure_valid_access_token(user: UserRow, session: AsyncSession) -> str:
    """Return a valid Google OAuth access token for `user`, refreshing automatically if expiring."""
    access_token = decrypt_secret(user.google_access_token_enc)
    refresh_token = decrypt_secret(user.google_refresh_token_enc)
    now = datetime.now(UTC)

    exp = user.google_token_expires_at
    if exp is not None and exp.tzinfo is None:
        exp = exp.replace(tzinfo=UTC)

    if access_token and exp is not None and exp > now + timedelta(seconds=120):
        return access_token

    if not refresh_token:
        if access_token and exp is None:
            return access_token
        raise DriveAuthRequiredError(
            "Your Google Drive session expired. Please sign in with Google again."
        )

    try:
        refreshed = await refresh_google_access_token(refresh_token)
    except Exception as exc:
        raise DriveAuthRequiredError(
            "Google Drive authorization expired or was revoked. Please sign in with Google again."
        ) from exc

    new_access = refreshed["access_token"]
    user.google_access_token_enc = encrypt_secret(new_access)
    if refreshed.get("refresh_token"):
        user.google_refresh_token_enc = encrypt_secret(refreshed["refresh_token"])
    user.google_token_expires_at = now + timedelta(seconds=max(60, int(refreshed["expires_in"])))
    await session.commit()
    return new_access


async def ensure_musix_folder(
    client: httpx.AsyncClient,
    access_token: str,
    cached_folder_id: str = "",
) -> str:
    """Find or create the 'Musix Sheets' folder in the user's Google Drive."""
    headers = {"Authorization": f"Bearer {access_token}"}

    if cached_folder_id:
        resp = await client.get(
            f"{DRIVE_API_BASE}/files/{cached_folder_id}",
            params={"fields": "id,name,trashed,mimeType"},
            headers=headers,
        )
        if resp.status_code == 200:
            data = resp.json()
            if (
                not data.get("trashed")
                and data.get("mimeType") == "application/vnd.google-apps.folder"
            ):
                return str(data["id"])

    query = (
        f"name = '{MUSIX_DRIVE_FOLDER_NAME}' and "
        "mimeType = 'application/vnd.google-apps.folder' and trashed = false"
    )
    list_resp = await client.get(
        f"{DRIVE_API_BASE}/files",
        params={"q": query, "spaces": "drive", "fields": "files(id,name)", "pageSize": 5},
        headers=headers,
    )
    list_resp.raise_for_status()
    files = list_resp.json().get("files") or []
    if files:
        return str(files[0]["id"])

    create_resp = await client.post(
        f"{DRIVE_API_BASE}/files",
        params={"fields": "id"},
        headers={**headers, "Content-Type": "application/json"},
        json={
            "name": MUSIX_DRIVE_FOLDER_NAME,
            "mimeType": "application/vnd.google-apps.folder",
        },
    )
    create_resp.raise_for_status()
    return str(create_resp.json()["id"])


async def upload_or_update_sheet(
    client: httpx.AsyncClient,
    access_token: str,
    folder_id: str,
    filename: str,
    xml_bytes: bytes,
    app_properties: dict[str, str],
    existing_file_id: str | None = None,
) -> str:
    """Create or update a canonical MusicXML sheet file inside the user's Google Drive folder."""
    headers = {"Authorization": f"Bearer {access_token}"}

    if existing_file_id:
        meta = {"name": filename, "appProperties": app_properties}
        body, content_type = _build_multipart_body(meta, xml_bytes, MUSICXML_MIME)
        resp = await client.patch(
            f"{DRIVE_UPLOAD_BASE}/files/{existing_file_id}",
            params={"uploadType": "multipart", "fields": "id"},
            headers={**headers, "Content-Type": content_type},
            content=body,
        )
        if resp.status_code == 200:
            return str(resp.json()["id"])
        if resp.status_code != 404:
            resp.raise_for_status()

    meta = {
        "name": filename,
        "parents": [folder_id],
        "mimeType": MUSICXML_MIME,
        "appProperties": app_properties,
    }
    body, content_type = _build_multipart_body(meta, xml_bytes, MUSICXML_MIME)
    resp = await client.post(
        f"{DRIVE_UPLOAD_BASE}/files",
        params={"uploadType": "multipart", "fields": "id"},
        headers={**headers, "Content-Type": content_type},
        content=body,
    )
    resp.raise_for_status()
    return str(resp.json()["id"])


async def list_drive_sheets(
    client: httpx.AsyncClient,
    access_token: str,
    folder_id: str,
) -> list[dict[str, Any]]:
    """List all non-trashed MusicXML sheet files in the user's Musix Drive folder."""
    headers = {"Authorization": f"Bearer {access_token}"}
    out: list[dict[str, Any]] = []
    page_token: str | None = None
    while True:
        params: dict[str, Any] = {
            "q": f"'{folder_id}' in parents and trashed = false",
            "spaces": "drive",
            "fields": "nextPageToken,files(id,name,modifiedTime,appProperties)",
            "pageSize": 100,
        }
        if page_token:
            params["pageToken"] = page_token
        resp = await client.get(f"{DRIVE_API_BASE}/files", params=params, headers=headers)
        resp.raise_for_status()
        payload = resp.json()
        out.extend(payload.get("files") or [])
        page_token = payload.get("nextPageToken")
        if not page_token:
            break
    return out


async def download_drive_file(
    client: httpx.AsyncClient,
    access_token: str,
    file_id: str,
) -> bytes:
    headers = {"Authorization": f"Bearer {access_token}"}
    resp = await client.get(
        f"{DRIVE_API_BASE}/files/{file_id}",
        params={"alt": "media"},
        headers=headers,
    )
    resp.raise_for_status()
    return resp.content


async def trash_drive_file(
    client: httpx.AsyncClient,
    access_token: str,
    file_id: str,
) -> None:
    headers = {"Authorization": f"Bearer {access_token}", "Content-Type": "application/json"}
    resp = await client.patch(
        f"{DRIVE_API_BASE}/files/{file_id}",
        headers=headers,
        json={"trashed": True},
    )
    if resp.status_code not in (200, 404):
        resp.raise_for_status()


def _work_app_properties(work: WorkRow, edition: EditionRow, sync_sha: str) -> dict[str, str]:
    tag_names = sorted(
        {wt.tag.name for wt in (work.work_tags or []) if wt.tag is not None},
        key=str.lower,
    )
    # Google Drive appProperties limits each key+value pair to 124 bytes UTF-8
    tags_str = json.dumps(tag_names, ensure_ascii=False)
    while len(tags_str.encode("utf-8")) > 105 and tag_names:
        tag_names.pop()
        tags_str = json.dumps(tag_names, ensure_ascii=False)
    return {
        "musixWorkId": work.id[:64],
        "musixEditionId": edition.id[:64],
        "title": (work.title or "")[:90],
        "composer": (work.composer or "")[:90],
        "genreProfile": (work.genre_profile or "classical")[:32],
        "difficulty": (work.difficulty or "Intermediate")[:48],
        "editionLabel": (edition.label or "Primary Edition")[:64],
        "sourceType": (edition.source_type or "musicxml")[:32],
        "tagsJson": tags_str,
        "sha256": sync_sha[:64],
    }


async def _ensure_tags_for_work(
    session: AsyncSession,
    work_id: str,
    tag_names: list[str],
) -> None:
    for raw_name in tag_names:
        clean = normalize_tag_name(str(raw_name))
        if not clean:
            continue
        lower = clean.lower()
        tag = (
            await session.execute(select(TagRow).where(TagRow.name_lower == lower))
        ).scalar_one_or_none()
        if tag is None:
            tag = TagRow(
                id=f"tag-{uuid.uuid4().hex[:8]}",
                name=clean,
                name_lower=lower,
                hue=new_tag_hue(clean),
            )
            session.add(tag)
            await session.flush()
        link = (
            await session.execute(
                select(WorkTagRow).where(
                    WorkTagRow.work_id == work_id, WorkTagRow.tag_id == tag.id
                )
            )
        ).scalar_one_or_none()
        if link is None:
            session.add(WorkTagRow(work_id=work_id, tag_id=tag.id, source="drive_sync"))


async def sync_user_library_with_drive(
    user_id: str,
    bind_unowned: bool = True,
) -> dict[str, Any]:
    """Perform a full bidirectional sync between local SQLite/storage and Google Drive 'Musix Sheets'."""
    factory = get_session_factory()
    async with factory() as session:
        user = await session.get(UserRow, user_id)
        if user is None:
            raise DriveAuthRequiredError("User account not found. Please sign in again.")

        access_token = await ensure_valid_access_token(user, session)

        if bind_unowned:
            unowned_works = (
                await session.execute(select(WorkRow).where(WorkRow.owner_user_id.is_(None)))
            ).scalars().all()
            for w in unowned_works:
                w.owner_user_id = user_id
            if unowned_works:
                await session.commit()

        async with httpx.AsyncClient(timeout=30.0) as client:
            folder_id = await ensure_musix_folder(client, access_token, user.drive_folder_id or "")
            if folder_id != user.drive_folder_id:
                user.drive_folder_id = folder_id
                await session.commit()

            remote_files = await list_drive_sheets(client, access_token, folder_id)
            remote_by_id = {str(f["id"]): f for f in remote_files if f.get("id")}
            remote_by_edition_id: dict[str, dict[str, Any]] = {}
            for rf in remote_files:
                props = rf.get("appProperties") or {}
                ed_id = str(props.get("musixEditionId") or "").strip()
                if ed_id:
                    remote_by_edition_id[ed_id] = rf

            local_works = (
                await session.execute(
                    select(WorkRow).where(
                        or_(WorkRow.owner_user_id == user_id, WorkRow.owner_user_id.is_(None))
                    )
                )
            ).scalars().all()

            known_drive_ids: set[str] = set()
            known_edition_ids: set[str] = set()
            pushed = 0
            updated = 0
            skipped = 0

            # 1. Push local works -> Google Drive
            for work in local_works:
                for ed in work.editions:
                    known_edition_ids.add(ed.id)
                    try:
                        xml_bytes = storage.get_bytes(ed.storage_key)
                    except FileNotFoundError:
                        continue

                    tag_names = sorted(
                        {wt.tag.name for wt in (work.work_tags or []) if wt.tag is not None},
                        key=str.lower,
                    )
                    sync_meta = {
                        "title": work.title,
                        "composer": work.composer,
                        "genreProfile": work.genre_profile,
                        "difficulty": work.difficulty,
                        "label": ed.label,
                        "tags": tag_names,
                    }
                    sync_sha = _compute_sync_hash(xml_bytes, sync_meta)

                    existing_fid = ed.drive_file_id
                    if existing_fid and existing_fid not in remote_by_id:
                        existing_fid = None
                    if not existing_fid and ed.id in remote_by_edition_id:
                        existing_fid = str(remote_by_edition_id[ed.id]["id"])
                        ed.drive_file_id = existing_fid

                    if existing_fid:
                        known_drive_ids.add(existing_fid)
                        remote_sha = str(
                            (remote_by_id.get(existing_fid, {}).get("appProperties") or {}).get(
                                "sha256", ""
                            )
                        )
                        if ed.drive_synced_sha256 == sync_sha and (
                            not remote_sha or remote_sha == sync_sha
                        ):
                            skipped += 1
                            continue

                    app_props = _work_app_properties(work, ed, sync_sha)
                    filename = _sanitize_drive_filename(work.title, ed.id)
                    fid = await upload_or_update_sheet(
                        client,
                        access_token,
                        folder_id,
                        filename,
                        xml_bytes,
                        app_props,
                        existing_file_id=existing_fid,
                    )
                    was_existing = bool(existing_fid)
                    ed.drive_file_id = fid
                    ed.drive_synced_sha256 = sync_sha
                    known_drive_ids.add(fid)
                    if was_existing:
                        updated += 1
                    else:
                        pushed += 1

            # 2. Pull remote Drive sheets that don't exist locally yet
            pulled = 0
            for rf in remote_files:
                fid = str(rf.get("id") or "")
                if not fid or fid in known_drive_ids:
                    continue
                props = rf.get("appProperties") or {}
                remote_ed_id = str(props.get("musixEditionId") or "").strip()
                if remote_ed_id and remote_ed_id in known_edition_ids:
                    continue
                name = str(rf.get("name") or "Synced Sheet.musicxml")
                if not name.lower().endswith((".musicxml", ".xml", ".mxl")) and not remote_ed_id:
                    continue

                try:
                    xml_bytes = await download_drive_file(client, access_token, fid)
                    parsed = parse_score_bytes(xml_bytes, name)
                except Exception as exc:
                    logger.warning("Skipping unreadable Google Drive sheet %s: %s", fid, exc)
                    continue

                work_id = f"work-{uuid.uuid4().hex[:10]}"
                edition_id = (
                    remote_ed_id
                    if (remote_ed_id and remote_ed_id.startswith("ed-") and remote_ed_id not in known_edition_ids)
                    else f"ed-{uuid.uuid4().hex[:10]}"
                )
                storage_key = f"sheets/{work_id}/{edition_id}/canonical.musicxml"
                storage.put_bytes(storage_key, xml_bytes, MUSICXML_MIME)

                title = str(props.get("title") or parsed.title or name.rsplit(".", 1)[0]).strip()
                composer = str(props.get("composer") or parsed.composer or "Unknown Composer").strip()
                remote_tags_clean: list[str] = []
                try:
                    raw_tags = json.loads(props.get("tagsJson") or "[]")
                    if isinstance(raw_tags, list):
                        remote_tags_clean = sorted(
                            {normalize_tag_name(str(t)) for t in raw_tags if normalize_tag_name(str(t))},
                            key=str.lower,
                        )
                except Exception:
                    remote_tags_clean = []

                pulled_meta = {
                    "title": title,
                    "composer": composer,
                    "genreProfile": str(props.get("genreProfile") or "classical"),
                    "difficulty": str(props.get("difficulty") or "Intermediate"),
                    "label": str(props.get("editionLabel") or "Synced from Drive"),
                    "tags": remote_tags_clean,
                }
                pulled_sha = _compute_sync_hash(xml_bytes, pulled_meta)

                work = WorkRow(
                    id=work_id,
                    owner_user_id=user_id,
                    title=title,
                    composer=composer,
                    genre_profile=pulled_meta["genreProfile"],
                    difficulty=pulled_meta["difficulty"],
                )
                edition = EditionRow(
                    id=edition_id,
                    work_id=work_id,
                    label=pulled_meta["label"],
                    source_type=str(props.get("sourceType") or "drive_sync"),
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
                    drive_file_id=fid,
                    drive_synced_sha256=pulled_sha,
                )
                work.editions.append(edition)
                session.add(work)
                await session.flush()

                if remote_tags_clean:
                    await _ensure_tags_for_work(session, work_id, remote_tags_clean)

                known_drive_ids.add(fid)
                known_edition_ids.add(edition_id)
                pulled += 1

            now = datetime.now(UTC)
            user.last_drive_sync_at = now
            await session.commit()

            return {
                "ok": True,
                "folderId": folder_id,
                "folderName": MUSIX_DRIVE_FOLDER_NAME,
                "pushed": pushed,
                "updated": updated,
                "pulled": pulled,
                "skipped": skipped,
                "totalRemote": len(known_drive_ids),
                "lastSyncAt": now.isoformat(),
            }


async def sync_work_to_drive_best_effort(user_id: str | None, work_id: str) -> None:
    """Background helper: upload/update a single work's editions to Google Drive if user is signed in."""
    if not user_id or not work_id:
        return
    try:
        factory = get_session_factory()
        async with factory() as session:
            user = await session.get(UserRow, user_id)
            work = await session.get(WorkRow, work_id)
            if user is None or work is None:
                return
            if not (user.google_refresh_token_enc or user.google_access_token_enc):
                return
            access_token = await ensure_valid_access_token(user, session)
            async with httpx.AsyncClient(timeout=20.0) as client:
                folder_id = await ensure_musix_folder(
                    client, access_token, user.drive_folder_id or ""
                )
                if folder_id != user.drive_folder_id:
                    user.drive_folder_id = folder_id
                for ed in work.editions:
                    try:
                        xml_bytes = storage.get_bytes(ed.storage_key)
                    except FileNotFoundError:
                        continue
                    tag_names = sorted(
                        {wt.tag.name for wt in (work.work_tags or []) if wt.tag is not None},
                        key=str.lower,
                    )
                    sync_sha = _compute_sync_hash(
                        xml_bytes,
                        {
                            "title": work.title,
                            "composer": work.composer,
                            "genreProfile": work.genre_profile,
                            "difficulty": work.difficulty,
                            "label": ed.label,
                            "tags": tag_names,
                        },
                    )
                    if ed.drive_file_id and ed.drive_synced_sha256 == sync_sha:
                        continue
                    fid = await upload_or_update_sheet(
                        client,
                        access_token,
                        folder_id,
                        _sanitize_drive_filename(work.title, ed.id),
                        xml_bytes,
                        _work_app_properties(work, ed, sync_sha),
                        existing_file_id=ed.drive_file_id,
                    )
                    ed.drive_file_id = fid
                    ed.drive_synced_sha256 = sync_sha
                user.last_drive_sync_at = datetime.now(UTC)
                await session.commit()
    except Exception as exc:
        logger.debug("Background Google Drive work sync skipped for %s: %s", work_id, exc)


async def trash_drive_files_best_effort(user_id: str | None, file_ids: list[str]) -> None:
    """Background helper: move deleted sheet files to Google Drive Trash."""
    clean_ids = [fid for fid in file_ids if fid]
    if not user_id or not clean_ids:
        return
    try:
        factory = get_session_factory()
        async with factory() as session:
            user = await session.get(UserRow, user_id)
            if user is None or not (user.google_refresh_token_enc or user.google_access_token_enc):
                return
            access_token = await ensure_valid_access_token(user, session)
            async with httpx.AsyncClient(timeout=15.0) as client:
                for fid in clean_ids:
                    try:
                        await trash_drive_file(client, access_token, fid)
                    except Exception:
                        pass
    except Exception as exc:
        logger.debug("Background Google Drive trash skipped: %s", exc)
