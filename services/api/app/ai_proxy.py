from __future__ import annotations

import asyncio
import ipaddress
import re
import socket
from dataclasses import dataclass
from urllib.parse import urlparse

import httpx
from fastapi import HTTPException

from .config import config
from .settings_store import is_masked, load_settings_raw

STANDARD_LOCAL_LLM_PORTS = {11434, 1234, 8317, 8000, 8080, 8787, 8880, 11435}

BLOCKED_METADATA_HOSTS = {
    "metadata",
    "metadata.google.internal",
    "metadata.goog",
    "instance-data",
    "169.254.169.254",
    "fd00:ec2::254",
}

CGNAT_NET = ipaddress.ip_network("100.64.0.0/10")
AWS_IPV6_IMDS = ipaddress.ip_address("fd00:ec2::254")
NAT64_NET = ipaddress.ip_network("64:ff9b::/96")

# Strictly anchored AI endpoint paths (no trailing traversal or arbitrary paths)
ALLOWED_GET_PATH = re.compile(r"^(?:/[\w.-]+){0,3}/(?:models|tags)/?$", re.IGNORECASE)
ALLOWED_POST_PATH = re.compile(
    r"^(?:/[\w.-]+){0,3}(?:/chat/completions|/completions|/responses|/messages|/embeddings"
    r"|/audio/(?:speech|transcriptions|translations)|/api/(?:chat|generate))/?$",
    re.IGNORECASE,
)


@dataclass
class SafeUrlCheck:
    url: str
    hostname: str
    port: int
    pathname: str
    origin: str
    is_loopback: bool


def _normalize_origin(scheme: str, hostname: str, port: int | None) -> str:
    default_port = 443 if scheme == "https" else 80
    effective_port = port or default_port
    if effective_port == default_port:
        return f"{scheme.lower()}://{hostname.lower()}"
    return f"{scheme.lower()}://{hostname.lower()}:{effective_port}"


def _classify_ip(ip_str: str) -> str:
    """Classify an IPv4/IPv6 address into: public, loopback, private, cgnat, metadata, link_local, reserved."""
    ip = ipaddress.ip_address(ip_str.split("%")[0])
    if isinstance(ip, ipaddress.IPv6Address):
        if ip == AWS_IPV6_IMDS:
            return "metadata"
        if ip.ipv4_mapped is not None:
            ip = ip.ipv4_mapped
        elif ip in NAT64_NET:
            # Extract embedded IPv4 from NAT64 well-known prefix 64:ff9b::/96
            ip = ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF)
        elif ip.sixtofour is not None:
            ip = ip.sixtofour
        elif ip.teredo is not None:
            return "reserved"

    if ip.is_loopback:
        return "loopback"
    if ip.is_link_local:
        return "link_local"
    if ip.is_multicast or ip.is_reserved or ip.is_unspecified:
        return "reserved"
    if isinstance(ip, ipaddress.IPv4Address) and ip in CGNAT_NET:
        return "cgnat"
    if ip.is_private:
        return "private"
    return "public"


def _is_forbidden_ip(ip_str: str) -> tuple[bool, bool]:
    """Returns (is_forbidden_non_loopback, is_loopback), unwrapping IPv4-mapped IPv6."""
    cat = _classify_ip(ip_str)
    if cat == "loopback":
        return False, True
    if cat == "public":
        return False, False
    return True, False


def _validate_url_syntax(target_url: str, method: str) -> tuple[str, str, str, int, str, str]:
    raw = str(target_url or "").strip()
    if "\\" in raw:
        raise HTTPException(status_code=403, detail="Backslashes are not allowed in proxy URLs")
    parsed = urlparse(raw)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise HTTPException(status_code=403, detail="Invalid or unsupported AI proxy URL scheme")
    if parsed.username or parsed.password:
        raise HTTPException(status_code=403, detail="Embedded URL credentials are not permitted")

    hostname = parsed.hostname.lower().rstrip(".")
    if hostname in BLOCKED_METADATA_HOSTS:
        raise HTTPException(
            status_code=403,
            detail="Blocked private, link-local, or cloud-metadata IP target",
        )

    pathname = parsed.path or "/"
    segments = [seg for seg in pathname.split("/") if seg]
    if any(seg in (".", "..") or "%2e" in seg.lower() for seg in segments):
        raise HTTPException(status_code=403, detail="Path traversal segments are not allowed")

    if method == "GET":
        if not ALLOWED_GET_PATH.match(pathname):
            raise HTTPException(
                status_code=403, detail=f"Unsupported AI proxy GET endpoint path ({pathname})"
            )
    else:
        if not ALLOWED_POST_PATH.match(pathname):
            raise HTTPException(
                status_code=403, detail=f"Unsupported AI proxy POST endpoint path ({pathname})"
            )

    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    origin = _normalize_origin(parsed.scheme, hostname, port)
    return raw, parsed.scheme, hostname, port, pathname, origin


def _check_resolved_ips(
    resolved_ips: list[str],
    scheme: str,
    hostname: str,
    port: int,
    origin: str,
    server_port: int | None,
    allowed_local_origins: set[str] | None,
) -> bool:
    allowed_origins = {o.lower() for o in (allowed_local_origins or set()) if o}
    is_configured_origin = origin.lower() in allowed_origins
    # HTTPS Tailscale MagicDNS (*.ts.net) endpoints resolve inside the user's Tailnet (100.64.0.0/10)
    is_https_tailnet_host = scheme.lower() == "https" and hostname.endswith(".ts.net")

    is_loopback = False
    for ip_str in resolved_ips:
        cat = _classify_ip(ip_str)
        if cat == "loopback":
            is_loopback = True
            continue
        if cat == "public":
            continue
        if cat in ("link_local", "metadata", "reserved"):
            raise HTTPException(
                status_code=403,
                detail="Blocked private, link-local, or cloud-metadata IP target",
            )
        if cat == "cgnat":
            if is_configured_origin or is_https_tailnet_host:
                continue
            raise HTTPException(
                status_code=403,
                detail="Blocked private, link-local, or cloud-metadata IP target",
            )
        if cat == "private":
            if is_configured_origin:
                continue
            raise HTTPException(
                status_code=403,
                detail="Blocked private, link-local, or cloud-metadata IP target",
            )

    if is_loopback:
        effective_self_port = server_port if server_port is not None else config.musix_port
        if port == effective_self_port:
            raise HTTPException(status_code=403, detail="Blocked loopback self-call to Musix API port")
        if not is_configured_origin and port not in STANDARD_LOCAL_LLM_PORTS:
            raise HTTPException(
                status_code=403,
                detail="Blocked local proxy target (configure baseUrl in Settings or use a standard local LLM port)",
            )
    return is_loopback


def validate_ai_outbound_url(
    target_url: str,
    method: str,
    server_port: int | None = None,
    allowed_local_origins: set[str] | None = None,
) -> SafeUrlCheck:
    """Synchronous validator (used in unit tests & non-async helpers)."""
    raw, scheme, hostname, port, pathname, origin = _validate_url_syntax(target_url, method)
    try:
        ipaddress.ip_address(hostname)
        resolved_ips = [hostname]
    except ValueError:
        try:
            infos = socket.getaddrinfo(hostname, port, type=socket.SOCK_STREAM)
            resolved_ips = list({info[4][0] for info in infos})
        except socket.gaierror as exc:
            raise HTTPException(status_code=502, detail=f"DNS resolution failed: {exc}") from exc

    is_loopback = _check_resolved_ips(
        resolved_ips, scheme, hostname, port, origin, server_port, allowed_local_origins
    )
    return SafeUrlCheck(
        url=raw,
        hostname=hostname,
        port=port,
        pathname=pathname,
        origin=origin,
        is_loopback=is_loopback,
    )


async def validate_ai_outbound_url_async(
    target_url: str,
    method: str,
    server_port: int | None = None,
    allowed_local_origins: set[str] | None = None,
) -> SafeUrlCheck:
    """Async DNS-resolving SSRF guard (never blocks FastAPI event loop)."""
    raw, scheme, hostname, port, pathname, origin = _validate_url_syntax(target_url, method)
    try:
        ipaddress.ip_address(hostname)
        resolved_ips = [hostname]
    except ValueError:
        try:
            loop = asyncio.get_running_loop()
            infos = await loop.getaddrinfo(hostname, port, type=socket.SOCK_STREAM)
            resolved_ips = list({info[4][0] for info in infos})
        except socket.gaierror as exc:
            raise HTTPException(status_code=502, detail=f"DNS resolution failed: {exc}") from exc

    is_loopback = _check_resolved_ips(
        resolved_ips, scheme, hostname, port, origin, server_port, allowed_local_origins
    )
    return SafeUrlCheck(
        url=raw,
        hostname=hostname,
        port=port,
        pathname=pathname,
        origin=origin,
        is_loopback=is_loopback,
    )


def _configured_ai_origin() -> str | None:
    settings = load_settings_raw()
    base = str((settings.get("ai") or {}).get("baseUrl", "")).strip()
    if not base:
        return None
    p = urlparse(base)
    if p.scheme in ("http", "https") and p.hostname:
        return _normalize_origin(p.scheme, p.hostname, p.port)
    return None


def resolve_proxy_api_key(req_key: str, target_origin: str) -> str:
    """Only inject stored secret key when the target origin matches the user's configured AI baseUrl."""
    cleaned = str(req_key or "").strip()
    if cleaned and not is_masked(cleaned):
        return cleaned
    configured_origin = _configured_ai_origin()
    if configured_origin and target_origin.lower() == configured_origin.lower():
        return str((load_settings_raw().get("ai") or {}).get("apiKey", "")).strip()
    return ""


async def forward_ai_proxy_request(body: dict) -> tuple[int, dict]:
    target_url = str(body.get("url") or "").strip()
    method = "GET" if str(body.get("method", "POST")).upper() == "GET" else "POST"
    protocol = str(body.get("protocol") or "openai_compat").lower()
    is_passive_probe = method == "GET" and bool(body.get("probe"))

    configured_origin = _configured_ai_origin()
    allowed_local = {configured_origin} if configured_origin else set()
    check = await validate_ai_outbound_url_async(
        target_url,
        method=method,
        server_port=config.musix_port,
        allowed_local_origins=allowed_local,
    )

    req_key = resolve_proxy_api_key(str(body.get("apiKey") or ""), check.origin)

    headers: dict[str, str] = {}
    if protocol == "anthropic":
        if req_key:
            headers["x-api-key"] = req_key
        headers["anthropic-version"] = "2023-06-01"
    else:
        headers["Authorization"] = f"Bearer {req_key or 'local-bridge'}"
    if method == "POST":
        headers["Content-Type"] = "application/json"

    try:
        async with httpx.AsyncClient(timeout=90.0, follow_redirects=False) as client:
            if method == "GET":
                resp = await client.get(check.url, headers=headers)
            else:
                resp = await client.post(check.url, headers=headers, json=body.get("payload") or {})
    except httpx.TimeoutException as exc:
        if is_passive_probe:
            return 200, {"data": [], "reachable": False, "error": "Upstream request timed out"}
        raise HTTPException(status_code=504, detail="Upstream AI provider timed out") from exc
    except httpx.HTTPError as exc:
        if is_passive_probe:
            return 200, {"data": [], "reachable": False, "error": str(exc)}
        raise HTTPException(status_code=502, detail=f"Upstream AI provider error: {exc}") from exc

    if is_passive_probe and not resp.is_success:
        return 200, {"data": [], "reachable": False, "upstreamStatus": resp.status_code}

    try:
        return resp.status_code, resp.json()
    except Exception:
        return resp.status_code, {"raw": resp.text[:4096]}
