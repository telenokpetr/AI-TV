from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

import yaml
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    field_validator,
    model_validator,
)

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_CONFIG_PATH = PROJECT_ROOT / "config" / "agent.yaml"
DEFAULT_ENV_PATH = PROJECT_ROOT / ".env"
DEFAULT_DB_PATH = PROJECT_ROOT / "data" / "agent.db"
VALID_CHANNELS = ("my", "kids", "relax")


class ConfigError(RuntimeError):
    """A configuration problem that should be shown without secret values."""


class SourceMix(BaseModel):
    """Target share of series, movies and YouTube videos in the broadcast."""

    model_config = ConfigDict(extra="forbid")

    series: int = Field(default=30, ge=0, le=100)
    movies: int = Field(default=30, ge=0, le=100)
    youtube: int = Field(default=40, ge=0, le=100)

    @model_validator(mode="after")
    def total_is_one_hundred(self) -> "SourceMix":
        total = self.series + self.movies + self.youtube
        if total != 100:
            raise ValueError(
                "сумма долей сериалов, фильмов и YouTube должна быть 100% "
                f"(сейчас {total}%)"
            )
        return self


class ChannelProfile(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    title: str = Field(min_length=1, max_length=80)
    subtitle: str = Field(default="", max_length=300)
    description: str = Field(min_length=1, max_length=3000)
    interests: list[str] = Field(default_factory=list, max_length=30)
    avoid: list[str] = Field(default_factory=list, max_length=30)
    age_max: int | None = Field(default=None, ge=0, le=18)
    recommend_threshold: int = Field(default=70, ge=0, le=100)
    auto_download: bool = False
    # Hard filters applied before a candidate is sent to the LLM.
    min_year: int | None = Field(default=None, ge=1900, le=2100)
    min_tmdb_rating: float | None = Field(default=None, ge=0, le=10)
    min_tmdb_votes: int | None = Field(default=None, ge=0)
    allowed_kinds: list[str] | None = None
    required_genres_any: list[int] = Field(default_factory=list)
    require_russian: bool = False
    blocked_candidate_ids: list[str] = Field(default_factory=list)
    # Channels created from the dashboard live only in the agent and must not
    # be requested from the NAS.  Built-in channels keep nas_sync=True.
    nas_sync: bool = True
    # Extra owner instructions are appended to the fixed scoring prompt.  They
    # are part of prompt_hash, so changing the text invalidates old scores.
    custom_prompt: str = Field(default="", max_length=6000)
    source_mix: SourceMix = Field(default_factory=SourceMix)
    # A public YouTube channel connected from the client dashboard.  Only the
    # public RSS feed is used; no OAuth token or password is stored.
    youtube_url: str = Field(default="", max_length=500)
    youtube_channel_id: str = Field(default="", max_length=64)
    youtube_title: str = Field(default="", max_length=200)

class EvaluationConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    batch_size: int = Field(default=8, ge=1, le=20)
    num_ctx: int = Field(default=4096, ge=1024, le=32768)
    num_predict: int = Field(default=1600, ge=128, le=8192)
    temperature: float = Field(default=0.0, ge=0, le=2)
    seed: int = 42
    timeout_s: int = Field(default=300, ge=10, le=1800)
    connect_timeout_s: int = Field(default=5, ge=1, le=60)
    keep_alive: str = "5m"
    max_retries: int = Field(default=1, ge=0, le=3)


class NasConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    timeout_s: int = Field(default=30, ge=1, le=300)
    connect_timeout_s: int = Field(default=5, ge=1, le=60)
    max_retries: int = Field(default=2, ge=0, le=5)


class SourceConfig(BaseModel):
    """Placeholder for sources that will be added in a later stage."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    id: str = Field(min_length=1, max_length=80)
    channel: str = Field(min_length=1, max_length=40)
    kind: str = Field(min_length=1, max_length=80)
    url: str = Field(min_length=1, max_length=2000)
    license: str = Field(default="", max_length=200)
    enabled: bool = True


class AgentConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    evaluation: EvaluationConfig = Field(default_factory=EvaluationConfig)
    nas: NasConfig = Field(default_factory=NasConfig)
    channels: dict[str, ChannelProfile]
    sources: list[SourceConfig] = Field(default_factory=list)

    @field_validator("channels")
    @classmethod
    def required_channels(cls, value: dict[str, ChannelProfile]) -> dict[str, ChannelProfile]:
        missing = [name for name in VALID_CHANNELS if name not in value]
        if missing:
            raise ValueError(
                "channels должны содержать my, kids и relax"
                + (f"; отсутствуют: {', '.join(missing)}" if missing else "")
            )
        return value


@dataclass(frozen=True)
class RuntimeConfig:
    nas_base_url: str
    nas_admin_user: str
    nas_admin_password: str = field(repr=False)
    ollama_url: str = "http://127.0.0.1:11434"
    ollama_model: str = "qwen3:8b"
    kinopoisk_token: str = field(default="", repr=False)
    seerr_url: str = ""
    seerr_api_key: str = field(default="", repr=False)

    def redacted(self) -> dict[str, str]:
        return {
            "nas_base_url": self.nas_base_url,
            "nas_admin_user": self.nas_admin_user,
            "nas_admin_password": "***",
            "ollama_url": self.ollama_url,
            "ollama_model": self.ollama_model,
            "kinopoisk_token": "***" if self.kinopoisk_token else "не задан",
            "seerr_url": self.seerr_url,
            "seerr_api_key": "***" if self.seerr_api_key else "не задан",
        }


@dataclass(frozen=True)
class Settings:
    runtime: RuntimeConfig
    agent: AgentConfig
    config_path: Path
    env_path: Path


def _read_dotenv(path: Path) -> dict[str, str]:
    if not path.is_file():
        raise ConfigError(f"Файл окружения не найден: {path}")
    values: dict[str, str] = {}
    try:
        lines = path.read_text(encoding="utf-8-sig").splitlines()
    except OSError as error:
        raise ConfigError(f"Не удалось прочитать {path}: {type(error).__name__}") from error
    for number, raw in enumerate(lines, 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:].lstrip()
        if "=" not in line:
            raise ConfigError(f"{path.name}:{number}: ожидается KEY=VALUE")
        key, value = line.split("=", 1)
        key = key.strip()
        if key not in {
            "NAS_BASE_URL",
            "NAS_ADMIN_USER",
            "NAS_ADMIN_PASSWORD",
            "OLLAMA_URL",
            "OLLAMA_MODEL",
            "KINOPOISK_TOKEN",
            "SEERR_URL",
            "SEERR_API_KEY",
        }:
            continue
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
            value = value[1:-1]
        values[key] = value
    return values


def _url(key: str, value: str) -> str:
    value = value.strip().rstrip("/")
    parsed = urlsplit(value)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise ConfigError(f"{key}: нужен http(s) URL")
    if parsed.username or parsed.password:
        raise ConfigError(f"{key}: не храните логин/пароль внутри URL")
    return value


def load_runtime(env_path: Path | str = DEFAULT_ENV_PATH) -> RuntimeConfig:
    path = Path(env_path)
    values = _read_dotenv(path)
    missing = [
        key
        for key in ("NAS_BASE_URL", "NAS_ADMIN_USER", "NAS_ADMIN_PASSWORD")
        if not values.get(key, "").strip()
    ]
    if missing:
        raise ConfigError("В .env не хватает обязательных ключей: " + ", ".join(missing))
    password = values["NAS_ADMIN_PASSWORD"]
    return RuntimeConfig(
        nas_base_url=_url("NAS_BASE_URL", values["NAS_BASE_URL"]),
        nas_admin_user=values["NAS_ADMIN_USER"].strip(),
        nas_admin_password=password,
        ollama_url=_url("OLLAMA_URL", values.get("OLLAMA_URL") or "http://127.0.0.1:11434"),
        ollama_model=(values.get("OLLAMA_MODEL") or "qwen3:8b").strip(),
        kinopoisk_token=values.get("KINOPOISK_TOKEN", "").strip(),
        seerr_url=(
            _url("SEERR_URL", values["SEERR_URL"])
            if values.get("SEERR_URL", "").strip()
            else ""
        ),
        seerr_api_key=values.get("SEERR_API_KEY", "").strip(),
    )


def load_agent_config(config_path: Path | str = DEFAULT_CONFIG_PATH) -> AgentConfig:
    path = Path(config_path)
    if not path.is_file():
        raise ConfigError(f"Конфигурация не найдена: {path}")
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as error:
        raise ConfigError(f"Не удалось прочитать {path.name}: {error}") from error
    if not isinstance(raw, dict):
        raise ConfigError(f"{path.name}: ожидается YAML-словарь")
    try:
        return AgentConfig.model_validate(raw)
    except ValidationError as error:
        details = "; ".join(
            f"{'.'.join(str(part) for part in item['loc'])}: {item['msg']}"
            for item in error.errors(include_url=False, include_input=False)
        )
        raise ConfigError(f"{path.name}: {details}") from error


def load_settings(
    config_path: Path | str | None = None, env_path: Path | str | None = None
) -> Settings:
    cfg = Path(config_path) if config_path is not None else DEFAULT_CONFIG_PATH
    env = Path(env_path) if env_path is not None else DEFAULT_ENV_PATH
    return Settings(
        runtime=load_runtime(env),
        agent=load_agent_config(cfg),
        config_path=cfg.resolve(),
        env_path=env.resolve(),
    )
