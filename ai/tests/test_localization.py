from __future__ import annotations

from pathlib import Path

from ai_tv_agent.config import RuntimeConfig, Settings, load_agent_config
from ai_tv_agent.localization import (
    build_tmdb_localization,
    country_name_ru,
    localize_tmdb_candidates,
)
from ai_tv_agent.models import EvaluationItem
from ai_tv_agent.pipeline import report_rows
from ai_tv_agent.prompts import prompt_hash
from ai_tv_agent.store import Store


def test_build_tmdb_localization_ru_title_countries_genres_year() -> None:
    payload = {"title": "Parasite", "kind": "movie", "source": "TMDB / Seerr"}
    details = {
        "title": "Паразиты",
        "originalTitle": "기생충",
        "overview": "Обычное корейское семейство Кимов жизнь не балует.",
        "productionCountries": [
            {"iso_3166_1": "KR", "name": "South Korea"},
            {"iso_3166_1": "US", "name": "United States of America"},
        ],
        "genres": [{"id": 18, "name": "Drama"}, {"id": 53, "name": "Thriller"}],
        "releaseDate": "2019-05-30",
        "voteAverage": 8.5,
        "voteCount": 19000,
    }
    updated = build_tmdb_localization(payload, details, "movie")
    assert updated["localized_title"] == "Паразиты"
    assert updated["localized_original_title"] == "기생충"
    assert updated["localized_overview"].startswith("Обычное корейское")
    assert updated["localized_countries"] == ["Южная Корея", "США"]
    assert updated["localized_country_codes"] == ["KR", "US"]
    assert updated["localized_genres"] == ["драма", "триллер"]
    assert updated["localized_year"] == 2019
    assert updated["localization_source"] == "tmdb_ru-RU"
    assert updated["rating"] == 8.5 and updated["votes"] == 19000
    # Original card identity and source fields are preserved.
    assert updated["title"] == "Parasite" and updated["source"] == "TMDB / Seerr"


def test_build_tmdb_localization_series_uses_name_and_origin_country() -> None:
    details = {
        "name": "Во все тяжкие",
        "originalName": "Breaking Bad",
        "overview": "Школьный учитель химии узнаёт о болезни.",
        "productionCountries": [],
        "originCountry": ["US"],
        "genres": [{"id": 18}],
        "firstAirDate": "2008-01-20",
    }
    updated = build_tmdb_localization({"title": "Breaking Bad"}, details, "series")
    assert updated["localized_title"] == "Во все тяжкие"
    assert updated["localized_original_title"] == "Breaking Bad"
    assert updated["localized_countries"] == ["США"]
    assert updated["localized_year"] == 2008
    assert country_name_ru("GB") == "Великобритания"
    assert country_name_ru("ZZ", "Неизвестная страна") == "Неизвестная страна"


def test_build_tmdb_localization_country_fallback_for_russian_cartoons() -> None:
    modern = build_tmdb_localization(
        {"original_language": "ru"},
        {"title": "Колобок", "originalLanguage": "ru", "productionCountries": [], "releaseDate": "2005-01-01"},
        "movie",
    )
    assert modern["localized_countries"] == ["Россия"]
    assert modern["localized_country_codes"] == ["RU"]
    soviet = build_tmdb_localization(
        {}, {"title": "Старый мультфильм", "originalLanguage": "ru", "releaseDate": "1970-01-01"}, "movie"
    )
    assert soviet["localized_countries"] == ["СССР"]
    assert country_name_ru("SU") == "СССР"
    formula = build_tmdb_localization(
        {}, {"title": "F1", "originalTitle": "F1"}, "movie", candidate_id="tmdb:movie:911430"
    )
    assert formula["localized_title"] == "Формула-1"


class FakeDetailsSeerr:
    def __init__(self) -> None:
        self.calls: list[tuple[str, int, str | None]] = []

    def details(self, kind: str, item_id: int, *, language: str | None = None):
        self.calls.append((kind, item_id, language))
        return {
            "title": "Паразиты",
            "originalTitle": "기생충",
            "overview": "Русское описание фильма.",
            "productionCountries": [{"iso_3166_1": "KR", "name": "South Korea"}],
            "genres": [{"id": 18, "name": "Drama"}],
            "releaseDate": "2019-05-30",
            "voteAverage": 8.5,
            "voteCount": 1000,
        }


def test_localize_tmdb_candidates_updates_once_and_prefers_localized_metadata() -> None:
    settings = Settings(
        runtime=RuntimeConfig(
            nas_base_url="http://nas.test",
            nas_admin_user="owner",
            nas_admin_password="dummy",
        ),
        agent=load_agent_config(),
        config_path=Path("config/agent.yaml"),
        env_path=Path(".env"),
    )
    with Store(":memory:") as store:
        store.upsert_candidates(
            "my",
            [
                {
                    "id": "tmdb:movie:496243",
                    "title": "Parasite",
                    "kind": "movie",
                    "date": "2019-05-30",
                    "rating": 8.5,
                    "votes": 1000,
                }
            ],
        )
        fake = FakeDetailsSeerr()
        result = localize_tmdb_candidates(store, fake, channels=["my"])
        assert result == {"candidates": 1, "updated": 1, "skipped": 0, "errors": 0}
        assert fake.calls == [("movie", 496243, "ru-RU")]
        candidate = store.get_candidate("my", "tmdb:movie:496243")
        assert candidate["title"] == "Parasite"  # stable candidate identity/title column
        assert candidate["payload"]["localized_title"] == "Паразиты"
        assert candidate["payload"]["localized_countries"] == ["Южная Корея"]
        assert candidate["payload"]["localized_genres"] == ["драма"]

        # Even if KinoPoisk matched the wrong same-titled short, localized TMDB data wins.
        store.save_enrichment(
            "my",
            "tmdb:movie:496243",
            "kinopoisk",
            "ok",
            {
                "matched": True,
                "name": "Parasite",
                "short_description": "",
                "countries": ["США"],
                "genres": ["короткометражка", "ужасы"],
                "year": 2019,
            },
        )
        rows = report_rows(settings, store, "my", include_unrated=True)
        row = next(row for row in rows if row["candidate_id"] == "tmdb:movie:496243")
        assert row["title_ru"] == "Паразиты"
        assert row["description_ru"] == "Русское описание фильма."

        second = localize_tmdb_candidates(store, fake, channels=["my"])
        assert second["updated"] == 0 and second["skipped"] == 1
        assert len(fake.calls) == 1
        forced = localize_tmdb_candidates(store, fake, channels=["my"], force=True)
        assert forced["updated"] == 1 and len(fake.calls) == 2


def test_localize_skips_non_tmdb_youtube_cards() -> None:
    with Store(":memory:") as store:
        store.upsert_candidates(
            "kids",
            [{"id": "youtube:abcDEF12345", "title": "Барбоскины", "kind": "youtube"}],
        )
        fake = FakeDetailsSeerr()
        result = localize_tmdb_candidates(store, fake, channels=["kids"])
        assert result == {"candidates": 0, "updated": 0, "skipped": 0, "errors": 0}
        assert fake.calls == []
