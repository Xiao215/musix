from __future__ import annotations

import ipaddress
import socket
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import boto3
from botocore.config import Config as BotoConfig

from .config import config
from .settings_store import load_settings_raw


def validate_b2_endpoint_url(endpoint_url: str) -> str:
    """Validate that a configured Backblaze B2 S3 endpoint is HTTPS and non-private."""
    raw = str(endpoint_url or "").strip().rstrip("/")
    parsed = urlparse(raw)
    if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
        raise ValueError("Backblaze B2 endpoint URL must be a valid https:// URL without credentials.")
    host = parsed.hostname.lower()
    try:
        ip = ipaddress.ip_address(host)
        if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
            ip = ip.ipv4_mapped
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved:
            raise ValueError("Backblaze B2 endpoint cannot point to a private or loopback IP.")
    except ValueError as exc:
        if "cannot point" in str(exc):
            raise
        # Hostname — verify DNS does not resolve to private/loopback when resolvable
        try:
            infos = socket.getaddrinfo(host, parsed.port or 443, type=socket.SOCK_STREAM)
            for info in infos:
                ip = ipaddress.ip_address(info[4][0])
                if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
                    ip = ip.ipv4_mapped
                if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved:
                    raise ValueError("Backblaze B2 endpoint resolves to a forbidden private IP.")
        except socket.gaierror:
            # Allow offline configuration if domain is backblazeb2.com
            if not host.endswith(".backblazeb2.com"):
                raise ValueError("Unresolvable custom S3 endpoint host.") from None
    return raw


class StorageAdapter:
    """Unified Backblaze B2 (S3-compatible) + local filesystem fallback storage adapter."""

    def _b2_params(self) -> dict[str, str] | None:
        settings_exists = config.resolved_settings_file.exists()
        settings = load_settings_raw()
        st = settings.get("storage", {})
        selected_provider = st.get("provider", "local")

        # Respect explicit user choice of "local" when settings file has been saved
        if settings_exists and selected_provider == "local":
            return None

        if (
            selected_provider == "backblaze_b2"
            and st.get("b2BucketName")
            and st.get("b2KeyId")
            and st.get("b2ApplicationKey")
        ):
            endpoint = validate_b2_endpoint_url(
                st.get("b2EndpointUrl") or "https://s3.us-west-004.backblazeb2.com"
            )
            return {
                "endpoint_url": endpoint,
                "region": st.get("b2Region") or "us-west-004",
                "bucket": st["b2BucketName"],
                "key_id": st["b2KeyId"],
                "app_key": st["b2ApplicationKey"],
                "cdn_url": st.get("b2PublicCdnUrl", "").rstrip("/"),
            }
        if config.b2_bucket_name and config.b2_key_id and config.b2_application_key:
            endpoint = validate_b2_endpoint_url(
                config.b2_endpoint_url or f"https://s3.{config.b2_region}.backblazeb2.com"
            )
            return {
                "endpoint_url": endpoint,
                "region": config.b2_region,
                "bucket": config.b2_bucket_name,
                "key_id": config.b2_key_id,
                "app_key": config.b2_application_key,
                "cdn_url": config.b2_public_cdn_url.rstrip("/"),
            }
        return None

    def _s3_client(self, params: dict[str, str]) -> Any:
        return boto3.client(
            "s3",
            endpoint_url=params["endpoint_url"],
            region_name=params["region"],
            aws_access_key_id=params["key_id"],
            aws_secret_access_key=params["app_key"],
            config=BotoConfig(signature_version="s3v4"),
        )

    @property
    def local_root(self) -> Path:
        root = config.data_path / "storage"
        root.mkdir(parents=True, exist_ok=True)
        return root

    def _safe_local_path(self, key: str) -> Path:
        root_resolved = self.local_root.resolve()
        raw_parts = [part for part in key.replace("\\", "/").split("/") if part]
        if not raw_parts or any(part in (".", "..") for part in raw_parts):
            raise ValueError("Invalid storage key")
        target = (root_resolved.joinpath(*raw_parts)).resolve()
        if not target.is_relative_to(root_resolved):
            raise ValueError("Storage key escapes root directory")
        target.parent.mkdir(parents=True, exist_ok=True)
        return target

    def active_provider_info(self) -> dict[str, str]:
        try:
            params = self._b2_params()
        except ValueError:
            params = None
        if params:
            return {
                "provider": "backblaze_b2",
                "bucket": params["bucket"],
                "region": params["region"],
                "cdnConfigured": "true" if params["cdn_url"] else "false",
            }
        return {
            "provider": "local",
            "bucket": str(self.local_root),
            "region": "local",
            "cdnConfigured": "false",
        }

    def put_bytes(self, key: str, data: bytes, content_type: str = "application/octet-stream") -> str:
        params = self._b2_params()
        if params:
            client = self._s3_client(params)
            client.put_object(
                Bucket=params["bucket"],
                Key=key,
                Body=data,
                ContentType=content_type,
            )
            return key
        target = self._safe_local_path(key)
        target.write_bytes(data)
        return key

    def get_bytes(self, key: str) -> bytes:
        params = self._b2_params()
        if params:
            client = self._s3_client(params)
            obj = client.get_object(Bucket=params["bucket"], Key=key)
            return obj["Body"].read()
        target = self._safe_local_path(key)
        if not target.exists():
            raise FileNotFoundError(f"Storage key not found: {key}")
        return target.read_bytes()

    def delete_key(self, key: str) -> None:
        params = self._b2_params()
        if params:
            try:
                client = self._s3_client(params)
                client.delete_object(Bucket=params["bucket"], Key=key)
            except Exception:
                pass
            return
        try:
            target = self._safe_local_path(key)
            if target.exists():
                target.unlink()
        except Exception:
            pass

    def create_presigned_upload(
        self,
        key: str,
        content_type: str = "application/octet-stream",
        expires_sec: int = 900,
    ) -> dict[str, Any]:
        params = self._b2_params()
        if params:
            client = self._s3_client(params)
            url = client.generate_presigned_url(
                ClientMethod="put_object",
                Params={
                    "Bucket": params["bucket"],
                    "Key": key,
                    "ContentType": content_type,
                },
                ExpiresIn=expires_sec,
            )
            public_url = f"{params['cdn_url']}/{key}" if params["cdn_url"] else None
            return {
                "provider": "backblaze_b2",
                "key": key,
                "uploadUrl": url,
                "method": "PUT",
                "publicUrl": public_url,
                "expiresInSec": expires_sec,
            }
        return {
            "provider": "local",
            "key": key,
            "uploadUrl": None,
            "method": "DIRECT_API",
            "publicUrl": None,
            "expiresInSec": expires_sec,
        }


storage = StorageAdapter()
