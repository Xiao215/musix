from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import time
from urllib.parse import urlencode

import httpx
from fastapi import Request

from .config import config

SESSION_COOKIE_NAME = "musix_session"
OAUTH_STATE_COOKIE_NAME = "musix_oauth_state"
SESSION_TTL_SEC = 30 * 24 * 3600


def is_google_oauth_configured() -> bool:
    return bool(config.musix_google_client_id.strip() and config.musix_google_client_secret.strip())


def _get_session_secret() -> bytes:
    if config.musix_session_secret.strip():
        return config.musix_session_secret.strip().encode("utf-8")
    secret_path = config.data_path / ".session_secret"
    if secret_path.exists():
        val = secret_path.read_text(encoding="utf-8").strip()
        if len(val) >= 32:
            return val.encode("utf-8")
    generated = secrets.token_hex(32)
    secret_path.parent.mkdir(parents=True, exist_ok=True)
    secret_path.write_text(generated, encoding="utf-8")
    try:
        os.chmod(secret_path, 0o600)
    except OSError:
        pass
    return generated.encode("utf-8")


def _b64u_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _b64u_decode(s: str) -> bytes:
    pad = "=" * ((4 - len(s) % 4) % 4)
    return base64.urlsafe_b64decode(s + pad)


def create_session_token(user_id: str) -> str:
    payload = {"uid": user_id, "exp": int(time.time()) + SESSION_TTL_SEC}
    encoded = _b64u_encode(json.dumps(payload, separators=(",", ":")).encode("utf-8"))
    sig = hmac.new(_get_session_secret(), encoded.encode("ascii"), hashlib.sha256).digest()
    return f"{encoded}.{_b64u_encode(sig)}"


def verify_session_token(token: str | None) -> str | None:
    if not token or "." not in token:
        return None
    parts = token.split(".", 1)
    if len(parts) != 2:
        return None
    encoded, sig_b64 = parts
    expected_sig = hmac.new(_get_session_secret(), encoded.encode("ascii"), hashlib.sha256).digest()
    try:
        provided_sig = _b64u_decode(sig_b64)
    except Exception:
        return None
    if not hmac.compare_digest(expected_sig, provided_sig):
        return None
    try:
        payload = json.loads(_b64u_decode(encoded).decode("utf-8"))
    except Exception:
        return None
    if int(payload.get("exp", 0)) < int(time.time()):
        return None
    uid = payload.get("uid")
    return str(uid) if isinstance(uid, str) and uid else None


def get_current_user_id(request: Request) -> str | None:
    return verify_session_token(request.cookies.get(SESSION_COOKIE_NAME))


def create_oauth_state() -> str:
    return secrets.token_urlsafe(24)


def verify_oauth_state(cookie_val: str | None, query_val: str | None) -> bool:
    if not cookie_val or not query_val:
        return False
    return hmac.compare_digest(cookie_val, query_val)


def build_google_auth_url(state: str) -> str:
    params = {
        "client_id": config.musix_google_client_id.strip(),
        "redirect_uri": config.musix_google_redirect_uri.strip(),
        "response_type": "code",
        "scope": "openid email profile https://www.googleapis.com/auth/drive.file",
        "access_type": "offline",
        "prompt": "select_account",
        "state": state,
    }
    return f"https://accounts.google.com/o/oauth2/v2/auth?{urlencode(params)}"


async def exchange_google_code(code: str) -> dict:
    """Exchange Google OAuth authorization code for verified user profile."""
    async with httpx.AsyncClient(timeout=15.0) as client:
        token_resp = await client.post(
            "https://oauth2.googleapis.com/token",
            data={
                "code": code,
                "client_id": config.musix_google_client_id.strip(),
                "client_secret": config.musix_google_client_secret.strip(),
                "redirect_uri": config.musix_google_redirect_uri.strip(),
                "grant_type": "authorization_code",
            },
        )
        token_resp.raise_for_status()
        tokens = token_resp.json()
        access_token = tokens.get("access_token")
        if not access_token:
            raise ValueError("Google OAuth did not return an access token.")

        user_resp = await client.get(
            "https://www.googleapis.com/oauth2/v3/userinfo",
            headers={"Authorization": f"Bearer {access_token}"},
        )
        user_resp.raise_for_status()
        profile = user_resp.json()
        if not profile.get("sub") or not profile.get("email"):
            raise ValueError("Google profile missing required sub/email fields.")
        return {
            "sub": str(profile["sub"]),
            "email": str(profile["email"]),
            "name": str(profile.get("name") or profile["email"].split("@")[0]),
            "avatar_url": str(profile.get("picture") or ""),
        }
