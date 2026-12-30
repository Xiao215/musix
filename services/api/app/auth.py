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
from cryptography.fernet import Fernet, InvalidToken
from fastapi import Request

from .config import config
from .settings_store import load_settings_raw

SESSION_COOKIE_NAME = "musix_session"
OAUTH_STATE_COOKIE_NAME = "musix_oauth_state"
SESSION_TTL_SEC = 30 * 24 * 3600
OAUTH_STATE_TTL_SEC = 600
GOOGLE_DRIVE_SCOPES = "openid email profile https://www.googleapis.com/auth/drive.file"


def get_google_oauth_config() -> tuple[str, str, str, str]:
    """Resolve (client_id, client_secret, redirect_uri, source) from env first, then saved settings."""
    env_id = config.musix_google_client_id.strip()
    env_secret = config.musix_google_client_secret.strip()
    redirect_uri = config.musix_google_redirect_uri.strip()
    if env_id and env_secret:
        return env_id, env_secret, redirect_uri, "env"

    raw = load_settings_raw()
    g_cfg = raw.get("google") if isinstance(raw.get("google"), dict) else {}
    saved_id = str(g_cfg.get("clientId") or "").strip()
    saved_secret = str(g_cfg.get("clientSecret") or "").strip()
    if saved_id and saved_secret:
        return saved_id, saved_secret, redirect_uri, "settings"
    return env_id or saved_id, env_secret or saved_secret, redirect_uri, "none"


def is_google_oauth_configured() -> bool:
    cid, csec, _, _ = get_google_oauth_config()
    return bool(cid and csec)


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


def _get_fernet() -> Fernet:
    key_material = hashlib.sha256(b"musix-oauth-token-enc-v1:" + _get_session_secret()).digest()
    return Fernet(base64.urlsafe_b64encode(key_material))


def encrypt_secret(plaintext: str) -> str:
    raw = str(plaintext or "").strip()
    if not raw:
        return ""
    return _get_fernet().encrypt(raw.encode("utf-8")).decode("ascii")


def decrypt_secret(ciphertext: str) -> str:
    raw = str(ciphertext or "").strip()
    if not raw:
        return ""
    try:
        return _get_fernet().decrypt(raw.encode("ascii")).decode("utf-8")
    except (InvalidToken, ValueError):
        return ""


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


def create_oauth_pkce_bundle() -> tuple[str, str, str]:
    """Generate (state, code_challenge, signed_cookie_value) for RFC 7636 PKCE OAuth 2.0."""
    state = secrets.token_urlsafe(24)
    code_verifier = secrets.token_urlsafe(48)
    code_challenge = _b64u_encode(hashlib.sha256(code_verifier.encode("ascii")).digest())
    payload = {
        "st": state,
        "cv": code_verifier,
        "exp": int(time.time()) + OAUTH_STATE_TTL_SEC,
    }
    encoded = _b64u_encode(json.dumps(payload, separators=(",", ":")).encode("utf-8"))
    sig = hmac.new(_get_session_secret(), encoded.encode("ascii"), hashlib.sha256).digest()
    return state, code_challenge, f"{encoded}.{_b64u_encode(sig)}"


def verify_oauth_pkce_bundle(cookie_val: str | None, query_state: str | None) -> str | None:
    """Verify signed PKCE state cookie against query state and return code_verifier (or None)."""
    if not cookie_val or not query_state:
        return None
    if "." not in cookie_val:
        # Backward compatibility for simple plain-state tests
        return "" if hmac.compare_digest(cookie_val, query_state) else None
    encoded, sig_b64 = cookie_val.split(".", 1)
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
    stored_state = str(payload.get("st") or "")
    if not stored_state or not hmac.compare_digest(stored_state, query_state):
        return None
    return str(payload.get("cv") or "")


def build_google_auth_url(state: str, code_challenge: str = "") -> str:
    client_id, _, redirect_uri, _ = get_google_oauth_config()
    params = {
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": GOOGLE_DRIVE_SCOPES,
        "access_type": "offline",
        "include_granted_scopes": "true",
        "prompt": "consent select_account",
        "state": state,
    }
    if code_challenge:
        params["code_challenge"] = code_challenge
        params["code_challenge_method"] = "S256"
    return f"https://accounts.google.com/o/oauth2/v2/auth?{urlencode(params)}"


async def exchange_google_code(code: str, code_verifier: str = "") -> dict:
    """Exchange Google OAuth authorization code (+ PKCE verifier) for tokens & verified user profile."""
    client_id, client_secret, redirect_uri, _ = get_google_oauth_config()
    token_data = {
        "code": code,
        "client_id": client_id,
        "client_secret": client_secret,
        "redirect_uri": redirect_uri,
        "grant_type": "authorization_code",
    }
    if code_verifier:
        token_data["code_verifier"] = code_verifier

    async with httpx.AsyncClient(timeout=15.0) as client:
        token_resp = await client.post("https://oauth2.googleapis.com/token", data=token_data)
        token_resp.raise_for_status()
        tokens = token_resp.json()
        access_token = str(tokens.get("access_token") or "")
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
            "access_token": access_token,
            "refresh_token": str(tokens.get("refresh_token") or ""),
            "expires_in": int(tokens.get("expires_in") or 3600),
            "scope": str(tokens.get("scope") or ""),
        }


async def refresh_google_access_token(refresh_token: str) -> dict:
    """Refresh an expired Google OAuth access token using the stored offline refresh_token."""
    client_id, client_secret, _, _ = get_google_oauth_config()
    if not client_id or not client_secret:
        raise ValueError("Google OAuth credentials are not configured.")
    async with httpx.AsyncClient(timeout=15.0) as client:
        resp = await client.post(
            "https://oauth2.googleapis.com/token",
            data={
                "client_id": client_id,
                "client_secret": client_secret,
                "refresh_token": refresh_token,
                "grant_type": "refresh_token",
            },
        )
        resp.raise_for_status()
        tokens = resp.json()
        access_token = str(tokens.get("access_token") or "")
        if not access_token:
            raise ValueError("Google token refresh did not return an access token.")
        return {
            "access_token": access_token,
            "expires_in": int(tokens.get("expires_in") or 3600),
            "refresh_token": str(tokens.get("refresh_token") or ""),
        }


async def revoke_google_token(token: str) -> None:
    """Best-effort revocation of a Google OAuth token on user sign-out."""
    if not token:
        return
    try:
        async with httpx.AsyncClient(timeout=8.0) as client:
            await client.post("https://oauth2.googleapis.com/revoke", data={"token": token})
    except Exception:
        pass
