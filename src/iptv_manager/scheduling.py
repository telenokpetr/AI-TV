import re
from dataclasses import replace
from datetime import datetime, timedelta

from iptv_manager.domain import MediaItem, Program, ScheduleEntry

DAY = 86_400.0


def next_program_start(now: datetime) -> datetime:
    target = now.replace(hour=6, minute=0, second=0, microsecond=0)
    return target if target > now else target + timedelta(days=1)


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


def episode_order(path: str):
    """S01E2 sorts before S01E10. Folder names determine the series order."""
    return tuple((1, int(part)) if part.isdigit() else (0, part.casefold())
                 for part in re.split(r"(\d+)", path))


def build_mixed_program(channel, episodes, videos, start_at, previous=None, *, feature_ids=None):
    """Episodes are (original path, validated media item) pairs."""
    episodes = sorted(episodes, key=lambda pair: episode_order(pair[0]))
    if any(item.duration <= 0 for _, item in episodes) or any(v.duration <= 0 for v in videos):
        raise ValueError("media durations must be positive")
    cursor = previous.series_cursor if previous else None
    source_offset = previous.series_offset if previous else 0.0
    cursor_offset = source_offset
    block_remaining = previous.youtube_remaining if previous else 0.0
    seen = set((previous.series_seen or ()) if previous else ())
    if cursor and previous and previous.series_seen is None:
        # Migrate programs saved before the completed-episode list was introduced.
        seen.update(path for path, _ in episodes if episode_order(path) < episode_order(cursor))
    for path, item in episodes:
        if path == cursor and source_offset >= item.duration:
            seen.add(path)
    episodes = [(path, item) for path, item in episodes if path not in seen]
    if cursor and any(path == cursor for path, _ in episodes):
        episodes.sort(key=lambda pair: (pair[0] != cursor, episode_order(pair[0])))
    else:
        source_offset = 0.0
    episode_index = 0

    entries = []
    elapsed = 0.0
    video_index = 0
    video_offset = 0.0
    while elapsed < DAY:
        play_episode = episode_index < len(episodes) and (block_remaining <= 0 or not videos)
        if play_episode:
            path, item = episodes[episode_index]
            available = item.duration - source_offset
            duration = min(available, DAY - elapsed)
            entries.append(ScheduleEntry(item.id, item.title, item.path, elapsed, duration, source_offset))
            elapsed += duration
            cursor = path
            source_offset += duration
            cursor_offset = source_offset
            if duration >= available:
                seen.add(path)
                episode_index += 1
                block_remaining = 1800.0
                # Save the completed episode offset until another episode starts.
                if elapsed < DAY and episode_index < len(episodes):
                    source_offset = 0.0
        else:
            if not videos:
                raise ValueError("Добавьте ролики YouTube для заполнения суток после серий")
            item = videos[video_index % len(videos)]
            available = item.duration - video_offset
            block_limit = block_remaining if episode_index < len(episodes) else DAY
            if item.id in (feature_ids or ()):
                block_limit = available
            duration = min(available, block_limit, DAY - elapsed)
            entries.append(ScheduleEntry(item.id, item.title, item.path, elapsed, duration, video_offset))
            elapsed += duration
            block_remaining = max(0.0, block_remaining - duration)
            video_offset += duration
            if duration >= available:
                video_index += 1
                video_offset = 0.0
    return Program(channel, start_at, tuple(entries), cursor, cursor_offset, block_remaining,
                   tuple(sorted(seen, key=episode_order)))
