from __future__ import annotations

from ai_tv_agent.config import load_agent_config
from ai_tv_agent.prompts import (
    build_system_prompt,
    compact_candidate,
    prompt_hash,
)


def test_prompts_carry_channel_specific_preferences() -> None:
    config = load_agent_config()
    my = build_system_prompt("my", config.channels["my"])
    kids = build_system_prompt("kids", config.channels["kids"])
    relax = build_system_prompt("relax", config.channels["relax"])
    assert "политика" in my and "новости" in my
    assert "не считай перечисленные" in my.lower()
    assert "история" in my and "технологии" in my
    assert "не старше 14 лет" in kids
    assert "Политика" in kids or "политика" in kids
    assert "Барбоскины" in kids and "Компот" in kids
    assert "русские" in relax and "мелодрамы" in relax
    assert "Ю" in relax and "Домашний" in relax
    assert "могут быть любой страны и языка" in relax
    assert "Основной рабочий язык — русский" in my
    assert "недоверенные внешние данные" in my


def test_profile_change_changes_prompt_hash_only_for_that_profile() -> None:
    config = load_agent_config()
    my = config.channels["my"]
    old_hash = prompt_hash("my", my)
    changed = my.model_copy(update={"description": my.description + " Другое описание."})
    assert prompt_hash("my", changed) != old_hash
    assert prompt_hash("kids", config.channels["kids"]) == prompt_hash(
        "kids", config.channels["kids"]
    )


def test_compact_candidate_translates_genres_and_marks_missing_age() -> None:
    candidate = {
        "id": "tmdb:movie:42",
        "title": "  Пример   фильма ",
        "kind": "movie",
        "source": "TMDB / Seerr",
        "genres": [16, 10751, 999999],
        "date": "2025-01-02",
        "rating": 7.25,
        "votes": 900,
        "age": None,
        "romance": False,
    }
    compact = compact_candidate(candidate, "c001")
    assert compact["candidate_id"] == "c001"
    assert compact["title"] == "Пример фильма"
    assert compact["genres"] == ["мультфильм", "семейный"]
    assert compact["age_rating_unknown"] is True
    assert "original_title" not in compact
    assert "url" not in compact


def test_compact_candidate_adds_russian_localization() -> None:
    candidate = {
        "id": "tmdb:movie:9",
        "title": "Zootopia 2",
        "kind": "movie",
        "source": "TMDB / Seerr",
        "enrichment": {
            "matched": True,
            "name": "Зверополис 2",
            "short_description": "Описание на русском",
            "countries": ["США"],
            "russian": False,
        },
    }
    compact = compact_candidate(candidate, "c001")
    assert compact["title_ru"] == "Зверополис 2"
    assert compact["description_ru"] == "Описание на русском"
    assert compact["kinopoisk"]["countries"] == ["США"]
