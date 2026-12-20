import json
import sqlite3
from contextlib import contextmanager
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path

from iptv_manager.domain import Channel, MediaItem, Program, ScheduleEntry, SourceSpec

SCHEMA = """
CREATE TABLE IF NOT EXISTS channels(
    key TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    number INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS sources(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    channel TEXT NOT NULL,
    kind TEXT NOT NULL,
    url TEXT NOT NULL,
    enabled INTEGER NOT NULL,
    position INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS media(
    id TEXT PRIMARY KEY,
    channel TEXT NOT NULL,
    title TEXT NOT NULL,
    path TEXT NOT NULL,
    duration REAL NOT NULL,
    origin TEXT NOT NULL,
    source_url TEXT UNIQUE,
    has_audio INTEGER NOT NULL,
    status TEXT NOT NULL,
    position INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS programs(
    channel TEXT NOT NULL,
    start_at TEXT NOT NULL,
    payload TEXT NOT NULL,
    PRIMARY KEY(channel, start_at)
);
CREATE TABLE IF NOT EXISTS events(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT NOT NULL,
    channel TEXT,
    kind TEXT NOT NULL,
    message TEXT NOT NULL
);
"""


class Repository:
    def __init__(self, path: Path):
        self.path = path

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.path)
        db.row_factory = sqlite3.Row
        try:
            yield db
            db.commit()
        finally:
            db.close()

    def init_schema(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            db.executescript(SCHEMA)
            db.executemany(
                "INSERT OR IGNORE INTO channels VALUES (?, ?, ?)",
                [("my", "My", 1), ("kids", "Kids", 2), ("relax", "Relax", 3)],
            )

    def list_channels(self) -> list[Channel]:
        with self.connect() as db:
            return [
                Channel(**dict(row))
                for row in db.execute("SELECT * FROM channels ORDER BY number")
            ]

    def add_source(self, source: SourceSpec) -> int:
        with self.connect() as db:
            cursor = db.execute(
                "INSERT INTO sources(channel,kind,url,enabled,position) VALUES (?,?,?,?,?)",
                (
                    source.channel,
                    source.kind,
                    source.url,
                    int(source.enabled),
                    source.position,
                ),
            )
            return int(cursor.lastrowid)

    def list_sources(
        self, channel: str, enabled_only: bool = True
    ) -> list[SourceSpec]:
        with self.connect() as db:
            query = "SELECT * FROM sources WHERE channel=?"
            if enabled_only:
                query += " AND enabled=1"
            query += " ORDER BY position,id"
            rows = db.execute(query, (channel,))
            return [
                SourceSpec(
                    row["id"],
                    row["channel"],
                    row["kind"],
                    row["url"],
                    bool(row["enabled"]),
                    row["position"],
                )
                for row in rows
            ]

    def set_source_enabled(self, source_id: int, enabled: bool):
        with self.connect() as db:
            db.execute(
                "UPDATE sources SET enabled=? WHERE id=?", (int(enabled), source_id)
            )

    def delete_source(self, source_id: int):
        with self.connect() as db:
            db.execute("DELETE FROM sources WHERE id=?", (source_id,))

    def upsert_media(self, item: MediaItem):
        with self.connect() as db:
            db.execute(
                """INSERT INTO media VALUES (?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(id) DO UPDATE SET
                    title=excluded.title,
                    path=excluded.path,
                    duration=excluded.duration,
                    has_audio=excluded.has_audio,
                    status=excluded.status
                """,
                (
                    item.id,
                    item.channel,
                    item.title,
                    str(item.path),
                    item.duration,
                    item.origin,
                    item.source_url,
                    int(item.has_audio),
                    item.status,
                    item.position,
                ),
            )

    def media_by_source_url(self, url: str) -> MediaItem | None:
        with self.connect() as db:
            row = db.execute(
                "SELECT * FROM media WHERE source_url=?", (url,)
            ).fetchone()
            return self._media(row) if row else None

    def list_ready_media(self, channel: str) -> list[MediaItem]:
        with self.connect() as db:
            rows = db.execute(
                "SELECT * FROM media WHERE channel=? AND status='ready' ORDER BY position,id",
                (channel,),
            )
            return [self._media(row) for row in rows]

    def reorder_media(self, channel: str, item_ids: list[str]):
        with self.connect() as db:
            db.executemany(
                "UPDATE media SET position=? WHERE channel=? AND id=?",
                [(index, channel, item_id) for index, item_id in enumerate(item_ids)],
            )

    def set_media_status(self, item_id: str, status: str):
        if status not in {"ready", "excluded", "error"}:
            raise ValueError("invalid media status")
        with self.connect() as db:
            db.execute("UPDATE media SET status=? WHERE id=?", (status, item_id))

    @staticmethod
    def _media(row: sqlite3.Row) -> MediaItem:
        return MediaItem(
            row["id"],
            row["channel"],
            row["title"],
            Path(row["path"]),
            row["duration"],
            row["origin"],
            row["source_url"],
            bool(row["has_audio"]),
            row["status"],
            row["position"],
        )

    def save_program(self, program: Program):
        payload = json.dumps(
            {
                "channel": program.channel,
                "start_at": program.start_at.isoformat(),
                "entries": [
                    {**asdict(entry), "path": str(entry.path)}
                    for entry in program.entries
                ],
            },
            ensure_ascii=False,
        )
        with self.connect() as db:
            db.execute(
                "INSERT OR REPLACE INTO programs VALUES (?,?,?)",
                (program.channel, program.start_at.isoformat(), payload),
            )

    def latest_program(self, channel: str, now: datetime) -> Program | None:
        with self.connect() as db:
            row = db.execute(
                "SELECT payload FROM programs WHERE channel=? AND start_at<=? "
                "ORDER BY start_at DESC LIMIT 1",
                (channel, now.isoformat()),
            ).fetchone()
        if not row:
            return None
        data = json.loads(row["payload"])
        entries = tuple(
            ScheduleEntry(
                entry["item_id"],
                entry["title"],
                Path(entry["path"]),
                entry["offset"],
                entry["duration"],
                entry["source_offset"],
            )
            for entry in data["entries"]
        )
        return Program(
            data["channel"], datetime.fromisoformat(data["start_at"]), entries
        )

    def record_event(self, channel: str | None, kind: str, message: str):
        with self.connect() as db:
            db.execute(
                "INSERT INTO events(created_at,channel,kind,message) VALUES (?,?,?,?)",
                (datetime.now(timezone.utc).isoformat(), channel, kind, message),
            )

    def list_events(
        self, channel: str | None = None, limit: int = 100
    ) -> list[dict]:
        with self.connect() as db:
            if channel:
                rows = db.execute(
                    "SELECT * FROM events WHERE channel=? ORDER BY id DESC LIMIT ?",
                    (channel, limit),
                )
            else:
                rows = db.execute(
                    "SELECT * FROM events ORDER BY id DESC LIMIT ?", (limit,)
                )
            return [dict(row) for row in rows]
