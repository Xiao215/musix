from __future__ import annotations

import json
import urllib.parse
from datetime import UTC, datetime, timedelta

import httpx
from fastapi.testclient import TestClient

from services.api.app import auth as auth_mod
from services.api.app import google_drive as drive_mod
from services.api.app import main as main_mod
from services.api.app.config import config
from services.api.app.db import UserRow, get_session_factory
from services.mir_worker.sample_scores import CURATED_SEED_WORKS


def test_google_oauth_pkce_config_encrypted_tokens_and_drive_sync(tmp_path, monkeypatch):
    # Isolate SQLite DB, settings file, and storage inside tmp_path
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(config, "musix_data_dir", str(data_dir))
    monkeypatch.setattr(config, "musix_database_url", f"sqlite+aiosqlite:///{data_dir / 'test.db'}")
    monkeypatch.setattr(config, "musix_settings_file", str(data_dir / "settings.json"))
    monkeypatch.setattr(config, "musix_google_client_id", "")
    monkeypatch.setattr(config, "musix_google_client_secret", "")
    monkeypatch.setattr(config, "musix_session_secret", "test-session-secret-0123456789abcdef")

    # 1. Verify Fernet token encryption at rest round-trips and never stores plaintext
    ct = auth_mod.encrypt_secret("ya29.super-secret-access-token")
    assert ct and "ya29.super-secret" not in ct
    assert auth_mod.decrypt_secret(ct) == "ya29.super-secret-access-token"

    with TestClient(main_mod.app) as client:
        # Initially unconfigured -> /api/auth/me reports False and /login returns 503
        me0 = client.get("/api/auth/me").json()
        assert me0["googleOAuthConfigured"] is False
        assert client.get("/api/auth/google/login", follow_redirects=False).status_code == 503

        # Reject malformed client ID
        bad_cfg = client.post(
            "/api/auth/google/config",
            json={"clientId": "not-a-google-id", "clientSecret": "GOCSPX-abc"},
        )
        assert bad_cfg.status_code == 400

        # Save valid credentials via UI config endpoint -> configured immediately (no restart!)
        good_cfg = client.post(
            "/api/auth/google/config",
            json={
                "clientId": "123456789-test.apps.googleusercontent.com",
                "clientSecret": "GOCSPX-test-secret-value",
            },
        )
        assert good_cfg.status_code == 200
        assert good_cfg.json()["googleOAuthConfigured"] is True
        assert good_cfg.json()["googleOAuthSource"] == "settings"

        # Settings GET masks the clientSecret
        st_masked = client.get("/api/settings").json()["settings"]
        assert "GOCSPX-test-secret-value" not in json.dumps(st_masked)

        # 2. Login issues RFC 7636 PKCE S256 redirect with drive.file scope
        login_resp = client.get("/api/auth/google/login", follow_redirects=False)
        assert login_resp.status_code == 302
        loc = login_resp.headers["location"]
        parsed_url = urllib.parse.urlparse(loc)
        qs = urllib.parse.parse_qs(parsed_url.query)
        assert parsed_url.netloc == "accounts.google.com"
        assert qs["code_challenge_method"] == ["S256"]
        assert len(qs["code_challenge"][0]) >= 40
        assert "https://www.googleapis.com/auth/drive.file" in qs["scope"][0]
        assert qs["access_type"] == ["offline"]
        state_val = qs["state"][0]

        # Tampered state is rejected
        bad_cb = client.get(
            "/api/auth/google/callback?code=fake&state=wrong-state",
            follow_redirects=False,
        )
        assert bad_cb.status_code == 400

        # 3. Valid callback exchanges code + code_verifier and persists encrypted tokens
        captured_verifier: list[str] = []

        async def _mock_exchange(code: str, code_verifier: str = "") -> dict:
            captured_verifier.append(code_verifier)
            return {
                "sub": "google-sub-42",
                "email": "pianist@example.com",
                "name": "Clara Schumann",
                "avatar_url": "https://example.com/avatar.png",
                "access_token": "ya29.initial-token",
                "refresh_token": "1//refresh-token-xyz",
                "expires_in": 3600,
                "scope": auth_mod.GOOGLE_DRIVE_SCOPES,
            }

        monkeypatch.setattr(main_mod, "exchange_google_code", _mock_exchange)
        # Prevent unmocked background task during callback from hitting real googleapis.com
        monkeypatch.setattr(main_mod, "_spawn_drive_task", lambda coro: coro.close())

        cb_resp = client.get(
            f"/api/auth/google/callback?code=auth-code-1&state={state_val}",
            follow_redirects=False,
        )
        assert cb_resp.status_code == 302
        assert "auth_connected=1" in cb_resp.headers["location"]
        assert captured_verifier and len(captured_verifier[0]) >= 32

        me1 = client.get("/api/auth/me").json()
        assert me1["user"]["email"] == "pianist@example.com"
        assert me1["user"]["driveConnected"] is True
        user_id = me1["user"]["id"]

        # Verify raw DB tokens are encrypted (never stored in plaintext)
        async def _check_db_tokens() -> None:
            factory = get_session_factory()
            async with factory() as session:
                u = await session.get(UserRow, user_id)
                assert u is not None
                assert u.google_access_token_enc != "ya29.initial-token"
                assert u.google_refresh_token_enc != "1//refresh-token-xyz"
                assert auth_mod.decrypt_secret(u.google_access_token_enc) == "ya29.initial-token"
                assert auth_mod.decrypt_secret(u.google_refresh_token_enc) == "1//refresh-token-xyz"
                # Force expiry to verify automatic refresh during Drive sync
                u.google_token_expires_at = datetime.now(UTC) - timedelta(minutes=5)
                await session.commit()

        import asyncio

        asyncio.run(_check_db_tokens())

        # 4. Bidirectional Google Drive sync: auto-refresh + push local + pull remote + skip unchanged
        refreshed_calls: list[str] = []

        async def _mock_refresh(rt: str) -> dict:
            refreshed_calls.append(rt)
            return {"access_token": "ya29.refreshed-token", "expires_in": 3600, "refresh_token": ""}

        monkeypatch.setattr(drive_mod, "refresh_google_access_token", _mock_refresh)

        remote_xml = CURATED_SEED_WORKS[0]["builder"]()
        remote_sha = drive_mod._compute_sync_hash(
            remote_xml,
            {
                "title": "Remote Nocturne Study",
                "composer": "Frédéric Chopin",
                "genreProfile": "classical",
                "difficulty": "Intermediate",
                "label": "Drive Edition",
                "tags": ["Nocturne", "Romantic"],
            },
        )
        drive_state: dict[str, dict] = {
            "remote-file-99": {
                "id": "remote-file-99",
                "name": "Remote Nocturne Study.musicxml",
                "appProperties": {
                    "musixWorkId": "work-remote99",
                    "musixEditionId": "ed-remote99",
                    "title": "Remote Nocturne Study",
                    "composer": "Frédéric Chopin",
                    "genreProfile": "classical",
                    "difficulty": "Intermediate",
                    "editionLabel": "Drive Edition",
                    "sourceType": "musicxml",
                    "tagsJson": json.dumps(["Nocturne", "Romantic"]),
                    "sha256": remote_sha,
                },
                "content": remote_xml,
            }
        }
        next_file_seq = [1]

        def _drive_handler(request: httpx.Request) -> httpx.Response:
            assert request.headers.get("Authorization") == "Bearer ya29.refreshed-token"
            path = request.url.path
            # Folder search / creation
            if request.method == "GET" and path == "/drive/v3/files":
                q = request.url.params.get("q", "")
                if "mimeType = 'application/vnd.google-apps.folder'" in q:
                    return httpx.Response(200, json={"files": []})
                return httpx.Response(
                    200,
                    json={
                        "files": [
                            {
                                "id": f["id"],
                                "name": f["name"],
                                "appProperties": f["appProperties"],
                            }
                            for f in drive_state.values()
                        ]
                    },
                )
            if request.method == "POST" and path == "/drive/v3/files":
                return httpx.Response(200, json={"id": "folder-musix-1"})
            if request.method == "GET" and path == "/drive/v3/files/folder-musix-1":
                return httpx.Response(
                    200,
                    json={
                        "id": "folder-musix-1",
                        "name": "Musix Sheets",
                        "trashed": False,
                        "mimeType": "application/vnd.google-apps.folder",
                    },
                )
            if request.method == "POST" and path == "/upload/drive/v3/files":
                fid = f"drive-up-{next_file_seq[0]}"
                next_file_seq[0] += 1
                raw_body = request.content.decode("utf-8", errors="ignore")
                meta_part = raw_body.split("application/json; charset=UTF-8\r\n\r\n", 1)[1].split(
                    "\r\n--", 1
                )[0]
                meta = json.loads(meta_part)
                drive_state[fid] = {
                    "id": fid,
                    "name": meta["name"],
                    "appProperties": meta.get("appProperties", {}),
                    "content": b"<score-partwise/>",
                }
                return httpx.Response(200, json={"id": fid})
            if request.method == "PATCH" and path.startswith("/upload/drive/v3/files/"):
                fid = path.rsplit("/", 1)[-1]
                raw_body = request.content.decode("utf-8", errors="ignore")
                meta_part = raw_body.split("application/json; charset=UTF-8\r\n\r\n", 1)[1].split(
                    "\r\n--", 1
                )[0]
                meta = json.loads(meta_part)
                if fid in drive_state:
                    drive_state[fid]["appProperties"] = meta.get("appProperties", {})
                return httpx.Response(200, json={"id": fid})
            if request.method == "GET" and path.startswith("/drive/v3/files/"):
                fid = path.rsplit("/", 1)[-1]
                return httpx.Response(200, content=drive_state[fid]["content"])
            return httpx.Response(404, json={"error": "not found"})

        orig_async_client = drive_mod.httpx.AsyncClient
        monkeypatch.setattr(
            drive_mod.httpx,
            "AsyncClient",
            lambda *a, **kw: orig_async_client(transport=httpx.MockTransport(_drive_handler)),
        )

        # First sync: refreshes expired token, pushes seeded local sheets, pulls remote-file-99!
        sync1 = client.post("/api/drive/sync")
        assert sync1.status_code == 200
        s1 = sync1.json()
        assert refreshed_calls == ["1//refresh-token-xyz"]
        assert s1["folderId"] == "folder-musix-1"
        assert s1["pushed"] >= 1
        assert s1["pulled"] == 1

        # Pulled remote sheet + tags now exist in local /api/works!
        works = client.get("/api/works").json()["works"]
        pulled_work = next((w for w in works if w["title"] == "Remote Nocturne Study"), None)
        assert pulled_work is not None
        assert {t["name"] for t in pulled_work["tags"]} == {"Nocturne", "Romantic"}

        # Second sync immediately after: nothing changed -> all skipped!
        sync2 = client.post("/api/drive/sync").json()
        assert sync2["pushed"] == 0
        assert sync2["updated"] == 0
        assert sync2["pulled"] == 0
        assert sync2["skipped"] >= 2

        # 5. Sign out wipes tokens and clears session cookie
        lo = client.post("/api/auth/logout")
        assert lo.status_code == 200
        assert client.get("/api/auth/me").json()["user"] is None
