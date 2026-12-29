from __future__ import annotations

from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict


class BackendConfig(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    musix_host: str = "127.0.0.1"
    musix_port: int = 8000
    musix_data_dir: str = ".musix-data"
    musix_database_url: str = ""
    musix_settings_file: str = ""

    # Optional Backblaze B2 S3-Compatible defaults
    b2_endpoint_url: str = ""
    b2_region: str = "us-west-004"
    b2_bucket_name: str = ""
    b2_key_id: str = ""
    b2_application_key: str = ""
    b2_public_cdn_url: str = ""

    @property
    def data_path(self) -> Path:
        p = Path(self.musix_data_dir).resolve()
        p.mkdir(parents=True, exist_ok=True)
        return p

    @property
    def resolved_database_url(self) -> str:
        if self.musix_database_url:
            return self.musix_database_url
        db_file = self.data_path / "musix.db"
        return f"sqlite+aiosqlite:///{db_file}"

    @property
    def resolved_settings_file(self) -> Path:
        if self.musix_settings_file:
            p = Path(self.musix_settings_file).expanduser().resolve()
            p.parent.mkdir(parents=True, exist_ok=True)
            return p
        p = self.data_path / "settings.json"
        p.parent.mkdir(parents=True, exist_ok=True)
        return p


config = BackendConfig()
