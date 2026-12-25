from pathlib import Path
from typing import Literal

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="IPTV_", env_file=".env", extra="ignore"
    )

    admin_user: str = "admin"
    admin_password: str = "change-me"
    data_dir: Path = Path("/data")
    media_dir: Path = Path("/media")
    timezone: str = "Europe/Saratov"
    encoder: Literal["qsv", "software"] = "qsv"
    tvh_admin_url: str = "http://tvheadend:9981"
    tvh_stream_url: str = "http://localhost:9981"
    tvh_xmltv_socket: str = "/tvh/epggrab/xmltv.sock"
    cookie_file: Path | None = None
    qbittorrent_url: str | None = None
    qbittorrent_credentials: Path = Path("/data/qbittorrent.json")
    curation_integrations: Path = Path("/data/curation-integrations.json")
    min_free_bytes: int = Field(default=5 * 1024**3, ge=0)
    normalization_timeout_seconds: int = Field(default=14400, gt=0)
    stall_timeout: float = Field(default=15, gt=0)
    internal_stream_networks: list[str] = ["127.0.0.0/8", "::1/128", "172.16.0.0/12"]

    @field_validator("cookie_file", mode="before")
    @classmethod
    def empty_cookie_file_is_disabled(cls, value):
        return None if value == "" else value
