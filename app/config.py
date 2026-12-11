from functools import lru_cache
import json
import os
from pathlib import Path
from typing import Annotated
from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict


class Settings(BaseSettings):
    """Application configuration loaded from environment variables."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    bot_token: str = Field(..., min_length=10)
    owner_id: int = Field(...)
    admin_user_ids: Annotated[list[int], NoDecode] = Field(default_factory=list)
    target_channel_id: int | None = Field(default=None)

    api_id: int = Field(default=0)
    api_hash: str = Field(default="")
    pyrogram_session_string: str = Field(default="")

    default_footer: str = Field(default="Extracted By: Mr.Sanskari")
    db_path: Path = Field(default=Path("/tmp/ss_uploader/ss_uploader.db"))
    download_dir: Path = Field(default=Path("/tmp/ss_uploader/downloads"))
    wvd_path: Path = Field(default=Path("/tmp/ss_uploader/cdm/device.wvd"))
    min_free_disk_mb: int = Field(default=256, ge=50)

    download_workers: int = Field(default=2, ge=1, le=8)
    http_timeout_seconds: float = Field(default=30.0, ge=5.0, le=300.0)
    http_max_retries: int = Field(default=3, ge=1, le=10)
    port: int = Field(default=10000, ge=1, le=65535)
    log_level: str = Field(default="INFO")

    @field_validator("target_channel_id", mode="before")
    @classmethod
    def parse_optional_channel(cls, value: object) -> int | None:
        if value is None:
            return None
        if isinstance(value, int):
            return value if value != 0 else None
        if isinstance(value, str):
            v = value.strip()
            if not v or v == "0":
                return None
            return int(v)
        return None

    @field_validator("admin_user_ids", mode="before")
    @classmethod
    def parse_admin_ids(cls, value: object) -> list[int]:
        if value is None:
            return []
        if isinstance(value, list):
            result: list[int] = []
            for item in value:
                result.extend(cls.parse_admin_ids(item))
            return result
        if isinstance(value, int):
            return [value]
        if isinstance(valueition := value, str):
            raw = value.strip()
            if not raw:
                return []
            if raw.startswith("["):
                try:
                    parsed = json.loads(raw)
                    if isinstance(parsed, list):
                        return cls.parse_admin_ids(parsed)
                except Exception:
                    pass
            cleaned = raw.strip("[]\"'")
            ids: list[int] = []
            for part in cleaned.split(","):
                token = part.strip().strip("\"'")
                if token.lstrip("-").isdigit():
                    ids.append(int(token))
            return ids
        return []

    @field_validator("port", mode="before")
    @classmethod
    def parse_port(cls, value: object) -> int:
        env_port = os.getenv("PORT")
        if env_port and env_port.strip().isdigit():
            return int(env_port.strip())
        if isinstance(value, int):
            return value
        if isinstance(value, str) and value.strip().isdigit():
            return int(value.strip())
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
