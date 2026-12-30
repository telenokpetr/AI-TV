from __future__ import annotations

from pathlib import Path

import pytest

from ai_tv_agent.config import RuntimeConfig, Settings, load_agent_config
from ai_tv_agent.models import EvaluationItem
from ai_tv_agent.nas import NasError
from ai_tv_agent.ollama import OllamaUnavailable
from ai_tv_agent.pipeline import evaluate, report_rows, sync_catalog
from ai_tv_agent.prompts import prompt_hash
from ai_tv_agent.store import Store

MODEL = "qwen3:8b"


def make_settings() -> Settings:
    return Settings(
        runtime=RuntimeConfig(
            nas_base_url="http://nas.test",
            nas_admin_user="owner",
            nas_admin_password="dummy",
            ollama_url="http://127.0.0.1:11434",
            ollama_model=MODEL,
        ),
        agent=load_agent_config(),
        config_path=Path("config/agent.yaml"),
        env_path=Path(".env"),
    )


class FakeNas:
    def __init__(self, items: dict[str, list[dict[str, object]]], channels: list[str] | None = None):
        self.items = items
        self.channels = channels or list(items)

    def list_channels(self) -> list[dict[str, str]]:
        return [{"key": channel} for channel in self.channels]

    def get_curation(self, channel: str) -> dict[str, object]:
        return {"items": self.items[channel]}


def test_sync_catalog_stores_all_three_channels_and_rejects_missing() -> None:
    settings = make_settings()
    items = {
        "my": [{"id": "m1", "title": "My 1", "kind": "movie"}],
        "kids": [{"id": "k1", "title": "Kids 1", "kind": "movie"}],
        "relax": [{"id": "r1", "title": "Relax 1", "kind": "show"}],
    }
    with Store(":memory:") as store:
        result = sync_catalog(settings, FakeNas(items), store, seen_at="2026-12-25T00:00:00+00:00")
        assert result["channels"]["my"]["new"] == 1
        assert len(store.list_candidates()) == 3
        second = sync_catalog(settings, FakeNas(items), store)
        assert all(
            item["unchanged"] == 1
            for channel, item in second["channels"].items()
            if channel != "vitya"
        )
        assert second["channels"]["vitya"]["local_only"] is True

    with Store(":memory:") as store:
        with pytest.raises(NasError, match="relax"):
            sync_catalog(settings, FakeNas(items, channels=["my", "kids"]), store)


def test_report_orders_by_score_and_filters_confidence(tmp_path: Path) -> None:
    settings = make_settings()
    profile = settings.agent.channels["my"]
    current_hash = prompt_hash("my", profile)
    with Store(tmp_path / "agent.db") as store:
        store.upsert_candidates(
            "my",
            [
                {"id": "c1", "title": "Первый", "kind": "movie", "date": "2026-01-01", "rating": 8.0, "votes": 500},
                {"id": "c2", "title": "Второй", "kind": "movie", "date": "2026-01-01", "rating": 8.0, "votes": 500},
                {"id": "c3", "title": "Третий", "kind": "movie", "date": "2026-01-01", "rating": 8.0, "votes": 500},
                {"id": "c4", "title": "Без оценки", "kind": "movie", "date": "2026-01-01", "rating": 8.0, "votes": 500},
            ],
        )
        run_id = store.start_run("test", model=MODEL, prompt_hash="run")
        for candidate_id, score, confidence in [
            ("c1", 80, "high"),
            ("c2", 90, "low"),
            ("c3", 70, "high"),
        ]:
            store.add_success(
                run_id=run_id,
                channel="my",
                candidate_id=candidate_id,
                model=MODEL,
                prompt_hash=current_hash,
                item=EvaluationItem(
                    candidate_id=candidate_id,
                    score=score,
                    confidence=confidence,
                    topics=[],
                    reason="Причина",
                    flags=[],
                ),
                raw_json="{}",
            )
        store.save_enrichment(
            "my",
            "c1",
            "kinopoisk",
            "ok",
            {
                "matched": True,
                "name": "Первый по-русски",
                "short_description": "Русское описание",
                "russian": True,
            },
        )
        rows = report_rows(settings, store, "my", top=10)
        assert [row["candidate_id"] for row in rows] == ["c2", "c1", "c3"]
        localized = next(row for row in rows if row["candidate_id"] == "c1")
        assert localized["title_ru"] == "Первый по-русски"
        assert localized["description_ru"] == "Русское описание"
        medium = report_rows(settings, store, "my", top=10, min_confidence="medium")
        assert [row["candidate_id"] for row in medium] == ["c1", "c3"]
        assert report_rows(settings, store, "my", top=1, min_confidence="medium")[0]["candidate_id"] == "c1"
        assert "Без оценки" not in {row["title"] for row in rows}
        with_unrated = report_rows(settings, store, "my", top=None, include_unrated=True)
        assert [row["candidate_id"] for row in with_unrated] == ["c2", "c1", "c3", "c4"]
        unrated = next(row for row in with_unrated if row["candidate_id"] == "c4")
        assert unrated["score"] is None
        assert unrated["confidence"] is None
        assert unrated["reason"] == "Оценка ИИ пока не рассчитана."
        assert with_unrated[-1]["first_seen_at"]

        store.set_feedback("my", "c2", "dislike")
        assert report_rows(settings, store, "my", top=1)[0]["candidate_id"] == "c1"
        assert report_rows(settings, store, "my", include_disliked=True) == rows
        store.set_feedback("my", "c2", "skip")
        assert report_rows(settings, store, "my") == rows


class FakeOllama:
    def __init__(self, response: str):
        self.response = response
        self.calls = 0

    def chat(self, messages, *, model, options, keep_alive="5m") -> str:
        self.calls += 1
        return self.response


def test_evaluate_pipeline_reports_ok_and_records_run(tmp_path: Path) -> None:
    settings = make_settings()
    with Store(tmp_path / "agent.db") as store:
        store.upsert_candidates(
            "my",
            [
                {"id": "m1", "title": "Фильм 1", "kind": "movie", "date": "2026-01-01", "rating": 8.0, "votes": 500},
                {"id": "m2", "title": "Фильм 2", "kind": "movie", "date": "2026-01-01", "rating": 8.0, "votes": 500},
            ],
        )
        response = (
            '{"evaluations": ['
            '{"candidate_id":"c001","score":70,"confidence":"medium","topics":[],"reason":"ok","flags":[]},'
            '{"candidate_id":"c002","score":60,"confidence":"low","topics":[],"reason":"ok","flags":[]}'
            ']}'
        )
        fake = FakeOllama(response)
        result = evaluate(settings, fake, store, channels=["my"])
        assert result["status"] == "ok"
        assert result["channels"]["my"]["evaluated"] == 2
        row = store._conn.execute("SELECT * FROM runs WHERE id=?", (result["run_id"],)).fetchone()
        assert row["finished_at"] is not None
        assert row["status"] == "ok"


def test_evaluate_pipeline_marks_run_failed_on_ollama_failure(tmp_path: Path) -> None:
    settings = make_settings()
    with Store(tmp_path / "agent.db") as store:
        store.upsert_candidates(
            "my",
            [
                {
                    "id": "m1",
                    "title": "Фильм 1",
                    "kind": "movie",
                    "date": "2026-01-01",
                    "rating": 8.0,
                    "votes": 500,
                }
            ],
        )

        class Down:
            def chat(self, *_args, **_kwargs):
                raise OllamaUnavailable("down")

        with pytest.raises(OllamaUnavailable):
            evaluate(settings, Down(), store, channels=["my"])
        row = store._conn.execute("SELECT * FROM runs ORDER BY id DESC LIMIT 1").fetchone()
        assert row["status"] == "failed"
        assert "OllamaUnavailable" in row["error"]
