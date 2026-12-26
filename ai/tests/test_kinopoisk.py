from __future__ import annotations

import httpx
import pytest
from pathlib import Path

from ai_tv_agent.config import RuntimeConfig, Settings, load_agent_config
from ai_tv_agent.kinopoisk import (
    KinopoiskClient,
    KinopoiskError,
    _select_match,
    enrich_channel,
    normalize_title,
)
from ai_tv_agent.store import Store


def settings() -> Settings:
    return Settings(
        runtime=RuntimeConfig(
            nas_base_url="http://nas.test",
            nas_admin_user="owner",
            nas_admin_password="dummy",
            kinopoisk_token="kp-test",
        ),
        agent=load_agent_config(),
        config_path=Path("config/agent.yaml"),
        env_path=Path(".env"),
    )


def test_client_sends_api_key_and_parses_docs() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"docs": [{"id": 1, "name": "Тихий Дон"}]})

    client = KinopoiskClient(
        "kp-test-token", transport=httpx.MockTransport(handler)
    )
    try:
        assert client.search("Тихий Дон", limit=3)[0]["id"] == 1
    finally:
        client.close()
    assert seen[0].headers["x-api-key"] == "kp-test-token"
    assert seen[0].url.params["query"] == "Тихий Дон"
    assert seen[0].url.params["limit"] == "3"
    assert seen[0].url.path == "/v1.4/movie/search"


def test_client_auth_error_is_clear() -> None:
    client = KinopoiskClient(
        "bad", transport=httpx.MockTransport(lambda _r: httpx.Response(401))
    )
    try:
        with pytest.raises(KinopoiskError, match="токен"):
            client.search("x")
    finally:
        client.close()


def test_select_match_requires_title_and_kind_and_prefers_year() -> None:
    candidate = {
        "title": "Тихий Дон",
        "kind": "series",
        "date": "2015-01-01",
    }
    docs = [
        {"id": 1, "name": "Тихий Дон", "isSeries": True, "type": "tv-series", "year": 2015},
        {"id": 2, "name": "Тихий Дон", "isSeries": False, "type": "movie", "year": 1957},
        {"id": 3, "name": "Совсем другое", "isSeries": True, "year": 2015},
    ]
    assert _select_match(candidate, docs)["id"] == 1
    assert _select_match({"title": "Нет", "kind": "series"}, docs) is None
    assert normalize_title("Доктор-ревизор!") == "докторревизор"


def test_select_match_prefers_popular_same_year_over_obscure_namesake() -> None:
    candidate = {"title": "Dune", "original_title": "Dune", "kind": "movie", "date": "2021-09-15"}
    docs = [
        {
            "id": 5143762, "name": "Dűne", "alternativeName": "Dune",
            "year": 2020, "isSeries": False, "votes": {"kp": 22},
        },
        {
            "id": 409424, "name": "Дюна", "alternativeName": "Dune: Part One",
            "year": 2021, "isSeries": False, "votes": {"kp": 862091},
        },
    ]
    assert _select_match(candidate, docs)["id"] == 409424


class FakeKinopoisk:
    def __init__(self) -> None:
        self.queries: list[str] = []

    def search(self, query: str, *, limit: int = 5) -> list[dict[str, object]]:
        self.queries.append(query)
        if query == "Беременна в 45":
            return [
                {
                    "id": 10,
                    "name": "Беременна в 45",
                    "isSeries": True,
                    "type": "tv-series",
                    "year": 2022,
                    "countries": [{"name": "Россия"}],
                    "genres": [{"name": "реальное ТВ"}],
                }
            ]
        if query == "Tierra de amor y coraje":
            return [
                {
                    "id": 11,
                    "name": "Tierra de amor y coraje",
                    "isSeries": True,
                    "type": "tv-series",
                    "year": 2026,
                    "countries": [{"name": "Мексика"}],
                    "genres": [{"name": "драма"}],
                }
            ]
        return []


def test_enrich_channel_caches_russian_and_foreign_matches(tmp_path) -> None:
    with Store(tmp_path / "agent.db") as store:
        store.upsert_candidates(
            "relax",
            [
                {"id": "r1", "title": "Беременна в 45", "kind": "show", "date": ""},
                {"id": "r2", "title": "Tierra de amor y coraje", "kind": "series", "date": "2026-08-07"},
            ],
        )
        kinopoisk = FakeKinopoisk()
        result = enrich_channel(settings(), store, kinopoisk, "relax")
        assert result["matched"] == 2
        assert result["not_found"] == 0
        first = store.get_enrichment("relax", "r1")["payload"]
        second = store.get_enrichment("relax", "r2")["payload"]
        assert first["year"] == 2022
        assert first["russian"] is True
        assert second["year"] == 2026
        assert second["russian"] is False
        calls = len(kinopoisk.queries)
        cached = enrich_channel(settings(), store, kinopoisk, "relax")
        assert cached["skipped"] == 2
        assert cached["looked_up"] == 0
        assert len(kinopoisk.queries) == calls
        only_fresh = enrich_channel(
            settings(), store, kinopoisk, "relax", candidate_ids={"r1"}, force=True
        )
        assert only_fresh["candidates"] == 1
        assert only_fresh["looked_up"] == 1
        assert only_fresh["matched"] == 1
