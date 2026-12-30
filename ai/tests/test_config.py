from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from ai_tv_agent.config import (
    DEFAULT_CONFIG_PATH,
    ConfigError,
    load_agent_config,
    load_runtime,
    load_settings,
)


def write_env(path: Path, **overrides: str) -> Path:
    values = {
        "NAS_BASE_URL": "http://192.0.2.10:8080/",
        "NAS_ADMIN_USER": "owner",
        "NAS_ADMIN_PASSWORD": "super-secret-value",
        "OLLAMA_URL": "http://127.0.0.1:11434/",
        "OLLAMA_MODEL": "qwen3:8b",
    }
    values.update(overrides)
    path.write_text(
        "\n".join(f"{key}={value}" for key, value in values.items()) + "\n",
        encoding="utf-8",
    )
    return path


def test_runtime_hides_password_in_repr_and_redacted(tmp_path: Path) -> None:
    runtime = load_runtime(write_env(tmp_path / ".env"))
    assert runtime.nas_base_url == "http://192.0.2.10:8080"
    assert runtime.ollama_url == "http://127.0.0.1:11434"
    assert "super-secret-value" not in repr(runtime)
    assert "super-secret-value" not in str(runtime.redacted())
    assert runtime.redacted()["nas_admin_password"] == "***"


def test_missing_required_key_is_a_config_error(tmp_path: Path) -> None:
    env = write_env(tmp_path / ".env", NAS_ADMIN_PASSWORD="")
    with pytest.raises(ConfigError) as error:
        load_runtime(env)
    text = str(error.value)
    assert "NAS_ADMIN_PASSWORD" in text
    assert "super-secret-value" not in text


def test_invalid_url_is_rejected(tmp_path: Path) -> None:
    env = write_env(tmp_path / ".env", NAS_BASE_URL="ftp://example.test")
    with pytest.raises(ConfigError, match="http"):
        load_runtime(env)


def test_default_agent_config_has_required_and_starter_profiles() -> None:
    config = load_agent_config(DEFAULT_CONFIG_PATH)
    assert set(config.channels) == {"my", "kids", "relax", "vitya"}
    assert config.channels["my"].age_max is None
    assert config.channels["kids"].age_max == 14
    assert config.channels["my"].auto_download is False
    assert "политика" in config.channels["my"].interests
    assert "русские мелодрамы" in config.channels["relax"].interests
    assert config.channels["kids"].min_tmdb_rating is None
    assert config.channels["kids"].min_year is None
    assert "tmdb:movie:508965" in config.channels["kids"].blocked_candidate_ids
    vitya = config.channels["vitya"]
    assert vitya.title == "витялохматаяжопа"
    assert vitya.nas_sync is False
    assert vitya.source_mix.series == 30
    assert vitya.source_mix.movies == 30
    assert vitya.source_mix.youtube == 40


def test_profile_missing_kids_is_rejected(tmp_path: Path) -> None:
    raw = yaml.safe_load(DEFAULT_CONFIG_PATH.read_text(encoding="utf-8"))
    raw["channels"].pop("kids")
    bad = tmp_path / "bad.yaml"
    bad.write_text(yaml.safe_dump(raw, allow_unicode=True), encoding="utf-8")
    with pytest.raises(ConfigError, match="kids"):
        load_agent_config(bad)


def test_load_settings_combines_env_and_yaml(tmp_path: Path) -> None:
    env = write_env(tmp_path / ".env")
    settings = load_settings(DEFAULT_CONFIG_PATH, env)
    assert settings.runtime.ollama_model == "qwen3:8b"
    assert settings.config_path.name == "agent.yaml"
    assert settings.agent.evaluation.batch_size == 8
