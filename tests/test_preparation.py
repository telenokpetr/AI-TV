import asyncio
import threading
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, call

import pytest

from iptv_manager.domain import MediaItem, Program, ScheduleEntry, SourceSpec
from iptv_manager.preparation import NightlyMaintenance, PreparationService, start_nightly_scheduler


START = datetime(2026, 12, 20, 6, tzinfo=timezone.utc)


def media(key: str = "film") -> MediaItem:
    return MediaItem(key, "my", key.title(), Path(f"/{key}.mkv"), 60, "local")


def service(repo, tmp_path, min_free_bytes=0):
    normalizer = Mock()
    normalizer.ensure.side_effect = lambda item, info=None: item
    return PreparationService(
        repo,
        Mock(),
        Mock(),
        Mock(),
        tmp_path / "normalized",
        min_free_bytes=min_free_bytes,
        normalizer=normalizer,
    )


def configured_repo(item=None):
    repo = Mock()
    repo.list_sources.return_value = []
    repo.latest_program.return_value = None
    repo.curated_media.return_value = {}
    repo.list_ready_media.return_value = [item or media()]
    return repo


def test_prepare_uses_ready_media_and_saves_program(tmp_path):
    repo = configured_repo()
    program = service(repo, tmp_path).prepare_channel("my", START)

    repo.save_program.assert_called_once_with(program)
    assert sum(entry.duration for entry in program.entries) == 86_400
    repo.record_event.assert_any_call("my", "prepare_success", program.start_at.isoformat() + ": 1440 entries")


def test_ready_media_is_normalized_and_original_remains_in_repository(tmp_path):
    original = media("film")
    normalized_path = tmp_path / "normalized" / "film.mkv"
    normalized = replace(original, path=normalized_path)
    repo = configured_repo(original)
    preparation = service(repo, tmp_path)
    preparation.validator.validate.return_value = Mock(video_codec="av1")
    preparation.normalizer.ensure.side_effect = lambda item, info=None: normalized

    program = preparation.prepare_channel("my", START)

    assert program.entries[0].path == normalized_path
    preparation.normalizer.ensure.assert_called_once()
    assert preparation.normalizer.ensure.call_args.args[0] == original
    repo.upsert_media.assert_not_called()


def test_previous_program_advances_ready_queue(tmp_path):
    items = [media("a"), media("b"), media("c")]
    repo = configured_repo()
    repo.list_ready_media.return_value = items
    repo.latest_program.return_value = Program(
        "my",
        START - timedelta(days=1),
        (
            ScheduleEntry("a", "A", items[0].path, 0, 43_200),
            ScheduleEntry("b", "B", items[1].path, 43_200, 43_200),
        ),
    )

    program = service(repo, tmp_path).prepare_channel("my", START)

    assert program.entries[0].item_id == "c"
    repo.reorder_media.assert_called_once_with("my", ["c", "a", "b"])


def test_same_program_start_does_not_advance_queue_twice(tmp_path):
    items = [media("a"), media("b")]
    repo = configured_repo()
    repo.list_ready_media.return_value = items
    repo.latest_program.return_value = Program(
        "my",
        START,
        (ScheduleEntry("a", "A", items[0].path, 0, 86_400),),
    )

    program = service(repo, tmp_path).prepare_channel("my", START)

    assert program.entries[0].item_id == "a"
    repo.reorder_media.assert_called_once_with("my", ["a", "b"])


def test_source_error_does_not_cancel_other_sources(tmp_path):
    repo = configured_repo()
    sources = [
        SourceSpec(1, "my", "youtube_video", "https://youtu.be/bad"),
        SourceSpec(2, "my", "vk_video", "https://vk.com/video1_2"),
    ]
    repo.list_sources.return_value = sources
    preparation = service(repo, tmp_path)
    preparation.downloads.ingest.side_effect = [RuntimeError("network down"), None]

    program = preparation.prepare_channel("my", START)

    assert preparation.downloads.ingest.call_count == 2
    assert len(program.entries) == 1_440
    repo.record_event.assert_any_call(
        "my", "source_error", "https://youtu.be/bad: network down"
    )
    repo.save_program.assert_called_once_with(program)


def test_local_scan_errors_are_logged(tmp_path):
    repo = configured_repo()
    repo.list_sources.return_value = [SourceSpec(1, "my", "local", "/media/My")]
    preparation = service(repo, tmp_path)
    preparation.local.scan.return_value = []
    invalid_path = Path("/media/My/bad.mkv")
    preparation.local.errors = [(invalid_path, "broken")]

    preparation.prepare_channel("my", START)

    repo.record_event.assert_any_call(
        "my", "local_media_invalid", f"{invalid_path}: broken"
    )
    repo.save_program.assert_called_once()


def test_insufficient_space_keeps_previous_program(tmp_path, monkeypatch):
    repo = configured_repo()
    monkeypatch.setattr(
        "iptv_manager.preparation.shutil.disk_usage",
        lambda path: SimpleNamespace(free=1024),
    )

    with pytest.raises(RuntimeError, match="insufficient free space"):
        service(repo, tmp_path, min_free_bytes=2048).prepare_channel("my", START)

    repo.save_program.assert_not_called()
    repo.list_sources.assert_not_called()
    repo.record_event.assert_any_call("my", "prepare_error", "insufficient free space for preparation")


def test_failed_preparation_does_not_replace_program(tmp_path):
    repo = configured_repo()
    repo.list_ready_media.side_effect = RuntimeError("database busy")

    with pytest.raises(RuntimeError, match="database busy"):
        service(repo, tmp_path).prepare_channel("my", START)

    repo.save_program.assert_not_called()
    repo.record_event.assert_any_call("my", "prepare_error", "database busy")


def test_concurrent_preparation_is_rejected(tmp_path):
    repo = configured_repo()
    preparation = service(repo, tmp_path)
    entered = threading.Event()
    release = threading.Event()

    def slow_sources(channel):
        entered.set()
        release.wait(timeout=2)
        return []

    repo.list_sources.side_effect = slow_sources
    first = threading.Thread(target=lambda: preparation.prepare_channel("my", START))
    first.start()
    assert entered.wait(timeout=1)
    try:
        with pytest.raises(RuntimeError, match="уже выполняется"):
            preparation.prepare_channel("my", START)
        with pytest.raises(RuntimeError, match="уже выполняется"):
            preparation.prepare_all(START)
    finally:
        release.set()
        first.join(timeout=2)
    assert not first.is_alive()


def test_prepare_all_isolates_channel_failures_and_publishes_xmltv(tmp_path):
    repo = Mock()
    repo.list_channels.return_value = [
        SimpleNamespace(key="my"),
        SimpleNamespace(key="kids"),
        SimpleNamespace(key="relax"),
    ]
    repo.latest_program.return_value = None
    preparation = service(repo, tmp_path)
    good = Program("my", START, (ScheduleEntry("a", "A", media().path, 0, 86_400),))
    preparation.prepare_channel = Mock(side_effect=[good, RuntimeError("no media"), good])

    result = preparation.prepare_all(START)

    assert result["my"] is good
    assert isinstance(result["kids"], RuntimeError)
    assert (tmp_path / "epg.xml").exists()


async def test_nightly_maintenance_stops_prepares_and_restarts():
    order = []
    preparation = Mock()
    preparation.prepare_cached.side_effect = lambda now: order.append(("prepare", now))
    supervisor = Mock()
    supervisor.stop = AsyncMock(side_effect=lambda channel: order.append(("stop", channel)))
    supervisor.start = AsyncMock(side_effect=lambda channel: order.append(("start", channel)))
    maintenance = NightlyMaintenance(preparation, supervisor, ("my", "kids", "relax"), lambda: START)

    await maintenance.run()

    assert order == [
        ("stop", "my"), ("stop", "kids"), ("stop", "relax"),
        ("prepare", START),
        ("start", "my"), ("start", "kids"), ("start", "relax"),
    ]


async def test_nightly_maintenance_restarts_after_failure():
    preparation = Mock()
    preparation.prepare_cached.side_effect = RuntimeError("normalization failed")
    supervisor = Mock()
    supervisor.stop = AsyncMock()
    supervisor.start = AsyncMock()
    maintenance = NightlyMaintenance(preparation, supervisor, ("my", "kids"), lambda: START)

    with pytest.raises(RuntimeError, match="normalization failed"):
        await maintenance.run()

    assert supervisor.start.await_args_list == [call("my"), call("kids")]


async def test_nightly_maintenance_skips_overlap(monkeypatch):
    entered = asyncio.Event()
    release = asyncio.Event()
    preparation = Mock()
    supervisor = Mock()
    supervisor.stop = AsyncMock()
    supervisor.start = AsyncMock()

    async def blocked_to_thread(function, *args):
        entered.set()
        await release.wait()
        return function(*args)

    monkeypatch.setattr("iptv_manager.preparation.asyncio.to_thread", blocked_to_thread)
    maintenance = NightlyMaintenance(preparation, supervisor, ("my",), lambda: START)
    first = asyncio.create_task(maintenance.run())
    await entered.wait()
    await maintenance.run()
    release.set()
    await first

    preparation.prepare_cached.assert_called_once_with(START)


async def test_nightly_scheduler_runs_at_four_and_shuts_down():
    maintenance = Mock()
    scheduler = start_nightly_scheduler(maintenance, "Europe/Saratov")
    try:
        job = scheduler.get_job("nightly-preparation")
        assert job is not None
        assert "hour='4'" in str(job.trigger)
        assert "minute='0'" in str(job.trigger)
    finally:
        scheduler.shutdown(wait=False)


def test_mixed_preparation_uses_episode_source_and_retries_same_date(repo,tmp_path):
    from dataclasses import replace
    series = [replace(media("ep2"), duration=2700), replace(media("ep1"),duration=2700)]
    video = replace(media("youtube"), origin="youtube",duration=1200)
    repo.upsert_media(video)
    repo.add_source(SourceSpec(None,"my","local_series","/media/Series"))
    preparation = service(repo,tmp_path)
    preparation.local.scan.return_value=series
    preparation.local.errors=[]
    first=preparation.prepare_channel("my",START)
    assert first.entries[0].item_id=="ep1"
    assert first.entries[1].item_id=="youtube"
    assert first.entries[3].item_id=="ep2"
    assert preparation.prepare_channel("my",START)==first
    next_day=preparation.prepare_channel("my",START+timedelta(days=1))
    assert all(entry.item_id=="youtube" for entry in next_day.entries)


def test_missing_ready_file_is_removed_from_next_program(repo, tmp_path):
    from iptv_manager.media import MediaValidator
    old = Program("my", START, (ScheduleEntry("old", "Old", tmp_path/"old", 0, 86400),))
    repo.save_program(old)
    repo.upsert_media(MediaItem("gone", "my", "Gone", tmp_path/"removed.mkv", 3600, "local"))
    preparation = service(repo, tmp_path)
    preparation.validator = MediaValidator()
    with pytest.raises(ValueError, match="at least one"):
        preparation.prepare_channel("my", START + timedelta(days=1))
    assert repo.list_ready_media("my") == []
    assert repo.latest_program("my", START + timedelta(days=1)) == old


def test_recommendation_failure_preserves_ranks(tmp_path):
    repo = configured_repo()
    repo.list_sources.return_value = [SourceSpec(1, "my", "youtube_recommendations", "feed")]
    preparation = service(repo, tmp_path)
    preparation.downloads.ingest.side_effect = RuntimeError("offline")
    preparation.prepare_channel("my", START)
    repo.refresh_recommendation_ranks.assert_not_called()
