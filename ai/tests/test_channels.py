from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from ai_tv_agent.channels import (
    new_channel_key,
    profile_from_survey,
    slugify_channel_title,
    with_stored_channels,
)
from ai_tv_agent.config import (
    ChannelProfile,
    SourceMix,
    load_agent_config,
    load_settings,
)
from ai_tv_agent.prompts import build_system_prompt, prompt_hash
from ai_tv_agent.store import Store


def _settings(tmp_path: Path):
    env = tmp_path / "test.env"
    env.write_text(
        "NAS_BASE_URL=http://127.0.0.1:8080\n"
        "NAS_ADMIN_USER=admin\n"
        "NAS_ADMIN_PASSWORD=test-only\n",
        encoding="utf-8",
    )
    return load_settings(env_path=env)


def test_source_mix_default_is_30_30_40_and_must_sum_to_100() -> None:
    profile = ChannelProfile(title="Тест", description="Описание")
    assert profile.source_mix.model_dump() == {
        "series": 30,
        "movies": 30,
        "youtube": 40,
    }
    with pytest.raises(ValidationError, match="100"):
        ChannelProfile(
            title="Тест",
            description="Описание",
            source_mix={"series": 30, "movies": 30, "youtube": 30},
        )


def test_custom_prompt_extends_system_prompt_and_changes_hash() -> None:
    profile = ChannelProfile(title="Тест", description="Описание")
    old_hash = prompt_hash("test", profile)
    old_prompt = build_system_prompt("test", profile)
    assert "ДОПОЛНИТЕЛЬНЫЕ УКАЗАНИЯ ВЛАДЕЛЬЦА" not in old_prompt

    updated = profile.model_copy(
        update={"custom_prompt": "Выше цени добрый юмор и короткие ролики."}
    )
    new_prompt = build_system_prompt("test", updated)
    assert "ДОПОЛНИТЕЛЬНЫЕ УКАЗАНИЯ ВЛАДЕЛЬЦА" in new_prompt
    assert "добрый юмор" in new_prompt
    assert prompt_hash("test", updated) != old_hash

    # Display/connection fields do not invalidate scores.
    reconnected = updated.model_copy(
        update={
            "youtube_url": "https://www.youtube.com/@test",
            "youtube_channel_id": "UC1234567890123456789012",
            "youtube_title": "Тест",
            "source_mix": SourceMix(series=10, movies=20, youtube=70),
        }
    )
    assert prompt_hash("test", reconnected) == prompt_hash("test", updated)


def test_survey_builds_new_channel_with_defaults_and_preserves_hard_rules() -> None:
    created = profile_from_survey(
        {
            "title": "Витрина юмора",
            "description": "Лёгкие комедии и обзоры.",
            "interests": "юмор, обзоры\nюмор",
            "avoid": ["политика", "ужасы"],
            "custom_prompt": "Не предлагай ролики длиннее часа.",
        }
    )
    assert created.title == "Витрина юмора"
    assert created.interests == ["юмор", "обзоры"]
    assert created.avoid == ["политика", "ужасы"]
    assert created.nas_sync is False
    assert created.source_mix.model_dump() == {
        "series": 30,
        "movies": 30,
        "youtube": 40,
    }
    base = ChannelProfile(
        title="Kids",
        description="Дети",
        age_max=14,
        blocked_candidate_ids=["youtube:blocked"],
        allowed_kinds=["movie"],
    )
    updated = profile_from_survey(
        {"description": "Новое описание", "min_year": "2020"}, base
    )
    assert updated.age_max == 14
    assert updated.blocked_candidate_ids == ["youtube:blocked"]
    assert updated.allowed_kinds == ["movie"]
    assert updated.min_year == 2020
    assert updated.title == "Kids"


def test_dashboard_channel_override_is_loaded_from_store(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    extra = ChannelProfile(title="Канал из анкеты", description="Своё описание")
    with Store(tmp_path / "agent.db") as store:
        store.save_channel_profile("survey-channel", extra)
        override = settings.agent.channels["kids"].model_copy(
            update={"custom_prompt": "Только спокойные мультфильмы."}
        )
        store.save_channel_profile("kids", override)
        effective = with_stored_channels(settings, store)
        assert "survey-channel" in effective.agent.channels
        assert effective.agent.channels["survey-channel"].title == "Канал из анкеты"
        assert effective.agent.channels["kids"].custom_prompt == "Только спокойные мультфильмы."
        assert effective.agent.channels["vitya"].title == "витялохматаяжопа"
    with Store(tmp_path / "agent.db") as reopened:
        assert reopened.get_channel_profile("survey-channel")["profile"]["title"] == "Канал из анкеты"
        assert len(reopened.list_channel_profiles()) == 2


def test_channel_key_generation_is_ascii_and_unique() -> None:
    assert slugify_channel_title("витялохматаяжопа") == "vityalohmatayazhopa"
    assert slugify_channel_title("Comedy Club!") == "comedy-club"
    assert slugify_channel_title("Ж") == "zh"
    assert new_channel_key("Витрина", ["vitrina"]) == "vitrina-2"
    assert len(slugify_channel_title("я" * 100)) <= 40


def test_old_profiles_keep_same_prompt_hash_after_new_fields() -> None:
    config = load_agent_config()
    # Hashes computed before source_mix/custom_prompt/youtube fields were added.
    assert prompt_hash("my", config.channels["my"]) == "e440873d3e6ba382"
    assert prompt_hash("kids", config.channels["kids"]) == "f14faf8023293c48"
    assert prompt_hash("relax", config.channels["relax"]) == "914767275e3bdeb2"
