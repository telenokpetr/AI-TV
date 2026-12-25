from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Literal

CHANNELS = (("my", "My", 1), ("kids", "Kids", 2), ("relax", "Relax", 3))
CHANNEL_NAMES = {key: name for key, name, _ in CHANNELS}

Origin = Literal["youtube", "vk", "local"]
SourceKind = Literal[
    "youtube_video",
    "youtube_playlist",
    "youtube_channel",
    "youtube_recommendations",
    "vk_video",
    "vk_community",
    "local",
    "local_series",
]


@dataclass(frozen=True)
class Channel:
    key: str
    name: str
    number: int


@dataclass(frozen=True)
class SourceSpec:
    id: int | None
    channel: str
    kind: SourceKind
    url: str
    enabled: bool = True
    position: int = 0


@dataclass(frozen=True)
class MediaItem:
    id: str
    channel: str
    title: str
    path: Path
    duration: float
    origin: Origin
    source_url: str | None = None
    has_audio: bool = True
    status: str = "ready"
    position: int = 0


@dataclass(frozen=True)
class ScheduleEntry:
    item_id: str
    title: str
    path: Path
    offset: float
    duration: float
    source_offset: float = 0.0

    @property
    def end_offset(self) -> float:
        return self.offset + self.duration


@dataclass(frozen=True)
class Program:
    channel: str
    start_at: datetime
    entries: tuple[ScheduleEntry, ...]
    series_cursor: str | None = None
    series_offset: float = 0.0
    youtube_remaining: float = 0.0
    series_seen: tuple[str, ...] | None = None

    @property
    def end_at(self) -> datetime:
        return self.start_at + timedelta(seconds=86_400)
