from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .config import ChannelProfile
from .models import FEEDBACK_LABELS, EvaluationItem

SCHEMA_VERSION = 4

SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    command TEXT NOT NULL,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    status TEXT NOT NULL,
    model TEXT,
    prompt_hash TEXT,
    counts_json TEXT NOT NULL DEFAULT '{}',
    error TEXT
);

CREATE TABLE IF NOT EXISTS candidates (
    channel TEXT NOT NULL,
    candidate_id TEXT NOT NULL,
    source_group TEXT NOT NULL DEFAULT '',
    title TEXT NOT NULL DEFAULT '',
    kind TEXT NOT NULL DEFAULT '',
    payload_json TEXT NOT NULL,
    first_seen_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    active INTEGER NOT NULL DEFAULT 1,
    origin TEXT NOT NULL DEFAULT 'nas',
    PRIMARY KEY (channel, candidate_id)
);

CREATE TABLE IF NOT EXISTS evaluations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id INTEGER NOT NULL,
    channel TEXT NOT NULL,
    candidate_id TEXT NOT NULL,
    model TEXT NOT NULL,
    prompt_hash TEXT NOT NULL,
    score INTEGER,
    confidence TEXT,
    topics_json TEXT NOT NULL DEFAULT '[]',
    reason TEXT,
    flags_json TEXT NOT NULL DEFAULT '[]',
    raw_json TEXT,
    status TEXT NOT NULL CHECK (status IN ('ok', 'error')),
    error TEXT,
    created_at TEXT NOT NULL,
    FOREIGN KEY (run_id) REFERENCES runs(id),
    FOREIGN KEY (channel, candidate_id) REFERENCES candidates(channel, candidate_id)
);

CREATE INDEX IF NOT EXISTS idx_evaluations_lookup
    ON evaluations(channel, candidate_id, model, prompt_hash, status, id);

CREATE TABLE IF NOT EXISTS feedback (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    channel TEXT NOT NULL,
    candidate_id TEXT NOT NULL,
    label TEXT NOT NULL CHECK (label IN ('like', 'dislike', 'skip')),
    note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    FOREIGN KEY (channel, candidate_id) REFERENCES candidates(channel, candidate_id)
);

CREATE TABLE IF NOT EXISTS enrichment (
    channel TEXT NOT NULL,
    candidate_id TEXT NOT NULL,
    provider TEXT NOT NULL DEFAULT 'kinopoisk',
    status TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    fetched_at TEXT NOT NULL,
    PRIMARY KEY (channel, candidate_id, provider),
    FOREIGN KEY (channel, candidate_id) REFERENCES candidates(channel, candidate_id)
);

CREATE TABLE IF NOT EXISTS channel_profiles (
    channel TEXT PRIMARY KEY,
    profile_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
"""


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class StoreError(RuntimeError):
    pass


class Store:
    def __init__(self, path: str | Path):
        self.path_text = str(path)
        self._memory = self.path_text == ":memory:"
        if self._memory:
            self.path: Path | None = None
            filename = ":memory:"
        else:
            self.path = Path(path).expanduser()
            self.path.parent.mkdir(parents=True, exist_ok=True)
            filename = str(self.path)
        self._conn = sqlite3.connect(filename)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA foreign_keys = ON")
        if not self._memory:
            self._conn.execute("PRAGMA journal_mode = WAL")
        self._migrate()

    def _migrate(self) -> None:
        version = int(self._conn.execute("PRAGMA user_version").fetchone()[0])
        if version > SCHEMA_VERSION:
            raise StoreError(
                f"Версия БД {version} не поддерживается (ожидается {SCHEMA_VERSION})"
            )
        self._conn.executescript(SCHEMA)
        columns = {
            row[1] for row in self._conn.execute("PRAGMA table_info(candidates)")
        }
        if "origin" not in columns:
            self._conn.execute(
                "ALTER TABLE candidates ADD COLUMN origin TEXT NOT NULL DEFAULT 'nas'"
            )
        self._conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
        self._conn.commit()

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> "Store":
        return self

    def __exit__(self, *_args: Any) -> None:
        self.close()

    @staticmethod
    def _candidate_dict(row: sqlite3.Row) -> dict[str, Any]:
        data = dict(row)
        data["payload"] = json.loads(data.pop("payload_json"))
        data["active"] = bool(data["active"])
        return data

    @staticmethod
    def _evaluation_dict(row: sqlite3.Row) -> dict[str, Any]:
        data = dict(row)
        data["topics"] = json.loads(data.pop("topics_json") or "[]")
        data["flags"] = json.loads(data.pop("flags_json") or "[]")
        return data

    def upsert_candidates(
        self,
        channel: str,
        items: list[dict[str, Any]],
        seen_at: str | None = None,
        *,
        origin: str = "nas",
        deactivate_missing: bool = True,
    ) -> dict[str, int]:
        seen_at = seen_at or utc_now()
        incoming: dict[str, dict[str, Any]] = {}
        for item in items:
            if not isinstance(item, dict):
                raise StoreError("Элемент каталога NAS должен быть объектом")
            candidate_id = item.get("id")
            if not isinstance(candidate_id, str) or not candidate_id.strip():
                raise StoreError("Элемент каталога NAS без корректного id")
            incoming[candidate_id.strip()] = item

        with self._conn:
            existing = {
                row["candidate_id"]: row
                for row in self._conn.execute(
                    "SELECT candidate_id, payload_json, active, origin FROM candidates WHERE channel=?",
                    (channel,),
                )
            }
            counts = {"received": len(incoming), "new": 0, "changed": 0, "unchanged": 0, "inactive": 0}
            for candidate_id, item in incoming.items():
                payload_json = json.dumps(
                    item, ensure_ascii=False, sort_keys=True, separators=(",", ":")
                )
                title = str(item.get("title") or "").strip()
                kind = str(item.get("kind") or "").strip()
                source_group = str(
                    item.get("source_group") or kind or "curation"
                ).strip()
                is_active = 1 if (
                    item.get("active", True) and not item.get("excluded", False)
                ) else 0
                old = existing.get(candidate_id)
                new_origin = (
                    "nas"
                    if origin == "nas"
                    or (old is not None and old["origin"] == "nas")
                    else origin
                )
                if old is None:
                    self._conn.execute(
                        """INSERT INTO candidates
                        (channel, candidate_id, source_group, title, kind, payload_json,
                         first_seen_at, last_seen_at, active, origin)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                        (
                            channel, candidate_id, source_group, title, kind,
                            payload_json, seen_at, seen_at, is_active, new_origin,
                        ),
                    )
                    counts["new"] += 1
                elif (
                    old["payload_json"] != payload_json
                    or int(old["active"]) != is_active
                    or old["origin"] != new_origin
                ):
                    self._conn.execute(
                        """UPDATE candidates SET source_group=?, title=?, kind=?,
                        payload_json=?, last_seen_at=?, active=?, origin=?
                        WHERE channel=? AND candidate_id=?""",
                        (
                            source_group, title, kind, payload_json, seen_at,
                            is_active, new_origin, channel, candidate_id,
                        ),
                    )
                    counts["changed"] += 1
                else:
                    self._conn.execute(
                        """UPDATE candidates SET last_seen_at=?
                        WHERE channel=? AND candidate_id=?""",
                        (seen_at, channel, candidate_id),
                    )
                    counts["unchanged"] += 1
            missing = {
                candidate_id
                for candidate_id, row in existing.items()
                if row["origin"] == "nas"
            } - set(incoming)
            if deactivate_missing and missing:
                marks = ",".join("?" for _ in missing)
                self._conn.execute(
                    f"""UPDATE candidates SET active=0
                    WHERE channel=? AND origin='nas' AND candidate_id IN ({marks})""",
                    (channel, *sorted(missing)),
                )
                counts["inactive"] = len(missing)
            return counts

    def list_candidates(
        self, channel: str | None = None, *, active_only: bool = True
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        arguments: list[Any] = []
        if channel is not None:
            clauses.append("channel=?")
            arguments.append(channel)
        if active_only:
            clauses.append("active=1")
        where = " WHERE " + " AND ".join(clauses) if clauses else ""
        rows = self._conn.execute(
            f"SELECT * FROM candidates{where} ORDER BY channel, rowid", arguments
        )
        return [self._candidate_dict(row) for row in rows]

    def get_candidate(
        self, channel: str, candidate_id: str
    ) -> dict[str, Any] | None:
        row = self._conn.execute(
            "SELECT * FROM candidates WHERE channel=? AND candidate_id=?",
            (channel, candidate_id),
        ).fetchone()
        return self._candidate_dict(row) if row else None

    def set_candidates_active(
        self, channel: str, candidate_ids: list[str], active: bool
    ) -> int:
        """Show/hide cards without deleting candidates, ratings or history."""
        changed = 0
        with self._conn:
            for candidate_id in dict.fromkeys(candidate_ids):
                cursor = self._conn.execute(
                    "UPDATE candidates SET active=? WHERE channel=? AND candidate_id=?",
                    (1 if active else 0, channel, candidate_id),
                )
                changed += int(cursor.rowcount)
        return changed

    def channels_for_candidate(self, candidate_id: str) -> list[str]:
        return [
            row["channel"]
            for row in self._conn.execute(
                "SELECT DISTINCT channel FROM candidates WHERE candidate_id=? ORDER BY channel",
                (candidate_id,),
            )
        ]

    def successful_candidate_ids(
        self, channel: str, model: str, prompt_hash: str
    ) -> set[str]:
        return {
            row["candidate_id"]
            for row in self._conn.execute(
                """SELECT DISTINCT candidate_id FROM evaluations
                WHERE channel=? AND model=? AND prompt_hash=? AND status='ok'""",
                (channel, model, prompt_hash),
            )
        }

    def latest_successes(
        self, channel: str, model: str, prompt_hash: str
    ) -> dict[str, dict[str, Any]]:
        rows = self._conn.execute(
            """SELECT e.* FROM evaluations e
            JOIN (
                SELECT candidate_id, MAX(id) AS max_id FROM evaluations
                WHERE channel=? AND model=? AND prompt_hash=? AND status='ok'
                GROUP BY candidate_id
            ) latest ON e.id = latest.max_id""",
            (channel, model, prompt_hash),
        )
        return {
            row["candidate_id"]: self._evaluation_dict(row) for row in rows
        }

    def latest_evaluation_any(
        self, channel: str, candidate_id: str
    ) -> dict[str, Any] | None:
        row = self._conn.execute(
            """SELECT * FROM evaluations
            WHERE channel=? AND candidate_id=? ORDER BY id DESC LIMIT 1""",
            (channel, candidate_id),
        ).fetchone()
        return self._evaluation_dict(row) if row else None

    def add_success(
        self,
        *,
        run_id: int,
        channel: str,
        candidate_id: str,
        model: str,
        prompt_hash: str,
        item: EvaluationItem,
        raw_json: str | None,
        created_at: str | None = None,
    ) -> None:
        created_at = created_at or utc_now()
        with self._conn:
            self._conn.execute(
                """INSERT INTO evaluations
                (run_id, channel, candidate_id, model, prompt_hash, score,
                 confidence, topics_json, reason, flags_json, raw_json,
                 status, error, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'ok', NULL, ?)""",
                (
                    run_id, channel, candidate_id, model, prompt_hash,
                    item.score, item.confidence,
                    json.dumps(item.topics, ensure_ascii=False),
                    item.reason,
                    json.dumps(item.flags, ensure_ascii=False),
                    raw_json, created_at,
                ),
            )

    def add_error(
        self,
        *,
        run_id: int,
        channel: str,
        candidate_id: str,
        model: str,
        prompt_hash: str,
        error: str,
        created_at: str | None = None,
    ) -> None:
        created_at = created_at or utc_now()
        with self._conn:
            self._conn.execute(
                """INSERT INTO evaluations
                (run_id, channel, candidate_id, model, prompt_hash, score,
                 confidence, topics_json, reason, flags_json, raw_json,
                 status, error, created_at)
                VALUES (?, ?, ?, ?, ?, NULL, NULL, '[]', NULL, '[]', NULL,
                        'error', ?, ?)""",
                (
                    run_id, channel, candidate_id, model, prompt_hash,
                    error[:1000], created_at,
                ),
            )

    def add_feedback(
        self,
        channel: str,
        candidate_id: str,
        label: str,
        note: str = "",
        created_at: str | None = None,
    ) -> int:
        if label not in FEEDBACK_LABELS:
            raise ValueError("label должен быть like, dislike или skip")
        if self.get_candidate(channel, candidate_id) is None:
            raise KeyError(f"{channel}/{candidate_id}")
        with self._conn:
            cursor = self._conn.execute(
                """INSERT INTO feedback(channel, candidate_id, label, note, created_at)
                VALUES (?, ?, ?, ?, ?)""",
                (channel, candidate_id, label, note.strip()[:1000], created_at or utc_now()),
            )
            return int(cursor.lastrowid)

    def feedback_for_candidate(
        self, channel: str, candidate_id: str
    ) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            """SELECT * FROM feedback WHERE channel=? AND candidate_id=?
            ORDER BY id""",
            (channel, candidate_id),
        )
        return [dict(row) for row in rows]

    def latest_feedback_map(self, channel: str) -> dict[str, dict[str, Any]]:
        """Latest feedback per candidate; a re-rating replaces the visible state."""
        rows = self._conn.execute(
            """SELECT f.* FROM feedback f
            JOIN (
                SELECT candidate_id, MAX(id) AS max_id FROM feedback
                WHERE channel=? GROUP BY candidate_id
            ) latest ON f.id = latest.max_id""",
            (channel,),
        )
        return {row["candidate_id"]: dict(row) for row in rows}

    def set_feedback(
        self,
        channel: str,
        candidate_id: str,
        label: str,
        note: str = "",
        created_at: str | None = None,
    ) -> None:
        """Set the current panel rating, preserving a single latest row per candidate."""
        if label not in FEEDBACK_LABELS:
            raise ValueError("label должен быть like, dislike или skip")
        if self.get_candidate(channel, candidate_id) is None:
            raise KeyError(f"{channel}/{candidate_id}")
        row = self._conn.execute(
            """SELECT id FROM feedback WHERE channel=? AND candidate_id=?
            ORDER BY id DESC LIMIT 1""",
            (channel, candidate_id),
        ).fetchone()
        stamp = created_at or utc_now()
        clean_note = note.strip()[:1000]
        with self._conn:
            if row is None:
                self._conn.execute(
                    """INSERT INTO feedback(channel, candidate_id, label, note, created_at)
                    VALUES (?, ?, ?, ?, ?)""",
                    (channel, candidate_id, label, clean_note, stamp),
                )
            else:
                self._conn.execute(
                    "UPDATE feedback SET label=?, note=?, created_at=? WHERE id=?",
                    (label, clean_note, stamp, row["id"]),
                )

    def clear_feedback(self, channel: str, candidate_id: str) -> int:
        if self.get_candidate(channel, candidate_id) is None:
            raise KeyError(f"{channel}/{candidate_id}")
        with self._conn:
            cursor = self._conn.execute(
                "DELETE FROM feedback WHERE channel=? AND candidate_id=?",
                (channel, candidate_id),
            )
            return int(cursor.rowcount)

    def save_enrichment(
        self,
        channel: str,
        candidate_id: str,
        provider: str,
        status: str,
        payload: dict[str, Any],
        fetched_at: str | None = None,
    ) -> None:
        if self.get_candidate(channel, candidate_id) is None:
            raise KeyError(f"{channel}/{candidate_id}")
        with self._conn:
            self._conn.execute(
                """INSERT INTO enrichment
                (channel, candidate_id, provider, status, payload_json, fetched_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(channel, candidate_id, provider) DO UPDATE SET
                    status=excluded.status,
                    payload_json=excluded.payload_json,
                    fetched_at=excluded.fetched_at""",
                (
                    channel,
                    candidate_id,
                    provider,
                    status,
                    json.dumps(payload, ensure_ascii=False, sort_keys=True),
                    fetched_at or utc_now(),
                ),
            )

    def get_enrichment(
        self, channel: str, candidate_id: str, provider: str = "kinopoisk"
    ) -> dict[str, Any] | None:
        row = self._conn.execute(
            """SELECT * FROM enrichment
            WHERE channel=? AND candidate_id=? AND provider=?""",
            (channel, candidate_id, provider),
        ).fetchone()
        if not row:
            return None
        data = dict(row)
        data["payload"] = json.loads(data.pop("payload_json"))
        return data

    def enrichments(
        self, channel: str, provider: str = "kinopoisk"
    ) -> dict[str, dict[str, Any]]:
        rows = self._conn.execute(
            """SELECT candidate_id, status, payload_json FROM enrichment
            WHERE channel=? AND provider=?""",
            (channel, provider),
        )
        return {
            row["candidate_id"]: json.loads(row["payload_json"]) for row in rows
        }

    def save_channel_profile(
        self,
        channel: str,
        profile: ChannelProfile | dict[str, Any],
        *,
        created_at: str | None = None,
    ) -> None:
        """Persist a full channel profile (dashboard override or custom channel)."""
        key = str(channel or "").strip()
        if not key or "/" in key or len(key) > 100:
            raise ValueError("Некорректный ключ канала")
        document = (
            profile.model_dump(mode="json")
            if isinstance(profile, ChannelProfile)
            else ChannelProfile.model_validate(profile).model_dump(mode="json")
        )
        stamp = created_at or utc_now()
        payload = json.dumps(document, ensure_ascii=False, sort_keys=True)
        with self._conn:
            self._conn.execute(
                """INSERT INTO channel_profiles
                (channel, profile_json, created_at, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(channel) DO UPDATE SET
                    profile_json=excluded.profile_json,
                    updated_at=excluded.updated_at""",
                (key, payload, stamp, stamp),
            )

    def get_channel_profile(self, channel: str) -> dict[str, Any] | None:
        row = self._conn.execute(
            "SELECT * FROM channel_profiles WHERE channel=?", (channel,)
        ).fetchone()
        if not row:
            return None
        data = dict(row)
        data["profile"] = json.loads(data.pop("profile_json"))
        return data

    def list_channel_profiles(self) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            "SELECT * FROM channel_profiles ORDER BY created_at, channel"
        )
        result: list[dict[str, Any]] = []
        for row in rows:
            data = dict(row)
            data["profile"] = json.loads(data.pop("profile_json"))
            result.append(data)
        return result

    def start_run(
        self,
        command: str,
        *,
        started_at: str | None = None,
        model: str | None = None,
        prompt_hash: str | None = None,
    ) -> int:
        with self._conn:
            cursor = self._conn.execute(
                """INSERT INTO runs(command, started_at, status, model, prompt_hash)
                VALUES (?, ?, 'running', ?, ?)""",
                (command, started_at or utc_now(), model, prompt_hash),
            )
            return int(cursor.lastrowid)

    def finish_run(
        self,
        run_id: int,
        status: str,
        counts: dict[str, Any] | None = None,
        error: str | None = None,
        finished_at: str | None = None,
    ) -> None:
        with self._conn:
            self._conn.execute(
                """UPDATE runs SET finished_at=?, status=?, counts_json=?, error=?
                WHERE id=?""",
                (
                    finished_at or utc_now(),
                    status,
                    json.dumps(counts or {}, ensure_ascii=False),
                    error[:2000] if error else None,
                    run_id,
                ),
            )
