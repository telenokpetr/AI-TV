from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from ai_tv_agent.config import RuntimeConfig, Settings, load_agent_config
from ai_tv_agent.seerr import (
    SeerrClient,
    SeerrError,
    certification,
    harvest_channel,
    row_to_candidate,
)
from ai_tv_agent.store import Store


def make_settings() -> Settings:
    return Settings(
        runtime=RuntimeConfig(
            nas_base_url="http://nas.test",
            nas_admin_user="owner",
            nas_admin_password="dummy",
        ),
        agent=load_agent_config(),
        config_path=Path("config/agent.yaml"),
        env_path=Path(".env"),
    )


def test_seerr_client_uses_api_key_language_and_endpoint() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"results": [{"id": 1}], "totalPages": 1})

    client = SeerrClient(
        "http://seerr.test:5055",
        "seerr-key",
        transport=httpx.MockTransport(handler),
        sleep=lambda _seconds: None,
    )
    try:
        data = client.discover(
            "movie", {"page": 1, "voteAverageGte": 7.5, "genre": "16"}
        )
        client.details("movie", 496243, language="ru-RU")
    finally:
        client.close()
    assert data["results"][0]["id"] == 1
    assert seen[0].url.path == "/api/v1/discover/movies"
    assert seen[0].headers["x-api-key"] == "seerr-key"
    assert seen[0].headers["accept-language"] == "ru"
    assert seen[0].url.params["genre"] == "16"
    assert seen[1].url.path == "/api/v1/movie/496243"
    assert seen[1].url.params["language"] == "ru-RU"


def test_seerr_auth_error_is_clear() -> None:
    client = SeerrClient(
        "http://seerr.test", "bad", transport=httpx.MockTransport(lambda _r: httpx.Response(401))
    )
    try:
        with pytest.raises(SeerrError, match="API-ключ"):
            client.discover("movie", {})
    finally:
        client.close()


def test_certification_takes_max_of_ru_values() -> None:
    details = {
        "releases": {
            "results": [
                {
                    "iso_3166_1": "RU",
                    "release_dates": [{"certification": "12+"}, {"certification": "6+"}],
                }
            ]
        }
    }
    assert certification("movie", details) == 12
    assert certification("movie", {"releases": {"results": []}}) is None


def test_row_to_candidate_matches_curation_schema() -> None:
    candidate = row_to_candidate(
        {
            "id": 42,
            "title": "Фильм",
            "originalTitle": "Film",
            "releaseDate": "2024-01-01",
            "genreIds": [16, 10751],
            "voteAverage": 8.1,
            "voteCount": 500,
            "originalLanguage": "ru",
            "adult": False,
            "popularity": 10,
        },
        "movie",
        age=6,
    )
    assert candidate["id"] == "tmdb:movie:42"
    assert candidate["kind"] == "movie"
    assert candidate["age"] == 6
    assert candidate["date"] == "2024-01-01"
    assert candidate["genres"] == [16, 10751]


class FakeSeerr:
    def __init__(self, rows: dict[str, list[dict[str, object]]]):
        self.rows = rows
        self.calls: list[tuple[str, dict[str, object]]] = []

    def discover(self, kind: str, params: dict[str, object]) -> dict[str, object]:
        self.calls.append((kind, dict(params)))
        return {"results": self.rows.get(kind, []), "totalPages": 1}

    def details(self, kind: str, item_id: int) -> dict[str, object]:
        return {}


def row(identifier: int, *, title: str = "Новый фильм", rating: float = 8.2) -> dict[str, object]:
    return {
        "id": identifier,
        "title": title,
        "name": title,
        "originalTitle": title,
        "originalName": title,
        "releaseDate": "2024-01-01",
        "firstAirDate": "2024-01-01",
        "genreIds": [18],
        "voteAverage": rating,
        "voteCount": 500,
        "originalLanguage": "ru",
        "adult": False,
        "popularity": 10,
    }


def test_harvest_adds_only_new_candidates_and_sync_does_not_deactivate_them() -> None:
    with Store(":memory:") as store:
        store.upsert_candidates(
            "my",
            [row_to_candidate(row(1, title="Старый"), "movie")],
        )
        fake = FakeSeerr(
            {
                "movie": [row(1), row(2), row(3, rating=7.0), row(4)],
                "series": [],
            }
        )
        result = harvest_channel(
            make_settings(), store, fake, "my", pages=1, max_new=2
        )
        assert result["new"] == 2
        assert result["skipped_by_filter"] == 1
        added = store.get_candidate("my", "tmdb:movie:2")
        assert added is not None
        assert added["origin"] == "harvest"
        # A later normal catalog sync must not deactivate a harvested candidate.
        store.upsert_candidates("my", [row_to_candidate(row(1, title="Старый"), "movie")])
        assert store.get_candidate("my", "tmdb:movie:2")["active"] is True


def test_harvest_relax_uses_russian_language_query() -> None:
    with Store(":memory:") as store:
        fake = FakeSeerr({"movie": [row(9)], "series": []})
        result = harvest_channel(make_settings(), store, fake, "relax", pages=1)
        assert result["new"] == 1
        _kind, params = fake.calls[0]
        assert params["language"] == "ru"
        assert params["genre"] == "10749"
        assert "voteAverageGte" not in params


def test_harvest_kids_omits_optional_none_and_requests_russian_animation() -> None:
    with Store(":memory:") as store:
        fake = FakeSeerr({"movie": [row(21)], "series": [row(22)]})
        harvest_channel(make_settings(), store, fake, "kids", pages=1)
        assert {kind for kind, _params in fake.calls} == {"movie", "series"}
        for _kind, params in fake.calls:
            assert params["language"] == "ru"
            assert params["genre"] == "16"
            assert params["page"] == 1
            for optional_name in (
                "voteAverageGte",
                "voteCountGte",
                "primaryReleaseDateGte",
                "firstAirDateGte",
            ):
                assert optional_name not in params
