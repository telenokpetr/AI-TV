from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from ai_tv_agent.models import EvaluationItem
from ai_tv_agent.store import SCHEMA_VERSION, Store


def candidate(identifier: str, title: str, **extra: object) -> dict[str, object]:
    return {"id": identifier, "title": title, "kind": "movie", **extra}


def test_upsert_tracks_new_changed_unchanged_and_inactive(tmp_path: Path) -> None:
    with Store(tmp_path / "agent.db") as store:
        first = store.upsert_candidates(
            "my", [candidate("a", "Первый"), candidate("b", "Второй")], seen_at="t1"
        )
        assert first == {"received": 2, "new": 2, "changed": 0, "unchanged": 0, "inactive": 0}
        second = store.upsert_candidates(
            "my", [candidate("a", "Первый"), candidate("b", "Второй")], seen_at="t2"
        )
        assert second["unchanged"] == 2
        third = store.upsert_candidates(
            "my", [candidate("a", "Первый (новое название)")], seen_at="t3"
        )
        assert third["changed"] == 1
        assert third["inactive"] == 1
        active = store.list_candidates("my")
        assert [item["candidate_id"] for item in active] == ["a"]
        all_items = store.list_candidates("my", active_only=False)
        assert {item["candidate_id"]: item["active"] for item in all_items} == {
            "a": True,
            "b": False,
        }
        assert active[0]["payload"]["title"] == "Первый (новое название)"


def test_excluded_candidate_is_not_offered_as_active(tmp_path: Path) -> None:
    with Store(tmp_path / "agent.db") as store:
        store.upsert_candidates(
            "kids", [candidate("k", "Нежелательное", excluded=True)]
        )
        assert store.list_candidates("kids") == []
        assert store.list_candidates("kids", active_only=False)[0]["active"] is False


def test_success_cache_history_and_errors(tmp_path: Path) -> None:
    with Store(tmp_path / "agent.db") as store:
        store.upsert_candidates(
            "my", [candidate("a", "Первый"), candidate("b", "Второй")]
        )
        run_id = store.start_run("evaluate", model="m", prompt_hash="h")
        first = EvaluationItem(
            candidate_id="a", score=70, confidence="medium",
            topics=["тема"], reason="Подходит", flags=[],
        )
        second = EvaluationItem(
            candidate_id="a", score=91, confidence="high",
            topics=["тема"], reason="Очень подходит", flags=[],
        )
        store.add_success(
            run_id=run_id, channel="my", candidate_id="a", model="m",
            prompt_hash="h", item=first, raw_json="{}",
        )
        store.add_success(
            run_id=run_id, channel="my", candidate_id="a", model="m",
            prompt_hash="h", item=second, raw_json="{}",
        )
        store.add_error(
            run_id=run_id, channel="my", candidate_id="b", model="m",
            prompt_hash="h", error="bad json",
        )
        assert store.successful_candidate_ids("my", "m", "h") == {"a"}
        latest = store.latest_successes("my", "m", "h")
        assert latest["a"]["score"] == 91
        assert latest["a"]["confidence"] == "high"
        assert latest["a"]["topics"] == ["тема"]
        history = store._conn.execute(
            "SELECT COUNT(*) FROM evaluations WHERE channel='my' AND candidate_id='a'"
        ).fetchone()[0]
        assert history == 2
        assert store.latest_successes("my", "other-model", "h") == {}
        assert store.latest_evaluation_any("my", "b")["status"] == "error"
        store.finish_run(run_id, "ok", {"evaluated": 2})
        saved = store._conn.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
        assert saved["status"] == "ok"
        assert saved["finished_at"] is not None


def test_feedback_requires_known_candidate_and_is_kept(tmp_path: Path) -> None:
    with Store(tmp_path / "agent.db") as store:
        store.upsert_candidates("my", [candidate("a", "Первый")])
        with pytest.raises(KeyError):
            store.add_feedback("my", "missing", "like")
        with pytest.raises(ValueError):
            store.add_feedback("my", "a", "unknown")
        feedback_id = store.add_feedback("my", "a", "like", note="интересно")
        assert feedback_id > 0
        rows = store.feedback_for_candidate("my", "a")
        assert rows[0]["label"] == "like"
        assert rows[0]["note"] == "интересно"
        assert store.channels_for_candidate("a") == ["my"]
        assert store.get_candidate("my", "a")["title"] == "Первый"


def test_database_persists_between_connections(tmp_path: Path) -> None:
    path = tmp_path / "agent.db"
    with Store(path) as store:
        store.upsert_candidates("my", [candidate("a", "Первый")])
    with Store(path) as reopened:
        assert reopened.get_candidate("my", "a")["title"] == "Первый"
        version = reopened._conn.execute("PRAGMA user_version").fetchone()[0]
        assert version == SCHEMA_VERSION


def test_panel_feedback_set_and_clear_keeps_latest_state(tmp_path: Path) -> None:
    with Store(tmp_path / "agent.db") as store:
        store.upsert_candidates("my", [candidate("a", "One")])
        store.add_feedback("my", "a", "like", note="old")
        store.set_feedback("my", "a", "dislike", note="panel")
        current = store.latest_feedback_map("my")["a"]
        assert current["label"] == "dislike"
        assert current["note"] == "panel"
        assert len(store.feedback_for_candidate("my", "a")) == 1
        assert store.clear_feedback("my", "a") == 1
        assert store.latest_feedback_map("my") == {}


def test_panel_feedback_rejects_unknown_candidate(tmp_path: Path) -> None:
    with Store(tmp_path / "agent.db") as store:
        with pytest.raises(KeyError):
            store.set_feedback("my", "missing", "like")
        with pytest.raises(ValueError):
            store.set_feedback("my", "missing", "neutral")
