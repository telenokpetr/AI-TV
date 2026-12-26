from __future__ import annotations

import json
from pathlib import Path

import pytest

from ai_tv_agent.config import EvaluationConfig, load_agent_config
from ai_tv_agent.evaluator import Evaluator
from ai_tv_agent.models import EvaluationItem
from ai_tv_agent.ollama import OllamaUnavailable
from ai_tv_agent.prompts import prompt_hash
from ai_tv_agent.store import Store

MODEL = "qwen3:8b"


def valid_response(messages: list[dict[str, str]], score: int = 75) -> str:
    payload = json.loads(messages[1]["content"])
    items = [
        {
            "candidate_id": item["candidate_id"],
            "score": score,
            "confidence": "medium",
            "topics": ["тема"],
            "reason": "Соответствует профилю.",
            "flags": [],
        }
        for item in payload["candidates"]
    ]
    return json.dumps({"evaluations": items}, ensure_ascii=False)


class FakeOllama:
    def __init__(self, responses: list[object]):
        self.responses = list(responses)
        self.calls: list[dict[str, object]] = []

    def chat(
        self,
        messages: list[dict[str, str]],
        *,
        model: str,
        options: dict[str, object],
        keep_alive: str = "5m",
    ) -> str:
        self.calls.append(
            {
                "messages": messages,
                "model": model,
                "options": options,
                "keep_alive": keep_alive,
            }
        )
        if not self.responses:
            raise AssertionError("Неожиданный вызов Ollama")
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        if callable(response):
            return response(messages)
        return str(response)


def make_store(tmp_path: Path, count: int = 2) -> tuple[Store, int]:
    store = Store(tmp_path / "agent.db")
    items = [
        {
            "id": f"tmdb:movie:{index}",
            "title": f"Фильм {index}",
            "kind": "movie",
            "date": "2026-01-01",
            "rating": 8.0,
            "votes": 500,
            "age": 6,
        }
        for index in range(1, count + 1)
    ]
    store.upsert_candidates("my", items)
    run_id = store.start_run("evaluate", model=MODEL, prompt_hash="run-hash")
    return store, run_id


def make_evaluator(
    store: Store, ollama: FakeOllama, *, batch_size: int = 2, max_retries: int = 1
) -> Evaluator:
    config = EvaluationConfig(
        batch_size=batch_size,
        num_ctx=1024,
        num_predict=200,
        max_retries=max_retries,
    )
    return Evaluator(store, ollama, model=MODEL, config=config)


def test_evaluates_batch_maps_local_ids_and_saves_results(tmp_path: Path) -> None:
    config = load_agent_config()
    profile = config.channels["my"]
    current_hash = prompt_hash("my", profile)
    store, run_id = make_store(tmp_path)
    fake = FakeOllama([lambda messages: valid_response(messages, 78)])
    result = make_evaluator(store, fake).evaluate_channel(
        "my", profile, run_id
    )
    assert result["evaluated"] == 2
    assert result["failed"] == 0
    assert result["already_evaluated"] == 0
    latest = store.latest_successes("my", MODEL, current_hash)
    assert set(latest) == {"tmdb:movie:1", "tmdb:movie:2"}
    assert {item["score"] for item in latest.values()} == {78}
    assert len(fake.calls) == 1
    call = fake.calls[0]
    assert call["model"] == MODEL
    assert call["options"]["temperature"] == 0.0
    assert call["options"]["seed"] == 42
    assert call["keep_alive"] == "5m"
    assert "политика" in call["messages"][0]["content"]
    store.close()


def test_successful_cache_skips_model_and_force_rechecks(tmp_path: Path) -> None:
    config = load_agent_config()
    profile = config.channels["my"]
    store, run_id = make_store(tmp_path)
    first = FakeOllama([lambda messages: valid_response(messages, 77)])
    make_evaluator(store, first).evaluate_channel("my", profile, run_id)

    empty = FakeOllama([])
    second = make_evaluator(store, empty).evaluate_channel("my", profile, run_id)
    assert second["evaluated"] == 0
    assert second["already_evaluated"] == 2
    assert empty.calls == []

    forced_fake = FakeOllama([lambda messages: valid_response(messages, 55)])
    forced = make_evaluator(store, forced_fake).evaluate_channel(
        "my", profile, run_id, force=True
    )
    assert forced["evaluated"] == 2
    assert len(forced_fake.calls) == 1
    latest = store.latest_successes("my", MODEL, prompt_hash("my", profile))
    assert {item["score"] for item in latest.values()} == {55}
    store.close()


def test_invalid_json_is_retried_then_accepted(tmp_path: Path) -> None:
    config = load_agent_config()
    profile = config.channels["my"]
    store, run_id = make_store(tmp_path)
    fake = FakeOllama(["это не JSON", lambda messages: valid_response(messages, 81)])
    result = make_evaluator(store, fake).evaluate_channel("my", profile, run_id)
    assert result["evaluated"] == 2
    assert result["failed"] == 0
    assert len(fake.calls) == 2
    store.close()


def test_missing_id_splits_batch_after_retry(tmp_path: Path) -> None:
    config = load_agent_config()
    profile = config.channels["my"]
    store, run_id = make_store(tmp_path)

    def responder(messages: list[dict[str, str]]) -> str:
        payload = json.loads(messages[1]["content"])
        items = payload["candidates"]
        if len(items) > 1:
            items = items[:1]
        return json.dumps(
            {
                "evaluations": [
                    {
                        "candidate_id": item["candidate_id"],
                        "score": 66,
                        "confidence": "low",
                        "topics": [],
                        "reason": "Мало данных.",
                        "flags": ["low_information"],
                    }
                    for item in items
                ]
            },
            ensure_ascii=False,
        )

    fake = FakeOllama([responder] * 5)
    result = make_evaluator(store, fake).evaluate_channel("my", profile, run_id)
    assert result["evaluated"] == 2
    assert result["failed"] == 0
    assert len(fake.calls) == 4
    store.close()


def test_persistent_invalid_single_is_saved_as_error_not_success(tmp_path: Path) -> None:
    config = load_agent_config()
    profile = config.channels["my"]
    store, run_id = make_store(tmp_path, count=1)
    fake = FakeOllama(["плохо", "плохо"])
    result = make_evaluator(store, fake, batch_size=1).evaluate_channel(
        "my", profile, run_id
    )
    assert result["evaluated"] == 0
    assert result["failed"] == 1
    latest = store.latest_evaluation_any("my", "tmdb:movie:1")
    assert latest["status"] == "error"
    assert "JSON" in latest["error"]
    assert store.successful_candidate_ids(
        "my", MODEL, prompt_hash("my", profile)
    ) == set()
    store.close()


def test_transport_failure_aborts_run_not_marks_candidate_bad(tmp_path: Path) -> None:
    config = load_agent_config()
    profile = config.channels["my"]
    store, run_id = make_store(tmp_path)
    fake = FakeOllama([OllamaUnavailable("Ollama недоступна")] * 2)
    with pytest.raises(OllamaUnavailable):
        make_evaluator(store, fake).evaluate_channel("my", profile, run_id)
    assert len(fake.calls) == 2
    assert store.successful_candidate_ids(
        "my", MODEL, prompt_hash("my", profile)
    ) == set()
    assert store.latest_evaluation_any("my", "tmdb:movie:1") is None
    store.close()
