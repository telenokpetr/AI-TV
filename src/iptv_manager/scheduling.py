from dataclasses import replace
from datetime import datetime

from iptv_manager.domain import MediaItem, Program, ScheduleEntry

DAY = 86_400.0


def build_program(
    channel: str, items: list[MediaItem], start_at: datetime
) -> Program:
    if not items:
        raise ValueError("at least one ready media item is required")
    if any(item.duration <= 0 for item in items):
        raise ValueError("media durations must be positive")

    entries: list[ScheduleEntry] = []
    elapsed = 0.0
    index = 0
    while elapsed < DAY:
        media = items[index % len(items)]
        duration = min(media.duration, DAY - elapsed)
        entries.append(
            ScheduleEntry(
                media.id,
                media.title,
                media.path,
                elapsed,
                duration,
                0.0,
            )
        )
        elapsed += duration
        index += 1
    return Program(channel, start_at, tuple(entries))


def locate_entry(program: Program, now: datetime) -> tuple[ScheduleEntry, float]:
    if not program.start_at <= now < program.end_at:
        raise LookupError("time is outside the program")
    offset = (now - program.start_at).total_seconds()
    for entry in program.entries:
        if entry.offset <= offset < entry.end_offset:
            return entry, offset - entry.offset
    raise LookupError("program has no entry at requested time")


def locate_cyclic(program: Program, now: datetime) -> tuple[ScheduleEntry, float]:
    offset = (now - program.start_at).total_seconds() % DAY
    for entry in program.entries:
        if entry.offset <= offset < entry.end_offset:
            return entry, offset - entry.offset
    raise LookupError("program has no entries")


def remaining_entries(program: Program, now: datetime) -> tuple[ScheduleEntry, ...]:
    try:
        current, elapsed = locate_entry(program, now)
    except LookupError:
        current, elapsed = locate_cyclic(program, now)
    index = program.entries.index(current)
    first = replace(
        current,
        duration=current.duration - elapsed,
        source_offset=current.source_offset + elapsed,
    )
    return (first, *program.entries[index + 1 :])


def advance_queue(items: list[MediaItem], program: Program) -> list[MediaItem]:
    if not items:
        return []
    consumed = min(len(program.entries), len(items))
    return items[consumed:] + items[:consumed]
