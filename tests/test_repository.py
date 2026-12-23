from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from iptv_manager.domain import MediaItem, Program, ScheduleEntry, SourceSpec


def test_channels_are_seeded(repo):
    assert [(c.key, c.name, c.number) for c in repo.list_channels()] == [
        ("my", "My", 1),
        ("kids", "Kids", 2),
        ("relax", "Relax", 3),
    ]


def test_download_monitor_recovers_after_restart(repo, tmp_path):
    repo.update_download("incomplete", "my", "youtube", "Interrupted", "downloading", 100, 200)
    path = tmp_path / "ready.mp4"
    path.write_bytes(b"validated cached file")
    repo.upsert_media(MediaItem("ready", "my", "Ready", path, 60, "youtube"))
    repo.update_download("video:my:ready", "my", "youtube", "Ready", "checking")
    repo.seed_ready_downloads()
    jobs = {job["id"]: job for job in repo.list_downloads("my")}
    assert jobs["incomplete"]["state"] == "error"
    assert jobs["video:my:ready"]["state"] == "ready"


def test_source_and_ready_media_round_trip(repo):
    source = SourceSpec(
        None, "my", "youtube_video", "https://youtu.be/example", True, 0
    )
    source_id = repo.add_source(source)
    item = MediaItem(
        "media-1",
        "my",
        "Film",
        Path("/data/cache/film.mp4"),
        60.0,
        "youtube",
        "https://youtu.be/example",
    )
    repo.upsert_media(item)

    assert repo.media_by_source_url("https://youtu.be/example").id == "media-1"
    assert repo.list_sources("my")[0].id == source_id
    assert repo.list_ready_media("my") == [item]


def test_disabled_sources_can_be_listed_and_reenabled(repo):
    source_id = repo.add_source(
        SourceSpec(None, "my", "vk_video", "https://vk.com/video-1_2")
    )
    repo.set_source_enabled(source_id, False)
    assert repo.list_sources("my") == []
    assert repo.list_sources("my", enabled_only=False)[0].enabled is False
    repo.set_source_enabled(source_id, True)
    assert repo.list_sources("my")[0].enabled is True


def test_queue_reordering_and_exclusion(repo):
    first = MediaItem("a", "my", "A", Path("/a.mkv"), 10, "local", position=0)
    second = MediaItem("b", "my", "B", Path("/b.mkv"), 20, "local", position=1)
    repo.upsert_media(first)
    repo.upsert_media(second)

    repo.reorder_media("my", ["b", "a"])
    assert [item.id for item in repo.list_ready_media("my")] == ["b", "a"]

    repo.set_media_status("b", "excluded")
    repo.upsert_media(second)  # A later scan rediscovers the same file.
    assert [item.id for item in repo.list_ready_media("my")] == ["a"]
    with pytest.raises(ValueError, match="invalid media status"):
        repo.set_media_status("a", "deleted")


def test_program_round_trip(repo):
    start = datetime(2026, 12, 20, 6, tzinfo=timezone.utc)
    program = Program(
        "my",
        start,
        (ScheduleEntry("media-1", "Film", Path("/film.mp4"), 0, 60),),
    )
    repo.save_program(program)

    loaded = repo.latest_program("my", start + timedelta(hours=1))
    assert loaded == program
    assert repo.latest_program("my", start - timedelta(seconds=1)) is None


def test_events_are_filtered_and_limited(repo):
    repo.record_event("my", "prepare_success", "My ready")
    repo.record_event("kids", "prepare_error", "Kids failed")

    events = repo.list_events("my")
    assert len(events) == 1
    assert events[0]["message"] == "My ready"
    assert events[0]["kind"] == "prepare_success"
    assert len(repo.list_events(limit=1)) == 1


def test_migration_preserves_old_queue_and_exclusion(tmp_path):
    from iptv_manager.repository import Repository

    repo = Repository(tmp_path / "old.db")
    with repo.connect() as db:
        db.execute("""CREATE TABLE media(id TEXT PRIMARY KEY,channel TEXT,title TEXT,path TEXT,
                      duration REAL,origin TEXT,source_url TEXT UNIQUE,has_audio INTEGER,status TEXT,position INTEGER)""")
        db.executemany("INSERT INTO media VALUES (?,?,?,?,?,?,?,?,?,?)", [
            ("old", "my", "Old", "/old", 20, "youtube", "old-url", 1, "excluded", 7),
            ("other", "my", "Other", "/other", 30, "local", None, 1, "ready", 2),
        ])
    repo.init_schema()
    repo.init_schema()
    assert [(i.id, i.status, i.position) for i in repo.list_ready_media("my", True)] == [
        ("other", "ready", 2), ("old", "excluded", 7),
    ]
    repo.attach_media("kids", "old")
    assert repo.list_ready_media("kids")[0].path == Path("/old")
