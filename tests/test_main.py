from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from zoneinfo import ZoneInfo

import pytest

from iptv_manager.__main__ import main, next_program_start


def test_next_program_start_uses_next_six_am():
    zone = ZoneInfo("Europe/Saratov")

    assert next_program_start(datetime(2026, 12, 20, 5, 59, tzinfo=zone)) == datetime(2026, 12, 20, 6, 0, tzinfo=zone)
    assert next_program_start(datetime(2026, 12, 20, 6, 0, tzinfo=zone)) == datetime(2026, 12, 21, 6, 0, tzinfo=zone)
    assert next_program_start(datetime(2026, 12, 20, 23, 0, tzinfo=zone)) == datetime(2026, 12, 21, 6, 0, tzinfo=zone)


async def test_main_starts_three_workers_and_cleans_up(monkeypatch, tmp_path):
    settings = SimpleNamespace(
        admin_user="admin",
        admin_password="secret",
        data_dir=tmp_path / "data",
        media_dir=tmp_path / "media",
        cookie_file=None,
        min_free_bytes=0,
        normalization_timeout_seconds=14400,
        tvh_xmltv_socket=str(tmp_path / "xmltv.sock"),
        timezone="Europe/Saratov",
        encoder="software",
        stall_timeout=15,
        tvh_admin_url="http://tvh:9981",
        tvh_stream_url="http://nas:9981",
    )
    repo = Mock()
    repo.list_sources.return_value = [SimpleNamespace(kind="local", url=str(settings.media_dir / "My"))]
    scheduler = Mock()
    supervisor = Mock()
    supervisor.start = AsyncMock()
    supervisor.stop = AsyncMock()
    supervisor.worker_tasks = {}

    class FakeServer:
        def __init__(self, config):
            self.config = config

        async def serve(self):
            return None

    monkeypatch.setattr("iptv_manager.__main__.Settings", lambda: settings)
    monkeypatch.setattr("iptv_manager.__main__.Repository", lambda path: repo)
    monkeypatch.setattr("iptv_manager.__main__.start_nightly_scheduler", lambda *args: scheduler)
    monkeypatch.setattr("iptv_manager.__main__.ChannelSupervisor", lambda *args: supervisor)
    monkeypatch.setattr("iptv_manager.__main__.create_app", Mock())
    monkeypatch.setattr("iptv_manager.__main__.uvicorn.Server", FakeServer)
    monkeypatch.setattr("iptv_manager.__main__.uvicorn.Config", Mock())

    await main()

    assert [call.args[0] for call in supervisor.start.await_args_list] == ["my", "kids", "relax"]
    assert [call.args[0] for call in supervisor.stop.await_args_list] == ["my", "kids", "relax"]
    scheduler.shutdown.assert_called_once_with(wait=False)


async def test_main_rejects_default_password(monkeypatch, tmp_path):
    settings = SimpleNamespace(admin_password="change-me", data_dir=tmp_path)
    monkeypatch.setattr("iptv_manager.__main__.Settings", lambda: settings)

    with pytest.raises(RuntimeError, match="IPTV_ADMIN_PASSWORD"):
        await main()
