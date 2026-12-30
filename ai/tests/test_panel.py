from __future__ import annotations

import time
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
        assert [channel["key"] for channel in payload["channels"]] == [
            "my", "kids", "relax", "vitya"
        ]
        channel = payload["channels"][0]
        assert channel["count"] == 1
        item = channel["items"][0]
        assert item["title"] == "Тестовый фильм"
        assert item["type_label"] == "Фильм"
        assert item["feedback"] is None
        assert item["description"] == "Описание не указано."
        assert item["image"] is None
        assert channel["counts"]["unrated"] == 1
        vitya = next(channel for channel in payload["channels"] if channel["key"] == "vitya")
        assert vitya["title"] == "витялохматаяжопа"
        assert vitya["source_mix"] == {"series": 30, "movies": 30, "youtube": 40}
        assert vitya["logo"] == "/panel-static/channels/vitya-logo.png"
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


def test_panel_shows_unrated_harvested_card_in_review_queue(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    path = tmp_path / "agent.db"
    store = _seeded_store(path, settings)
    store.set_feedback("my", "tmdb:movie:1", "like")
    store.upsert_candidates(
        "my",
        [
            {
                "id": "tmdb:movie:2",
                "title": "Новый фильм из добора",
                "kind": "movie",
                "date": "2024-02-01",
                "rating": 8.1,
                "votes": 600,
                "age": 12,
                "localized_title": "Локализованный фильм",
                "localized_countries": ["Южная Корея"],
                "localized_genres": ["драма"],
                "localized_year": 2024,
            }
        ],
        origin="harvest",
        deactivate_missing=False,
    )
    store.close()
    with Store(path) as reopened:
        payload = build_panel_payload(settings, reopened, tmp_path / "panel-assets")
    channel = payload["channels"][0]
    assert channel["count"] == 2
    assert channel["counts"]["like"] == 1
    assert channel["counts"]["unrated"] == 1
    assert channel["avg_score"] == 82.0
    new_item = next(item for item in channel["items"] if item["id"] == "tmdb:movie:2")
    assert new_item["score"] is None
    assert new_item["confidence"] is None
    assert new_item["feedback"] is None
    assert new_item["title"] == "Локализованный фильм"
    assert new_item["original_title"] == "Новый фильм из добора"
    assert new_item["countries"] == ["Южная Корея"]
    assert new_item["genres"] == ["драма"]
    assert new_item["year"] == 2024
    assert new_item["origin"] == "harvest"
    assert new_item["first_seen_at"]
    assert new_item["reason"] == "Оценка ИИ пока не рассчитана."


def test_panel_refresh_endpoint_uses_callback_and_reports_unavailable(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    path = tmp_path / "agent.db"
    store = _seeded_store(path, settings)
    store.close()
    assets = tmp_path / "panel-assets"
    assets.mkdir()
    calls: list[str] = []

    def refresh():
        calls.append("called")
        return {"total_added": 3, "total_qualified_added": 2, "channels": {}}

    client = create_app(settings, path, assets, refresh=refresh).test_client()
    automatic = client.post("/api/refresh")
    assert automatic.status_code == 400
    assert automatic.get_json()["ok"] is False
    assert calls == []
    response = client.post("/api/refresh", headers={"X-Refresh-Requested-By": "manual-button"})
    assert response.status_code == 200
    assert response.get_json() == {
        "ok": True,
        "result": {"total_added": 3, "total_qualified_added": 2, "channels": {}},
    }
    assert calls == ["called"]
    unavailable = create_app(settings, path, assets).test_client().post("/api/refresh")
    assert unavailable.status_code == 503
    assert unavailable.get_json()["ok"] is False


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


def test_panel_channel_survey_create_update_and_validation(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    path = tmp_path / "agent.db"
    _seeded_store(path, settings).close()
    assets = tmp_path / "panel-assets"
    assets.mkdir()
    client = create_app(settings, path, assets).test_client()

    created = client.post(
        "/api/channels",
        json={
            "title": "Витрина юмора",
            "description": "Лёгкие комедии, обзоры и смешные ролики.",
            "interests": "юмор, обзоры\nмемы",
            "avoid": ["политика", "ужасы"],
            "custom_prompt": "Не предлагай ролики длиннее часа.",
        },
    )
    assert created.status_code == 200
    created_data = created.get_json()
    assert created_data["channel"] == "vitrina-yumora"
    assert created_data["profile"]["source_mix"] == {
        "series": 30, "movies": 30, "youtube": 40
    }
    assert created_data["profile"]["nas_sync"] is False

    payload = client.get("/api/panel").get_json()
    new_channel = next(
        channel for channel in payload["channels"] if channel["key"] == "vitrina-yumora"
    )
    assert new_channel["is_custom"] is True
    assert new_channel["custom_prompt"] == "Не предлагай ролики длиннее часа."

    updated = client.put(
        "/api/channels/kids/profile",
        json={
            "description": "Только спокойные детские мультфильмы.",
            "source_mix": {"series": 50, "movies": 50, "youtube": 0},
            "custom_prompt": "Никаких игровых роликов.",
        },
    )
    assert updated.status_code == 200
    assert updated.get_json()["ok"] is True
    assert updated.get_json()["prompt_changed"] is True
    kids = next(
        channel
        for channel in client.get("/api/panel").get_json()["channels"]
        if channel["key"] == "kids"
    )
    assert kids["source_mix"] == {"series": 50, "movies": 50, "youtube": 0}
    assert kids["custom_prompt"] == "Никаких игровых роликов."
    # Hard rules from the original profile survive a survey edit.
    assert kids["age_max"] == 14
    assert "source_mix" in kids and kids["interests"]

    invalid = client.put(
        "/api/channels/kids/profile",
        json={"source_mix": {"series": 30, "movies": 30, "youtube": 30}},
    )
    assert invalid.status_code == 400
    assert "100" in invalid.get_json()["error"]
    missing = client.post("/api/channels", json={"title": "", "description": ""})
    assert missing.status_code == 400
    duplicate = client.post(
        "/api/channels", json={"key": "kids", "title": "Kids", "description": "Описание"}
    )
    assert duplicate.status_code == 409


def test_panel_starts_background_reevaluation_and_exposes_result(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    path = tmp_path / "agent.db"
    _seeded_store(path, settings).close()
    assets = tmp_path / "panel-assets"
    assets.mkdir()
    calls: list[tuple[str, bool]] = []

    def evaluate(channel, force, progress):
        calls.append((channel, force))
        progress("Оцениваю карточки…")
        return {
            "run_id": 12,
            "status": "ok",
            "channels": {channel: {"evaluated": 1, "failed": 0, "already_evaluated": 0}},
        }

    client = create_app(
        settings, path, assets, evaluate_channel=evaluate
    ).test_client()
    started = client.post("/api/channels/my/evaluate", json={"force": True})
    assert started.status_code == 202
    job = started.get_json()["job"]
    for _ in range(100):
        status = client.get("/api/channels/my/evaluate").get_json()["job"]
        if status["state"] != "running":
            break
        time.sleep(0.01)
    assert status["state"] == "done"
    assert status["result"]["run_id"] == 12
    assert calls == [("my", True)]
    assert client.post("/api/channels/unknown/evaluate").status_code == 404
    assert client.post("/api/channels/my/evaluate").status_code in {202, 409}


def test_panel_connects_and_disconnects_youtube_channel(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    path = tmp_path / "agent.db"
    _seeded_store(path, settings).close()
    assets = tmp_path / "panel-assets"
    assets.mkdir()

    def connect(channel, url):
        from ai_tv_agent.channels import with_stored_channels
        from ai_tv_agent.store import Store

        with Store(path) as current:
            profile = with_stored_channels(settings, current).agent.channels[channel]
            updated = profile.model_copy(
                update={
                    "youtube_url": "https://www.youtube.com/channel/UCBR8-60-B28hp2BmDPdntcQ",
                    "youtube_channel_id": "UCBR8-60-B28hp2BmDPdntcQ",
                    "youtube_title": "Мой тестовый канал",
                }
            )
        return {
            "profile": updated,
            "channel_id": updated.youtube_channel_id,
            "channel_title": updated.youtube_title,
            "url": updated.youtube_url,
            "videos": {"selected": 3, "new": 2, "changed": 0},
        }

    client = create_app(settings, path, assets, youtube_connector=connect).test_client()
    response = client.post(
        "/api/channels/vitya/youtube", json={"url": "@mychannel"}
    )
    assert response.status_code == 200
    assert response.get_json()["ok"] is True
    assert "profile" not in response.get_json()["result"]
    vitya = next(
        channel
        for channel in client.get("/api/panel").get_json()["channels"]
        if channel["key"] == "vitya"
    )
    assert vitya["youtube"]["channel_id"] == "UCBR8-60-B28hp2BmDPdntcQ"
    assert vitya["youtube"]["title"] == "Мой тестовый канал"
    assert vitya["logo"] == "/panel-static/channels/vitya-logo.png"

    removed = client.delete("/api/channels/vitya/youtube")
    assert removed.status_code == 200
    vitya = next(
        channel
        for channel in client.get("/api/panel").get_json()["channels"]
        if channel["key"] == "vitya"
    )
    assert vitya["youtube"] == {"url": "", "channel_id": "", "title": ""}


def test_panel_reports_missing_callbacks_as_unavailable(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    path = tmp_path / "agent.db"
    _seeded_store(path, settings).close()
    assets = tmp_path / "panel-assets"
    assets.mkdir()
    client = create_app(settings, path, assets).test_client()
    payload = client.get("/api/panel").get_json()
    assert payload["capabilities"] == {
        "refresh": False,
        "evaluate": False,
        "youtube": False,
    }
    assert client.post("/api/channels/my/evaluate", json={}).status_code == 503
    assert (
        client.post("/api/channels/my/youtube", json={"url": "@x"}).status_code
        == 503
    )
