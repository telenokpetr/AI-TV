import json
import sqlite3
from contextlib import contextmanager
from functools import lru_cache
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path

from iptv_manager.domain import CHANNELS, Channel, MediaItem, Program, ScheduleEntry, SourceSpec

SCHEMA = """
CREATE TABLE IF NOT EXISTS access_settings(
    key TEXT PRIMARY KEY, value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS iptv_clients(
    id TEXT PRIMARY KEY, name TEXT NOT NULL, username TEXT NOT NULL UNIQUE,
    password TEXT NOT NULL, channels TEXT NOT NULL, enabled INTEGER NOT NULL,
    created_at TEXT NOT NULL
);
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
CREATE TABLE IF NOT EXISTS media_assets(
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    path TEXT NOT NULL,
    duration REAL NOT NULL,
    origin TEXT NOT NULL,
    source_url TEXT UNIQUE,
    has_audio INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS channel_media(
    channel TEXT NOT NULL REFERENCES channels(key),
    id TEXT NOT NULL REFERENCES media_assets(id),
    status TEXT NOT NULL,
    position INTEGER NOT NULL,
    PRIMARY KEY(channel, id)
);
CREATE TABLE IF NOT EXISTS programs(
    channel TEXT NOT NULL,
    start_at TEXT NOT NULL,
    payload TEXT NOT NULL,
    PRIMARY KEY(channel, start_at)
);
CREATE TABLE IF NOT EXISTS series_media(
    channel TEXT NOT NULL, id TEXT NOT NULL REFERENCES media_assets(id),
    original_path TEXT NOT NULL, PRIMARY KEY(channel,id)
);
CREATE TABLE IF NOT EXISTS release_topics(
    id INTEGER PRIMARY KEY, title TEXT NOT NULL, kind TEXT NOT NULL, published TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS relax_topics(
    topic INTEGER PRIMARY KEY REFERENCES release_topics(id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS release_picks(
    channel TEXT NOT NULL REFERENCES channels(key), topic INTEGER NOT NULL REFERENCES release_topics(id),
    media_id TEXT REFERENCES media_assets(id), PRIMARY KEY(channel,topic)
);
CREATE TABLE IF NOT EXISTS download_jobs(
    id TEXT PRIMARY KEY, channel TEXT NOT NULL, provider TEXT NOT NULL,
    title TEXT NOT NULL, state TEXT NOT NULL, downloaded INTEGER NOT NULL DEFAULT 0,
    total INTEGER, speed REAL, eta REAL, error TEXT,
    updated TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS events(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT NOT NULL,
    channel TEXT,
    kind TEXT NOT NULL,
    message TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS curation_policies(channel TEXT PRIMARY KEY, payload TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS curation_candidates(
    channel TEXT NOT NULL, id TEXT NOT NULL, source_group TEXT NOT NULL,
    payload TEXT NOT NULL, active INTEGER NOT NULL DEFAULT 1,
    excluded INTEGER NOT NULL DEFAULT 0, updated TEXT NOT NULL,
    PRIMARY KEY(channel,id)
);
CREATE TABLE IF NOT EXISTS curation_links(
    channel TEXT NOT NULL, candidate TEXT NOT NULL, media_id TEXT NOT NULL REFERENCES media_assets(id),
    PRIMARY KEY(channel,candidate,media_id)
);
CREATE TABLE IF NOT EXISTS curation_status(key TEXT PRIMARY KEY, payload TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS curation_files(
    id TEXT PRIMARY KEY REFERENCES media_assets(id), size INTEGER NOT NULL, modified INTEGER NOT NULL
);
"""


class Repository:
    def __init__(self, path: Path):
        self.path = path

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.path, timeout=15)
        db.execute("PRAGMA foreign_keys=ON")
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
            db.execute("BEGIN IMMEDIATE")
            db.executemany(
                "INSERT OR IGNORE INTO channels VALUES (?, ?, ?)",
                CHANNELS,
            )

            columns = {row["name"] for row in db.execute("PRAGMA table_info(channel_media)")}
            if "recommendation_rank" not in columns:
                db.execute("ALTER TABLE channel_media ADD COLUMN recommendation_rank INTEGER")

            if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='media'").fetchone():
                db.execute("""INSERT INTO media_assets
                    SELECT id,title,path,duration,origin,source_url,has_audio FROM media""")
                db.execute("""INSERT INTO channel_media(channel,id,status,position)
                    SELECT channel,id,status,position FROM media""")
                db.execute("DROP TABLE media")

    def list_channels(self) -> list[Channel]:
        with self.connect() as db:
            return [
                Channel(**dict(row))
                for row in db.execute("SELECT * FROM channels ORDER BY number")
            ]

    def curation_policy(self, channel):
        with self.connect() as db:
            row = db.execute("SELECT payload FROM curation_policies WHERE channel=?", (channel,)).fetchone()
            return json.loads(row[0]) if row else {}

    def save_curation_policy(self, channel, policy):
        with self.connect() as db:
            db.execute("INSERT INTO curation_policies VALUES (?,?) ON CONFLICT(channel) DO UPDATE SET payload=excluded.payload",
                       (channel, json.dumps(policy)))

    def replace_candidates(self, channel, group, items):
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("UPDATE curation_candidates SET active=0 WHERE channel=? AND source_group=?", (channel, group))
            db.executemany("""INSERT INTO curation_candidates(channel,id,source_group,payload,updated)
                VALUES (?,?,?,?,?) ON CONFLICT(channel,id) DO UPDATE SET source_group=excluded.source_group,
                payload=excluded.payload,updated=excluded.updated,active=1""",
                [(channel, item["id"], group, json.dumps(item, ensure_ascii=False), datetime.now(timezone.utc).isoformat())
                 for item in items])

    def list_candidates(self, channel):
        with self.connect() as db:
            rows = db.execute("""SELECT c.*,count(l.media_id) AS files FROM curation_candidates c
                LEFT JOIN curation_links l ON l.channel=c.channel AND l.candidate=c.id
                WHERE c.channel=? GROUP BY c.channel,c.id HAVING c.active=1 OR count(l.media_id)>0""", (channel,))
            return [json.loads(r["payload"]) | {"active": bool(r["active"]), "excluded": bool(r["excluded"]),
                                               "files": r["files"], "updated": r["updated"]} for r in rows]

    def exclude_candidate(self, channel, candidate, excluded):
        with self.connect() as db:
            updated = db.execute("UPDATE curation_candidates SET excluded=? WHERE channel=? AND id=?",
                                 (int(excluded), channel, candidate))
            if not updated.rowcount:
                raise KeyError(candidate)
            changed = db.execute("""UPDATE channel_media SET status=? WHERE channel=? AND id IN
                (SELECT media_id FROM curation_links WHERE channel=? AND candidate=?)""",
                ("excluded" if excluded else "ready", channel, channel, candidate))
            if changed.rowcount:
                db.execute("""INSERT INTO curation_status VALUES ('pending_prepare','true')
                    ON CONFLICT(key) DO UPDATE SET payload='true'""")

    def admit_curated_media(self, item, candidate, *, automatic=False):
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT payload,excluded FROM curation_candidates WHERE channel=? AND id=?",
                             (item.channel, candidate)).fetchone()
            if not row:
                raise KeyError(candidate)
            if row["excluded"]:
                raise ValueError("Материал исключён из подбора")
            policy = db.execute("SELECT payload FROM curation_policies WHERE channel=?", (item.channel,)).fetchone()
            if automatic and policy and not json.loads(policy[0]).get("enabled", True):
                return False
            self._save_asset(db, item)
            self._enqueue(db, item.channel, item.id, "ready")
            updated = db.execute("INSERT OR IGNORE INTO curation_links VALUES (?,?,?)", (item.channel, candidate, item.id))
            if json.loads(row["payload"])["kind"] in {"series", "show"}:
                db.execute("INSERT OR IGNORE INTO series_media VALUES (?,?,?)", (item.channel, item.id, str(item.path)))
            status = db.execute("SELECT status FROM channel_media WHERE channel=? AND id=?", (item.channel, item.id)).fetchone()[0]
            if updated.rowcount and status == "ready":
                db.execute("""INSERT INTO curation_status VALUES ('pending_prepare','true')
                    ON CONFLICT(key) DO UPDATE SET payload='true'""")
            return bool(updated.rowcount)

    def curated_media(self, channel):
        with self.connect() as db:
            return {r["media_id"]: r["kind"] for r in db.execute("""SELECT l.media_id,
                json_extract(c.payload,'$.kind') AS kind FROM curation_links l JOIN curation_candidates c
                ON c.channel=l.channel AND c.id=l.candidate WHERE l.channel=? AND c.excluded=0""", (channel,))}

    def candidate_links(self, channel):
        with self.connect() as db:
            return {(r[0], r[1]) for r in db.execute("SELECT candidate,media_id FROM curation_links WHERE channel=?", (channel,))}

    def media_asset(self, item_id, channel):
        with self.connect() as db:
            row = db.execute("SELECT *,? AS channel,'ready' AS status,0 AS position FROM media_assets WHERE id=?",
                             (channel, item_id)).fetchone()
            return self._media(row) if row else None

    def curation_state(self, key):
        with self.connect() as db:
            row = db.execute("SELECT payload FROM curation_status WHERE key=?", (key,)).fetchone()
            return json.loads(row[0]) if row else None

    def save_curation_state(self, key, value):
        with self.connect() as db:
            db.execute("INSERT INTO curation_status VALUES (?,?) ON CONFLICT(key) DO UPDATE SET payload=excluded.payload",
                       (key, json.dumps(value, ensure_ascii=False)))

    def library_fingerprints(self):
        with self.connect() as db:
            return {r["id"]: (r["size"], r["modified"]) for r in db.execute("SELECT * FROM curation_files")}

    def save_library_asset(self, item, size, modified):
        with self.connect() as db:
            self._save_asset(db, item)
            db.execute("INSERT INTO curation_files VALUES (?,?,?) ON CONFLICT(id) DO UPDATE SET size=excluded.size,modified=excluded.modified",
                       (item.id, size, modified))
            if db.execute("SELECT 1 FROM curation_links WHERE media_id=?", (item.id,)).fetchone():
                db.execute("""INSERT INTO curation_status VALUES ('pending_prepare','true')
                    ON CONFLICT(key) DO UPDATE SET payload='true'""")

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

    def upsert_media(self, item: MediaItem, *, recommended=False):
        with self.connect() as db:
            self._save_asset(db, item)
            self._enqueue(db, item.channel, item.id, item.status, item.position, recommended=recommended)

    @staticmethod
    def _save_asset(db, item):
        db.execute(
            """INSERT INTO media_assets VALUES (?,?,?,?,?,?,?)
                ON CONFLICT(id) DO UPDATE SET title=excluded.title, path=excluded.path,
                    duration=excluded.duration, has_audio=excluded.has_audio""",
            (item.id, item.title, str(item.path), item.duration, item.origin,
             item.source_url, int(item.has_audio)),
        )

    @staticmethod
    def _enqueue(db, channel, item_id, status, position=0, *, recommended=False):
        db.execute(
            """INSERT INTO channel_media(channel,id,status,position,recommendation_rank)
               SELECT ?,?,?,max(?,coalesce(max(position)+1,0)),? FROM channel_media WHERE channel=?
               ON CONFLICT(channel,id) DO UPDATE SET
                 status=CASE WHEN channel_media.status='error' THEN excluded.status ELSE channel_media.status END,
                 recommendation_rank=CASE WHEN excluded.recommendation_rank IS NULL THEN NULL
                                          ELSE channel_media.recommendation_rank END""",
            (channel, item_id, status, position, -1 if recommended else None, channel),
        )

    def attach_media(self, channel: str, item_id: str, *, recommended=False) -> str:
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            if not db.execute("SELECT 1 FROM media_assets WHERE id=?", (item_id,)).fetchone():
                raise KeyError(item_id)
            self._enqueue(db, channel, item_id, "ready", recommended=recommended)
            return db.execute("SELECT status FROM channel_media WHERE channel=? AND id=?",
                              (channel, item_id)).fetchone()["status"]

    def media_by_source_url(self, url: str) -> MediaItem | None:
        with self.connect() as db:
            row = db.execute(
                """SELECT * FROM media_assets JOIN channel_media USING(id) WHERE source_url=?
                   ORDER BY status='error', status='ready' DESC LIMIT 1""", (url,)
            ).fetchone()
            return self._media(row) if row else None

    def refresh_recommendation_ranks(self, channel: str, ids: list[str]):
        # NULL denotes ordinary queue membership. -1 parks a cached recommendation.
        with self.connect() as db:
            db.execute("UPDATE channel_media SET recommendation_rank=-1 WHERE channel=? AND recommendation_rank>=0", (channel,))
            db.executemany("UPDATE channel_media SET recommendation_rank=? WHERE channel=? AND id=? AND recommendation_rank IS NOT NULL",
                           [(rank, channel, item_id) for rank, item_id in enumerate(dict.fromkeys(ids))])

    def list_ready_media(self, channel: str, include_excluded: bool = False) -> list[MediaItem]:
        with self.connect() as db:
            rows = db.execute(
                """SELECT * FROM media_assets JOIN channel_media USING(id) WHERE channel=?
                   AND ((status='ready' AND coalesce(recommendation_rank,0)>=0) OR (? AND status='excluded')) ORDER BY position,id""",
                (channel, include_excluded),
            )
            return [self._media(row) for row in rows]

    def reorder_media(self, channel: str, item_ids: list[str]):
        with self.connect() as db:
            db.executemany(
                "UPDATE channel_media SET position=? WHERE channel=? AND id=?",
                [(index, channel, item_id) for index, item_id in enumerate(item_ids)],
            )

    def set_media_status(self, item_id: str, status: str, channel: str | None = None):
        if status not in {"ready", "excluded", "error"}:
            raise ValueError("invalid media status")
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            if channel is None:
                rows = db.execute("SELECT channel FROM channel_media WHERE id=?", (item_id,)).fetchall()
                if not rows:
                    raise KeyError(item_id)
                if len(rows) > 1:
                    raise ValueError("Specify the channel for a shared video")
                channel = rows[0]["channel"]
            updated = db.execute("UPDATE channel_media SET status=? WHERE channel=? AND id=?",
                                 (status, channel, item_id))
            if not updated.rowcount:
                raise KeyError(item_id)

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

    def update_download(self, job_id, channel, provider, title, state,
                        downloaded=0, total=None, speed=None, eta=None, error=None):
        with self.connect() as db:
            db.execute("""INSERT INTO download_jobs VALUES (?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(id) DO UPDATE SET title=excluded.title,state=excluded.state,
                downloaded=excluded.downloaded,total=excluded.total,speed=excluded.speed,
                eta=excluded.eta,error=excluded.error,updated=excluded.updated""",
                (job_id,channel,provider,title,state,downloaded,total,speed,eta,error,
                 datetime.now(timezone.utc).isoformat()))

    def seed_ready_downloads(self):
        with self.connect() as db:
            db.execute("""UPDATE download_jobs SET state='error',speed=NULL,eta=NULL,
                error='Загрузка прервана перезапуском. Повторите ссылку.'
                WHERE provider IN ('youtube','vk') AND state IN ('starting','downloading','processing','checking')""")
            rows = db.execute("""SELECT a.*,c.channel FROM media_assets a JOIN channel_media c USING(id)
                WHERE c.status='ready' AND a.origin IN ('youtube','vk')
                AND NOT EXISTS (SELECT 1 FROM download_jobs d WHERE d.id='video:'||c.channel||':'||a.id AND d.state='ready')""").fetchall()
        for row in rows:
            path = Path(row["path"])
            if path.is_file():
                size = path.stat().st_size
                self.update_download(f"video:{row['channel']}:{row['id']}",row["channel"],row["origin"],
                                     row["title"],"ready",size,size)

    def download_state(self, job_id):
        with self.connect() as db:
            row = db.execute("SELECT state FROM download_jobs WHERE id=?", (job_id,)).fetchone()
            return row[0] if row else None

    def list_downloads(self, channel):
        with self.connect() as db:
            return [dict(row) for row in db.execute(
                "SELECT * FROM download_jobs WHERE channel=? ORDER BY updated DESC LIMIT 100", (channel,))]

    def register_episode(self, channel, item_id, original_path):
        with self.connect() as db:
            db.execute("""INSERT INTO series_media VALUES (?,?,?)
                ON CONFLICT(channel,id) DO UPDATE SET original_path=excluded.original_path""",
                (channel, item_id, str(original_path)))

    def episode_paths(self, channel):
        with self.connect() as db:
            return {row["id"]: row["original_path"] for row in
                    db.execute("SELECT id,original_path FROM series_media WHERE channel=?", (channel,))}

    def releases_for(self, channel):
        with self.connect() as db:
            rows = db.execute("""SELECT t.*, p.topic IS NOT NULL AS picked, p.media_id
                FROM release_topics t LEFT JOIN release_picks p ON t.id=p.topic AND p.channel=?
                WHERE (p.topic IS NOT NULL OR julianday(t.published)>=julianday('now','-7 days'))
                AND (?!='relax' OR p.topic IS NOT NULL OR t.id IN (SELECT topic FROM relax_topics))
                ORDER BY t.published DESC, t.id DESC""", (channel, channel))
            return [dict(row) for row in rows]

    def release_library(self):
        with self.connect() as db:
            return [dict(row) for row in db.execute("SELECT id,title,path FROM media_assets ORDER BY title,id")]

    def pick_release(self, channel, topic, media_id=None):
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            if not db.execute("SELECT 1 FROM release_topics WHERE id=?", (topic,)).fetchone():
                raise KeyError(topic)
            if media_id:
                if not db.execute("SELECT 1 FROM media_assets WHERE id=?", (media_id,)).fetchone():
                    raise KeyError(media_id)
                self._enqueue(db, channel, media_id, "ready")
                if db.execute("SELECT status FROM channel_media WHERE channel=? AND id=?",
                              (channel, media_id)).fetchone()[0] == "excluded":
                    raise ValueError("Сначала верните файл из исключений канала")
            db.execute("""INSERT INTO release_picks VALUES (?,?,?) ON CONFLICT(channel,topic)
                DO UPDATE SET media_id=coalesce(excluded.media_id,release_picks.media_id)""",
                (channel, topic, media_id))

    def remove_pick(self, channel, topic):
        with self.connect() as db:
            db.execute("DELETE FROM release_picks WHERE channel=? AND topic=?", (channel, topic))

    def save_program(self, program: Program):
        payload = json.dumps(
            {
                "channel": program.channel,
                "start_at": program.start_at.isoformat(),
                "series_cursor": program.series_cursor,
                "series_offset": program.series_offset,
                "youtube_remaining": program.youtube_remaining,
                "series_seen": program.series_seen,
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
        return self._decode_program(row["payload"])

    @staticmethod
    @lru_cache(maxsize=6)
    def _decode_program(payload):
        data = json.loads(payload)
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
            data["channel"], datetime.fromisoformat(data["start_at"]), entries,
            data.get("series_cursor"), data.get("series_offset", 0.0), data.get("youtube_remaining", 0.0),
            tuple(data["series_seen"]) if data.get("series_seen") is not None else None
        )

    def record_event(self, channel: str | None, kind: str, message: str):
        with self.connect() as db:
            db.execute(
                "INSERT INTO events(created_at,channel,kind,message) VALUES (?,?,?,?)",
                (datetime.now(timezone.utc).isoformat(), channel, kind, message),
            )
            db.execute("DELETE FROM events WHERE id <= last_insert_rowid() - 10000")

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
