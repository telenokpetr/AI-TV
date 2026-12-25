from base64 import b64encode
from datetime import datetime, timedelta
from unittest.mock import AsyncMock, Mock
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from iptv_manager.config import Settings
from iptv_manager.domain import Program, ScheduleEntry, SourceSpec
from iptv_manager.stream_hub import StreamHub
from iptv_manager.web import create_app


def auth():
    return {"Authorization": "Basic " + b64encode(b"admin:secret").decode()}


def client(repo, tmp_path):
    settings = Settings(
        admin_user="admin",
        admin_password="secret",
        data_dir=tmp_path,
        tvh_admin_url="http://tvh:9981",
        tvh_stream_url="http://nas:9981",
    )
    supervisor = Mock()
    supervisor.status.side_effect = lambda channel: {
        "channel": channel,
        "pid": 100,
        "running": True,
        "streaming": True,
        "bytes_sent": 200,
        "last_progress_age": 0.1,
        "stopped": False,
    }
    supervisor.start = AsyncMock()
    supervisor.stop = AsyncMock()
    supervisor.restart = AsyncMock()
    app = create_app(settings, repo, supervisor, StreamHub(), Mock())
    return TestClient(app, client=("127.0.0.1", 50000))


def test_health_is_public(repo, tmp_path):
    assert client(repo, tmp_path).get("/health").json() == {"status": "ok"}


def test_embedded_panel_uses_proxy_prefix(repo, tmp_path):
    api = client(repo, tmp_path)
    response = api.get("/", headers=auth() | {"X-Forwarded-Prefix": "/ai-tv"})
    assert response.status_code == 200
    assert 'content="/ai-tv"' in response.text
    assert '/ai-tv/static/app.js' in response.text
    assert response.headers["Content-Security-Policy"] == "frame-ancestors 'self'"
    assert api.get("/static/app.js", headers={"X-Forwarded-Prefix": "/ai-tv"}).status_code == 200
    assert api.get("/ai-tv/static/app.js", headers={"X-Forwarded-Prefix": "/ai-tv"}).status_code == 200


def test_download_monitor_is_authenticated_and_channel_scoped(repo, tmp_path):
    repo.update_download("a", "my", "youtube", "Video", "downloading", 100, 200, 50, 2)
    repo.update_download("b", "kids", "vk", "Kids", "ready", 200, 200)
    api = client(repo, tmp_path)
    assert api.get("/api/channels/my/downloads").status_code == 401
    jobs = api.get("/api/channels/my/downloads", headers=auth()).json()
    assert [job["id"] for job in jobs] == ["a"]
    assert jobs[0]["speed"] == 50 and jobs[0]["eta"] == 2
    assert api.post("/api/channels/my/downloads", headers=auth(),
                    json={"kind": "local", "url": "/private"}).status_code == 422


def test_imported_torrents_cannot_be_restarted_from_panel(repo, tmp_path):
    torrent_hash = "a" * 40
    repo.update_download("torrent:" + torrent_hash, "my", "torrent", "Series", "imported")
    result = client(repo, tmp_path).post(f"/api/torrents/{torrent_hash}/control",
                                       headers=auth(), json={"action": "start"})
    assert result.status_code == 409


def test_video_download_prepares_program_on_server(repo, tmp_path):
    api = client(repo, tmp_path)
    api.app.preparation.download_one.return_value = ["video"]
    api.app.preparation.prepare_cached.return_value = {"my": Mock(entries=[])}
    response = api.post("/api/channels/my/downloads", headers=auth(),
                        json={"kind": "youtube_video", "url": "https://youtu.be/example"})
    assert response.status_code == 200 and response.json()["program_ready"]
    api.app.preparation.prepare_cached.assert_called_once()


def test_api_requires_password(repo, tmp_path):
    api = client(repo, tmp_path)

    assert api.get("/api/channels").status_code == 401
    assert api.get("/api/channels", headers=auth()).status_code == 200
    assert api.get("/api/channels", headers={"Authorization": "Basic YWRtaW46d3Jvbmc="}).status_code == 401


def test_channels_and_playlist(repo, tmp_path):
    api = client(repo, tmp_path)

    assert len(api.get("/api/channels", headers=auth()).json()) == 3
    playlist = api.get("/tvheadend/channels.m3u")
    assert playlist.status_code == 200
    assert playlist.text.count("#EXTINF") == 3


def test_source_add_enable_list_and_delete(repo, tmp_path):
    api = client(repo, tmp_path)
    response = api.post(
        "/api/channels/my/sources",
        json={"kind": "youtube_video", "url": "https://youtu.be/example"},
        headers=auth(),
    )
    source_id = response.json()["id"]

    assert response.status_code == 200
    assert api.get("/api/channels/my/sources", headers=auth()).json()[0]["enabled"] is True
    api.post(f"/api/sources/{source_id}/enabled", json={"enabled": False}, headers=auth())
    assert api.get("/api/channels/my/sources", headers=auth()).json()[0]["enabled"] is False
    assert api.delete(f"/api/sources/{source_id}", headers=auth()).status_code == 200
    assert api.get("/api/channels/my/sources", headers=auth()).json() == []


def test_source_kind_is_validated(repo, tmp_path):
    response = client(repo, tmp_path).post(
        "/api/channels/my/sources",
        json={"kind": "unknown", "url": "https://example.com"},
        headers=auth(),
    )

    assert response.status_code == 422


def test_media_queue_and_exclusion(repo, tmp_path):
    repo.add_source(SourceSpec(None, "my", "local", "/media/My"))
    from iptv_manager.domain import MediaItem
    from pathlib import Path

    first = MediaItem("a", "my", "A", Path("/a.mkv"), 60, "local")
    second = MediaItem("b", "my", "B", Path("/b.mkv"), 60, "local")
    repo.upsert_media(first)
    repo.upsert_media(second)
    api = client(repo, tmp_path)

    response = api.post(
        "/api/channels/my/queue", json={"item_ids": ["b", "a"]}, headers=auth()
    )
    assert response.status_code == 200
    assert [item["id"] for item in api.get("/api/channels/my/media", headers=auth()).json()] == ["b", "a"]
    assert api.post("/api/media/b/status", json={"status": "excluded"}, headers=auth()).status_code == 200
    assert [item["id"] for item in api.get("/api/channels/my/media", headers=auth()).json()] == ["a"]


def test_shared_video_has_independent_queue_and_exclusions(repo, tmp_path):
    from iptv_manager.domain import MediaItem

    api = client(repo, tmp_path)
    for item_id in ("a", "b"):
        repo.upsert_media(MediaItem(item_id, "my", item_id, tmp_path / item_id, 60, "local"))
        assert api.post(f"/api/channels/kids/media/{item_id}", headers=auth()).is_success

    def queue(channel):
        return [item["id"] for item in api.get(f"/api/channels/{channel}/media", headers=auth()).json()]

    assert api.post("/api/channels/kids/queue", json={"item_ids": ["b", "a"]}, headers=auth()).is_success
    assert queue("kids") == ["b", "a"]
    assert queue("my") == ["a", "b"]
    assert api.post("/api/media/b/status", json={"status": "excluded"}, headers=auth()).status_code == 422
    status_url = "/api/channels/kids/media/b/status"
    assert api.post(status_url, json={"status": "excluded"}, headers=auth()).is_success
    assert api.post("/api/channels/kids/media/b", headers=auth()).json()["status"] == "excluded"
    assert queue("kids") == ["a"]
    assert queue("my") == ["a", "b"]
    assert api.post(status_url, json={"status": "ready"}, headers=auth()).is_success
    assert queue("kids") == ["b", "a"]


def test_rejects_unknown_channel_control(repo, tmp_path):
    response = client(repo, tmp_path).post(
        "/api/channels/unknown/control", json={"action": "restart"}, headers=auth()
    )

    assert response.status_code == 404


def test_control_dispatches_requested_action(repo, tmp_path):
    api = client(repo, tmp_path)

    for action in ("start", "stop", "restart"):
        response = api.post(
            "/api/channels/kids/control", json={"action": action}, headers=auth()
        )
        assert response.status_code == 200
        getattr(api.app.supervisor, action).assert_awaited_once_with("kids")

    assert api.post(
        "/api/channels/kids/control", json={"action": "destroy"}, headers=auth()
    ).status_code == 422


def test_now_next_uses_saved_program(repo, tmp_path):
    zone = ZoneInfo("Europe/Saratov")
    start = datetime.now(zone).replace(microsecond=0) - timedelta(hours=1)
    program = Program(
        "my",
        start,
        (
            ScheduleEntry("a", "Первый", __import__("pathlib").Path("/a.mkv"), 0, 3600),
            ScheduleEntry("b", "Второй", __import__("pathlib").Path("/b.mkv"), 3600, 82800),
        ),
    )
    repo.save_program(program)

    result = client(repo, tmp_path).get("/api/channels/my/now", headers=auth()).json()

    assert result == {
        "current": {"title": "Второй", "item_id": "b"},
        "next": {"title": "Первый", "item_id": "a"},
    }


def test_manual_preparation_reports_each_channel(repo, tmp_path):
    api = client(repo, tmp_path)
    program = Program("my", datetime.now(ZoneInfo("Europe/Saratov")), ())
    api.app.preparation.prepare_all.return_value = {
        "my": program,
        "kids": RuntimeError("no media"),
        "relax": program,
    }

    response = api.post("/api/jobs/prepare", headers=auth())

    assert response.status_code == 200
    assert response.json()["my"] == {"status": "ok", "entries": 0}
    assert response.json()["kids"] == {"status": "error", "error": "no media"}


def test_system_and_status_are_serializable(repo, tmp_path, monkeypatch):
    monkeypatch.setattr("iptv_manager.web.TvheadendClient.health", lambda self: True)
    api = client(repo, tmp_path)

    system = api.get("/api/system", headers=auth())
    status = api.get("/api/status", headers=auth())

    assert system.status_code == 200
    assert set(system.json()["disk"]) == {"total", "used", "free"}
    assert status.json()["my"]["streaming"] is True


def test_unknown_stream_is_rejected(repo, tmp_path):
    assert client(repo, tmp_path).get("/streams/unknown").status_code == 404


def test_settings_reject_unknown_encoder(tmp_path):
    with pytest.raises(ValidationError):
        Settings(encoder="automatic", data_dir=tmp_path)


def test_settings_treat_empty_cookie_file_as_disabled(tmp_path):
    assert Settings(cookie_file="", data_dir=tmp_path).cookie_file is None


def test_dashboard_contains_channel_controls(repo, tmp_path):
    response = client(repo, tmp_path).get("/", headers=auth())

    assert response.status_code == 200
    assert "My" in response.text and "Kids" in response.text and "Relax" in response.text
    assert 'data-action="prepare"' in response.text
    assert 'data-control="restart"' in response.text
    assert "/static/app.js" in response.text


def test_dashboard_requires_password(repo, tmp_path):
    assert client(repo, tmp_path).get("/").status_code == 401
