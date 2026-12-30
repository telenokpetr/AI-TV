from __future__ import annotations

from collections import defaultdict
from pathlib import Path

from ai_tv_agent.config import RuntimeConfig, Settings, load_agent_config
from ai_tv_agent.feed import refresh_new_candidates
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


class FakeSeerr:
    """Returns a fresh id per channel/kind on every refresh call."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, object]]] = []
        self.sequence: dict[tuple[str, str], int] = defaultdict(int)

    @staticmethod
    def _channel(params: dict[str, object]) -> str:
        if params.get("genre") == "16":
            return "kids"
        if params.get("genre") in {"10749", "18|10766"}:
            return "relax"
        return "my"

    def discover(self, kind: str, params: dict[str, object]) -> dict[str, object]:
        self.calls.append((kind, dict(params)))
        channel = self._channel(params)
        self.sequence[(channel, kind)] += 1
        base = {"my": 1000, "kids": 2000, "relax": 3000}[channel]
        ident = base + (0 if kind == "movie" else 100) + self.sequence[(channel, kind)]
        title = f"{channel}-{kind}-{self.sequence[(channel, kind)]}"
        return {
            "results": [
                {
                    "id": ident,
                    "title": title,
                    "name": title,
                    "originalTitle": title,
                    "originalName": title,
                    "releaseDate": "2024-01-01",
                    "firstAirDate": "2024-01-01",
                    "genreIds": [18],
                    "voteAverage": 8.2,
                    "voteCount": 500,
                    "originalLanguage": "ru",
                    "adult": False,
                    "popularity": 10,
                }
            ],
            "totalPages": 1,
        }

    def details(
        self, kind: str, item_id: int, *, language: str | None = None
    ) -> dict[str, object]:
        return {
            "releases": {
                "results": [
                    {"iso_3166_1": "RU", "release_dates": [{"certification": "6+"}]}
                ]
            },
            "contentRatings": {
                "results": [{"iso_3166_1": "RU", "rating": "6+"}]
            },
        }


def test_refresh_pulls_fresh_batches_for_every_channel_and_repeats() -> None:
    settings = make_settings()
    fake = FakeSeerr()
    with Store(":memory:") as store:
        first = refresh_new_candidates(
            settings, store, fake, channels=["my", "kids", "relax"], pages=1, limit=None, enrich=False
        )
        assert first["total_added"] == 6
        assert first["ai_evaluation_performed"] is False
        assert {channel: item["added"] for channel, item in first["channels"].items()} == {
            "my": 2,
            "kids": 2,
            "relax": 2,
        }
        assert first["channels"]["my"]["qualified_added"] == 2
        assert first["channels"]["kids"]["qualified_added"] == 2
        assert first["channels"]["my"]["localization"]["updated"] == 2
        assert first["channels"]["kids"]["localization"]["updated"] == 2
        # Without enrichment Relax cannot confirm Russian origin and stays hidden.
        assert first["channels"]["relax"]["qualified_added"] == 0
        for channel in ("my", "kids", "relax"):
            assert len(store.list_candidates(channel)) == 2
        kids_calls = [params for _kind, params in fake.calls if params.get("genre") == "16"]
        assert kids_calls and all(params["language"] == "ru" for params in kids_calls)
        assert {"movie", "series"} <= {kind for kind, _params in fake.calls}

        second = refresh_new_candidates(
            settings, store, fake, channels=["my", "kids", "relax"], pages=1, limit=None, enrich=False
        )
        assert second["total_added"] == 6, "already stored cards must be skipped and fresh pages consumed"
        for channel in ("my", "kids", "relax"):
            assert len(store.list_candidates(channel)) == 4
        assert second["ai_evaluation_performed"] is False, "Ollama is not called by the feed refresh"


def test_refresh_channel_subset_and_unknown_channel() -> None:
    settings = make_settings()
    fake = FakeSeerr()
    with Store(":memory:") as store:
        result = refresh_new_candidates(
            settings, store, fake, channels=["kids"], pages=1, limit=1, enrich=False
        )
        assert list(result["channels"]) == ["kids"]
        assert result["total_added"] == 1
        assert len(store.list_candidates("my")) == 0
        assert len(store.list_candidates("kids")) == 1

        try:
            refresh_new_candidates(settings, store, fake, channels=["unknown"])
        except ValueError as error:
            assert "unknown" in str(error)
        else:  # pragma: no cover
            raise AssertionError("unknown channel should be rejected")
