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
