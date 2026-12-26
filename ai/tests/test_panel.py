from __future__ import annotations

from pathlib import Path

from ai_tv_agent.config import load_settings
from ai_tv_agent.models import EvaluationItem
from ai_tv_agent.panel import build_panel_payload, create_app
from ai_tv_agent.panel_assets import _clean_youtube_description
from ai_tv_agent.prompts import prompt_hash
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


def _seeded_store(path: Path, settings):
    store = Store(path)
    store.upsert_candidates(
        "my",
        [
            {
                "id": "tmdb:movie:1",
                "title": "Тестовый фильм",
                "kind": "movie",
                "date": "2024-01-01",
                "rating": 8.0,
                "votes": 500,
                "age": 12,
            }
        ],
    )
    run_id = store.start_run("evaluate", model=settings.runtime.ollama_model, prompt_hash="test")
    store.add_success(
        run_id=run_id,
        channel="my",
        candidate_id="tmdb:movie:1",
        model=settings.runtime.ollama_model,
        prompt_hash=prompt_hash("my", settings.agent.channels["my"]),
        item=EvaluationItem(
            candidate_id="tmdb:movie:1",
            score=82,
            confidence="high",
            topics=["кино"],
            reason="Подходит под вкус.",
            flags=[],
        ),
        raw_json="{}",
    )
    return store


def test_panel_payload_has_channels_cards_and_feedback(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    path = tmp_path / "agent.db"
    store = _seeded_store(path, settings)
    try:
        payload = build_panel_payload(settings, store, tmp_path / "panel-assets")
        assert [channel["key"] for channel in payload["channels"]] == ["my", "kids", "relax"]
        channel = payload["channels"][0]
        assert channel["count"] == 1
        item = channel["items"][0]
        assert item["title"] == "Тестовый фильм"
        assert item["type_label"] == "Фильм"
        assert item["feedback"] is None
        assert item["description"] == "Описание не указано."
        assert item["image"] is None
        assert channel["counts"]["unrated"] == 1
    finally:
        store.close()


def test_panel_http_api_saves_rating_and_serves_assets(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    path = tmp_path / "agent.db"
    store = _seeded_store(path, settings)
    store.close()
    assets = tmp_path / "panel-assets"
    assets.mkdir()
    (assets / "sample.jpg").write_bytes(b"image")
    app = create_app(settings, path, assets)
    client = app.test_client()

    assert client.get("/").status_code == 200
    assert client.get("/panel-assets/sample.jpg").status_code == 200
    first = client.get("/api/panel").get_json()
    assert first["channels"][0]["items"][0]["feedback"] is None

    saved = client.post(
        "/api/feedback",
        json={"channel": "my", "candidate_id": "tmdb:movie:1", "rating": "neutral"},
    )
    assert saved.status_code == 200
    assert saved.get_json()["label"] == "skip"
    second = client.get("/api/panel").get_json()
    assert second["channels"][0]["items"][0]["feedback"] == "skip"
    assert second["channels"][0]["counts"]["neutral"] == 1

    cleared = client.delete(
        "/api/feedback",
        json={"channel": "my", "candidate_id": "tmdb:movie:1"},
    )
    assert cleared.status_code == 200
    assert client.get("/api/panel").get_json()["channels"][0]["items"][0]["feedback"] is None
    assert client.post(
        "/api/feedback",
        json={"channel": "my", "candidate_id": "tmdb:movie:1", "rating": "unknown"},
    ).status_code == 400


def test_youtube_description_cleanup_drops_promo_and_timestamps() -> None:
    raw = (
        "Наш сайт: https://example.test\n"
        "#мультик #дети\n"
        "Всем привет! Это доброе описание приключения.\n"
        "0:00 Начало\n"
        "Подпишись на канал и ставь ЛАЙК https://example.test/sub\n"
    )
    cleaned = _clean_youtube_description(raw)
    assert "Всем привет! Это доброе описание приключения." in cleaned
    assert "https://" not in cleaned
    assert "0:00" not in cleaned
    assert "Подпишись" not in cleaned
