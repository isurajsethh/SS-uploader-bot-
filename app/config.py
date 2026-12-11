from functools import lru_cache
import json
import os
from pathlib import Path
from typing import Any
from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Application configuration loaded safely from environment variables."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    bot_token: str = Field(default="")
    owner_id: int = Field(default=0)
    admin_user_ids: list[int] = Field(default_factory=list)
    target_channel_id: int | None = Field(default=None)

    api_id: int = Field(default=0)
    api_hash: str = Field(default="")
    pyrogram_session_string: str = Field(default="")

    default_footer: str = Field(default="Extracted By: Mr.Sanskari")
    db_path: Path = Field(default=Path("/tmp/ss_uploader/ss_uploader.db"))
    download_dir: Path = Field(default=Path("/tmp/ss_uploader/downloads"))
    wvd_path: Path = Field(default=Path("/tmp/ss_uploader/cdm/device.wvd"))
    min_free_disk_mb: int = Field(default=256)

    download_workers: int = Field(default=2)
    http_timeout_seconds: float = Field(default=30.0)
    http_max_retries: int = Field(default=3)
    port: int = Field(default=10000)
    log_level: str = Field(default="INFO")

    @field_validator("bot_token", "api_hash", "pyrogram_session_string", "default_footer", "log_level", mode="before")
    @classmethod
    def clean_str_fields(cls, value: Any) -> str:
        if value is None:
            return ""
        return str(value).strip()

    @field_validator("owner_id", "api_id", "min_free_disk_mb", "download_workers", "http_max_retries", mode="before")
    @classmethod
    def parse_safe_int(cls, value: Any) -> int:
        if isinstance(value, bool):
            return int(value)
        if isinstance(value, int):
            return value
        if isinstance(value, str):
            cleaned = "".join(ch for ch in value.strip() if ch.isdigit() or ch == "-")
            if cleaned and cleaned != "-":
                return int(cleaned)
        return 0

    @field_validator("http_timeout_seconds", mode="before")
    @classmethod
    def parse_safe_float(cls, value: Any) -> float:
        if isinstance(value, (int, float)):
            return float(value)
        if isinstance(value, str):
            try:
                return float(value.strip())
            except ValueError:
                return 30.0
        return 30.0

    @field_validator("target_channel_id", mode="before")
    @classmethod
    def parse_optional_channel(cls, value: Any) -> int | None:
        if value is None:
            return None
        if isinstance(value, int):
            return value if value != 0 else None
        if isinstance(value, str):
            cleaned = "".join(ch for ch in value.strip() if ch.isdigit() or ch == "-")
            if not cleaned or cleaned == "-":
                return None
            val = int(cleaned)
            return val if val != 0 else None
        return None

    @field_validator("admin_user_ids", mode="before")
    @classmethod
    def parse_admin_ids(cls, value: Any) -> list[int]:
        if value is None:
            return []
        if isinstance(value, list):
            out: list[int] = []
            for item in value:
                out.extend(cls.parse_admin_ids(item))
            return out
        if isinstance(value, int):
            return [value]
        if isinstance(value, str):
            raw = value.strip()
            if not raw:
                return []
            if raw.startswith("["):
                try:
                    loaded = json.loads(raw)
                    if isinstance(loaded, list):
                        return cls.parse_admin_ids(loaded)
                except Exception:
                    pass
            out_ids: list[int] = []
            for part in raw.replace("[", "").replace("]", "").split(","):
                digits = "".join(ch for ch in part.strip() if ch.isdigit() or ch == "-")
                if digits and digits != "-":
                    out_ids.append(int(digits))
            return out_ids
        return []

    @field_validator("port", mode="before")
    @classmethod
    def parse_port(cls, value: Any) -> int:
        env_port = os.getenv("PORT", "").strip()
        if env_port.isdigit():
            return int(env_port)
        if isinstance(value, int) and value > 0:
            return value
        if isinstance(value, str):
            digits = "".join(ch for ch in value.strip() if ch.isdigit())
            if digits:
                return int(digits)
        return 10000

    def ensure_dirs(self) -> None:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.download_dir.mkdir(parents=True, exist_ok=True)
        self.wvd_path.parent.mkdir(parents=True, exist_ok=True)


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    settings = Settings()
    settings.ensure_dirs()
    return settings
