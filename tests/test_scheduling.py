from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from iptv_manager.domain import MediaItem
from iptv_manager.scheduling import (
    advance_queue,
    build_program,
    locate_cyclic,
    locate_entry,
    remaining_entries,
)

START = datetime(2026, 12, 20, 6, tzinfo=timezone.utc)


def item(key: str, seconds: float) -> MediaItem:
    return MediaItem(key, "my", key, Path(f"/{key}.mp4"), seconds, "local")


def test_short_queue_repeats_to_exact_24_hours():
    program = build_program("my", [item("a", 30), item("b", 60)], START)

    assert sum(entry.duration for entry in program.entries) == 86_400
    assert program.entries[-1].duration == 60
    assert program.entries[-1].item_id == "b"
    assert program.end_at == START + timedelta(days=1)
    assert program.entries[0].end_offset == 30


def test_long_queue_preserves_unused_items_and_clips_last():
    items = [item("a", 80_000), item("b", 10_000), item("c", 60)]
    program = build_program("my", items, START)

    assert [entry.item_id for entry in program.entries] == ["a", "b"]
    assert program.entries[-1].duration == 6_400
    assert [media.id for media in advance_queue(items, program)] == ["c", "a", "b"]


def test_fully_consumed_short_queue_keeps_original_order():
    items = [item("a", 30), item("b", 60)]
    program = build_program("my", items, START)
    assert advance_queue(items, program) == items
    assert advance_queue([], program) == []


def test_locate_and_remaining_resume_inside_item():
    program = build_program("my", [item("a", 60)], START)
    now = START + timedelta(seconds=42)

    entry, elapsed = locate_entry(program, now)
    assert (entry.item_id, elapsed) == ("a", 42)

    remaining = remaining_entries(program, now)
    assert remaining[0].source_offset == 42
    assert remaining[0].duration == 18
    assert sum(entry.duration for entry in remaining) == 86_358


def test_cyclic_fallback_uses_previous_program():
    program = build_program("my", [item("a", 60)], START)

    entry, elapsed = locate_cyclic(program, START + timedelta(days=2, seconds=10))
    assert (entry.item_id, elapsed) == ("a", 10)

    remaining = remaining_entries(program, START + timedelta(days=1, seconds=10))
    assert remaining[0].source_offset == 10
    assert remaining[0].duration == 50


def test_locate_rejects_time_outside_program_and_empty_schedule():
    program = build_program("my", [item("a", 60)], START)
    with pytest.raises(LookupError, match="outside"):
        locate_entry(program, START - timedelta(seconds=1))
    with pytest.raises(LookupError, match="outside"):
        locate_entry(program, START + timedelta(days=1))


def test_empty_or_invalid_media_is_rejected():
    with pytest.raises(ValueError, match="at least one"):
        build_program("my", [], START)
    with pytest.raises(ValueError, match="positive"):
        build_program("my", [item("bad", 0)], START)


def test_mixed_series_numeric_order_and_thirty_minute_blocks():
    from iptv_manager.scheduling import build_mixed_program
    episodes = [(f"/series/S01E{n}.mkv", item(str(n), 2700)) for n in (10,2,1)]
    program = build_mixed_program("my", episodes, [item("youtube",1200)],START)
    assert [entry.item_id for entry in program.entries[:7]] == ["1","youtube","youtube","2","youtube","youtube","10"]
    assert program.entries[2].duration == 600
    assert program.entries[4].source_offset == 600
    assert sum(entry.duration for entry in program.entries) == 86400
    assert program.series_cursor == "/series/S01E10.mkv"
    assert program.series_offset == 2700


def test_mixed_series_resume_after_boundary_and_preserve_exhaustion():
    from iptv_manager.scheduling import build_mixed_program
    episodes = [("/series/S01E01", item("ep1",86000)),("/series/S01E02",item("ep2",600))]
    videos = [item("youtube",600)]
    first = build_mixed_program("my", episodes, videos, START)
    assert first.series_cursor == "/series/S01E01" and first.series_offset == 86000
    second = build_mixed_program("my", episodes, videos,START+timedelta(days=1),first)
    assert second.entries[0].item_id == "youtube"
    assert sum(e.duration for e in second.entries[:3]) == 1400
    assert second.entries[3].item_id == "ep2"
    assert second.series_offset == 600
    third = build_mixed_program("my",episodes,videos,START+timedelta(days=2),second)
    fourth = build_mixed_program("my",episodes,videos,START+timedelta(days=3),third)
    assert all(e.item_id == "youtube" for e in third.entries+fourth.entries)
    assert fourth.series_offset == 600


def test_partial_episode_continues_next_day_and_retry_is_deterministic(repo):
    from iptv_manager.scheduling import build_mixed_program
    episodes = [("/series/one",item("ep",90000))]
    first = build_mixed_program("my",episodes,[item("yt",1200)],START)
    repo.save_program(first)
    previous = repo.latest_program("my",START+timedelta(days=1,microseconds=-1))
    tomorrow = START+timedelta(days=1)
    result = build_mixed_program("my",episodes,[item("yt",1200)],tomorrow,previous)
    assert result.entries[0].item_id == "ep"
    assert result.entries[0].source_offset == 86400
    assert result.entries[0].duration == 3600
    repo.save_program(result)
    retry_previous = repo.latest_program("my",tomorrow-timedelta(microseconds=1))
    assert build_mixed_program("my",episodes,[item("yt",1200)],tomorrow,retry_previous) == result


def test_next_day_starts_with_next_episode_when_day_ends_exactly_on_episode():
    from iptv_manager.scheduling import build_mixed_program
    episodes=[("/series/1",item("1",86400)),("/series/2",item("2",600))]
    first=build_mixed_program("my",episodes,[item("yt",1800)],START)
    second=build_mixed_program("my",episodes,[item("yt",1800)],START+timedelta(days=1),first)
    assert second.entries[0].item_id == "yt"
    assert second.entries[1].item_id == "2"


def test_new_series_import_is_not_skipped_when_its_name_sorts_earlier():
    from iptv_manager.scheduling import build_mixed_program
    videos = [item("yt", 1800)]
    old = [("/series/Z/S01E01", item("old", 1200))]
    first = build_mixed_program("my", old, videos, START)
    new = [("/series/A/S01E01", item("new", 1200))]
    second = build_mixed_program("my", old + new, videos, START + timedelta(days=1), first)
    assert second.entries[0].item_id == "new"
    assert not any(entry.item_id == "old" for entry in second.entries)
    partial = build_mixed_program("my", [("/series/Z/1", item("long", 90000))], videos, START)
    resumed = build_mixed_program("my", [("/series/Z/1", item("long", 90000))] + new,
                                  videos, START + timedelta(days=1), partial)
    assert resumed.entries[0].item_id == "long"
    assert any(entry.item_id == "new" for entry in resumed.entries)
