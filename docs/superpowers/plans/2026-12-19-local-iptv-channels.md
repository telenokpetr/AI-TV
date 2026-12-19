# Local IPTV Channels Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build a Docker Compose system with Tvheadend and three supervised 24-hour IPTV channels — My, Kids and Relax — fed by YouTube, VK Video and local media.

**Architecture:** A Python controller owns sources, media validation, SQLite state, schedules, XMLTV, three FFmpeg workers and an internal MPEG-TS HTTP hub. Tvheadend consumes the three hub URLs as an IPTV Automatic Network and exposes the resulting channels and M3U playlist to Android TV clients on the LAN.

**Tech Stack:** Python 3.12, FastAPI, Jinja2, APScheduler 3, yt-dlp, SQLite, asyncio, FFmpeg/ffprobe with Intel QSV, Tvheadend, Docker Compose, pytest.

## Global Constraints

- Channels are exactly `my` / My / 1, `kids` / Kids / 2 and `relax` / Relax / 3.
- Every user program is exactly 86,400 seconds and changes at 06:00 local NAS time.
- Nightly preparation defaults to 01:00; `TZ=Europe/Saratov` initially.
- YouTube individual URLs, playlists and channels, VK Video individual URLs, and read-only local folders are supported.
- Downloaded media is checked with ffprobe and a short real decode before scheduling.
- Three independent FFmpeg processes produce H.264/AAC; QSV is the default, software encoding is an explicit diagnostic fallback.
- A live worker is healthy only while its output progresses; a stalled stream is killed and restarted independently at the wall-clock position.
- Published current programs never change when sources are edited.
- Local originals are read-only and never automatically deleted; cache cleanup is off by default.
- Only LAN access is supported; controller and Tvheadend administration require passwords; no privileged container is allowed.
- Only content the user is entitled to download and rebroadcast may be added.
- All code-changing tasks follow the included red/green test cycle and end with the listed commit.

## File Structure

```text
pyproject.toml
Dockerfile
compose.yaml
.env.example
README.md
src/iptv_manager/
  __init__.py
  config.py
  domain.py
  repository.py
  scheduling.py
  media.py
  sources.py
  preparation.py
  epg.py
  ffmpeg.py
  stream_hub.py
  supervisor.py
  tvheadend.py
  web.py
  templates/base.html
  templates/dashboard.html
  static/app.css
  static/app.js
scripts/
  generate_samples.py
  check_qsv.sh
  smoke_test.py
tests/
  conftest.py
  test_repository.py
  test_scheduling.py
  test_media.py
  test_sources.py
  test_preparation.py
  test_epg.py
  test_ffmpeg.py
  test_stream_hub.py
  test_supervisor.py
  test_tvheadend.py
  test_web.py
  test_smoke.py
docs/superpowers/specs/2026-12-19-local-iptv-channels-design.md
```

---

### Task 1: Project bootstrap, domain types and persistent state

**Files:**
- Create: `pyproject.toml`
- Create: `src/iptv_manager/__init__.py`
- Create: `src/iptv_manager/domain.py`
- Create: `src/iptv_manager/repository.py`
- Test: `tests/conftest.py`
- Test: `tests/test_repository.py`

**Interfaces:**
- Produces: `Channel`, `MediaItem`, `SourceSpec`, `ScheduleEntry`, `Program`, `Repository`.
- `Repository` methods used later: `init_schema()`, `list_channels()`, `upsert_media()`, `list_ready_media()`, `save_program()`, `latest_program()`, source CRUD and queue reordering.

- [ ] **Step 1: Create the installable project and test fixtures**

```toml
# pyproject.toml
[build-system]
requires = ["setuptools>=75"]
build-backend = "setuptools.build_meta"

[project]
name = "local-iptv-manager"
version = "0.1.0"
requires-python = ">=3.12"
dependencies = [
  "fastapi>=0.115,<1",
  "uvicorn[standard]>=0.34,<1",
  "jinja2>=3.1,<4",
  "apscheduler>=3.11,<4",
  "yt-dlp>=2025.1.15",
  "pydantic-settings>=2.7,<3",
  "httpx>=0.28,<1",
]

[project.optional-dependencies]
dev = ["pytest>=8,<10", "pytest-asyncio>=0.25,<1"]

[tool.pytest.ini_options]
pythonpath = ["src"]
testpaths = ["tests"]
asyncio_mode = "auto"

[tool.setuptools.packages.find]
where = ["src"]

[tool.setuptools.package-data]
iptv_manager = ["templates/*.html", "static/*"]
```

```python
# tests/conftest.py
import sqlite3
from pathlib import Path
import pytest
from iptv_manager.repository import Repository

@pytest.fixture
def repo(tmp_path: Path) -> Repository:
    database = Repository(tmp_path / "manager.db")
    database.init_schema()
    return database

@pytest.fixture
def connection(repo: Repository) -> sqlite3.Connection:
    with repo.connect() as db:
        yield db
```

Run: `python -m pip install -e ".[dev]"`  
Expected: package and test dependencies install successfully.

- [ ] **Step 2: Write failing persistence tests**

```python
# tests/test_repository.py
from datetime import datetime, timedelta, timezone
from pathlib import Path
from iptv_manager.domain import MediaItem, Program, ScheduleEntry, SourceSpec


def test_channels_are_seeded(repo):
    assert [(c.key, c.name, c.number) for c in repo.list_channels()] == [
        ("my", "My", 1), ("kids", "Kids", 2), ("relax", "Relax", 3)
    ]


def test_source_and_ready_media_round_trip(repo):
    source = SourceSpec(None, "my", "youtube_video", "https://youtu.be/example", True, 0)
    source_id = repo.add_source(source)
    item = MediaItem("media-1", "my", "Film", Path("/data/cache/film.mp4"), 60.0, "youtube", "https://youtu.be/example")
    repo.upsert_media(item)
    assert repo.media_by_source_url("https://youtu.be/example").id == "media-1"
    assert repo.list_sources("my")[0].id == source_id
    assert repo.list_ready_media("my") == [item]


def test_program_round_trip(repo):
    start = datetime(2026, 12, 20, 6, tzinfo=timezone.utc)
    program = Program("my",start,(ScheduleEntry("media-1","Film",Path("/film.mp4"),0,60),))
    repo.save_program(program)
    assert repo.latest_program("my", start + timedelta(hours=1)).entries[0].item_id == "media-1"
```

Run: `python -m pytest tests/test_repository.py -q`  
Expected: FAIL because domain, repository and scheduling modules do not exist.

- [ ] **Step 3: Implement domain types**

```python
# src/iptv_manager/domain.py
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Literal

Origin = Literal["youtube", "vk", "local"]
SourceKind = Literal["youtube_video", "youtube_playlist", "youtube_channel", "vk_video", "local"]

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

    @property
    def end_at(self) -> datetime:
        return self.start_at + timedelta(seconds=86_400)
```

- [ ] **Step 4: Implement SQLite schema and repository methods**

```python
# src/iptv_manager/repository.py
import json
import sqlite3
from contextlib import contextmanager
from dataclasses import asdict
from datetime import datetime
from pathlib import Path
from iptv_manager.domain import Channel, MediaItem, Program, ScheduleEntry, SourceSpec

SCHEMA = """
CREATE TABLE IF NOT EXISTS channels(key TEXT PRIMARY KEY, name TEXT NOT NULL, number INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS sources(
 id INTEGER PRIMARY KEY AUTOINCREMENT, channel TEXT NOT NULL, kind TEXT NOT NULL,
 url TEXT NOT NULL, enabled INTEGER NOT NULL, position INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS media(
 id TEXT PRIMARY KEY, channel TEXT NOT NULL, title TEXT NOT NULL, path TEXT NOT NULL,
 duration REAL NOT NULL, origin TEXT NOT NULL, source_url TEXT UNIQUE,
 has_audio INTEGER NOT NULL, status TEXT NOT NULL, position INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS programs(
 channel TEXT NOT NULL, start_at TEXT NOT NULL, payload TEXT NOT NULL,
 PRIMARY KEY(channel, start_at));
CREATE TABLE IF NOT EXISTS events(
 id INTEGER PRIMARY KEY AUTOINCREMENT, created_at TEXT NOT NULL, channel TEXT,
 kind TEXT NOT NULL, message TEXT NOT NULL);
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
        with self.connect() as db:
            db.executescript(SCHEMA)
            db.executemany("INSERT OR IGNORE INTO channels VALUES (?, ?, ?)", [
                ("my", "My", 1), ("kids", "Kids", 2), ("relax", "Relax", 3)
            ])

    def list_channels(self) -> list[Channel]:
        with self.connect() as db:
            return [Channel(**dict(row)) for row in db.execute("SELECT * FROM channels ORDER BY number")]

    def add_source(self, source: SourceSpec) -> int:
        with self.connect() as db:
            cur = db.execute("INSERT INTO sources(channel,kind,url,enabled,position) VALUES (?,?,?,?,?)",
                (source.channel, source.kind, source.url, int(source.enabled), source.position))
            return int(cur.lastrowid)

    def list_sources(self, channel: str, enabled_only: bool=True) -> list[SourceSpec]:
        with self.connect() as db:
            query = "SELECT * FROM sources WHERE channel=?"
            if enabled_only:
                query += " AND enabled=1"
            query += " ORDER BY position,id"
            rows = db.execute(query,(channel,))
            return [SourceSpec(row["id"], row["channel"], row["kind"], row["url"], bool(row["enabled"]), row["position"]) for row in rows]

    def upsert_media(self, item: MediaItem):
        with self.connect() as db:
            db.execute("""INSERT INTO media VALUES (?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(id) DO UPDATE SET title=excluded.title,path=excluded.path,
                duration=excluded.duration,has_audio=excluded.has_audio,status=excluded.status""",
                (item.id,item.channel,item.title,str(item.path),item.duration,item.origin,
                 item.source_url,int(item.has_audio),item.status,item.position))

    def media_by_source_url(self, url: str) -> MediaItem | None:
        with self.connect() as db:
            row = db.execute("SELECT * FROM media WHERE source_url=?", (url,)).fetchone()
            return self._media(row) if row else None

    def list_ready_media(self, channel: str) -> list[MediaItem]:
        with self.connect() as db:
            rows = db.execute("SELECT * FROM media WHERE channel=? AND status='ready' ORDER BY position,id", (channel,))
            return [self._media(row) for row in rows]

    def reorder_media(self,channel: str,item_ids: list[str]):
        with self.connect() as db:
            db.executemany("UPDATE media SET position=? WHERE channel=? AND id=?",[(index,channel,item_id) for index,item_id in enumerate(item_ids)])

    def set_source_enabled(self,source_id: int,enabled: bool):
        with self.connect() as db:
            db.execute("UPDATE sources SET enabled=? WHERE id=?",(int(enabled),source_id))

    def set_media_status(self,item_id: str,status: str):
        if status not in {"ready","excluded","error"}:
            raise ValueError("invalid media status")
        with self.connect() as db:
            db.execute("UPDATE media SET status=? WHERE id=?",(status,item_id))

    def record_event(self,channel: str|None,kind: str,message: str):
        from datetime import datetime,timezone
        with self.connect() as db:
            db.execute("INSERT INTO events(created_at,channel,kind,message) VALUES (?,?,?,?)",(datetime.now(timezone.utc).isoformat(),channel,kind,message))

    def list_events(self,channel: str|None=None,limit: int=100) -> list[dict]:
        with self.connect() as db:
            if channel:
                rows = db.execute("SELECT * FROM events WHERE channel=? ORDER BY id DESC LIMIT ?",(channel,limit))
            else:
                rows = db.execute("SELECT * FROM events ORDER BY id DESC LIMIT ?",(limit,))
            return [dict(row) for row in rows]

    @staticmethod
    def _media(row: sqlite3.Row) -> MediaItem:
        return MediaItem(row["id"],row["channel"],row["title"],Path(row["path"]),row["duration"],
            row["origin"],row["source_url"],bool(row["has_audio"]),row["status"],row["position"])

    def save_program(self, program: Program):
        payload = json.dumps({"channel": program.channel,"start_at": program.start_at.isoformat(),
            "entries": [{**asdict(e),"path":str(e.path)} for e in program.entries]}, ensure_ascii=False)
        with self.connect() as db:
            db.execute("INSERT OR REPLACE INTO programs VALUES (?,?,?)",(program.channel,program.start_at.isoformat(),payload))

    def latest_program(self, channel: str, now: datetime) -> Program | None:
        with self.connect() as db:
            row = db.execute("SELECT payload FROM programs WHERE channel=? AND start_at<=? ORDER BY start_at DESC LIMIT 1",
                (channel,now.isoformat())).fetchone()
        if not row:
            return None
        data = json.loads(row["payload"])
        entries = tuple(ScheduleEntry(e["item_id"],e["title"],Path(e["path"]),e["offset"],e["duration"],e["source_offset"]) for e in data["entries"])
        return Program(data["channel"],datetime.fromisoformat(data["start_at"]),entries)
```

Run: `python -m pytest tests/test_repository.py -q`  
Expected: all repository tests PASS.

- [ ] **Step 5: Commit the bootstrap**

```bash
git init
git add pyproject.toml src tests
git commit -m "feat: add IPTV domain model and SQLite persistence"
```

---

### Task 2: Exact 24-hour schedule and wall-clock recovery

**Files:**
- Create: `src/iptv_manager/scheduling.py`
- Test: `tests/test_scheduling.py`
- Modify: `tests/test_repository.py`

**Interfaces:**
- Produces: `build_program(channel, items, start_at) -> Program`, `locate_entry(program, now) -> tuple[ScheduleEntry, float]`, `locate_cyclic(program, now)`, `remaining_entries(program, now) -> tuple[ScheduleEntry, ...]`, `advance_queue(items, program) -> list[MediaItem]`.
- A partially played final item counts as consumed; the next queue starts with the following item.

- [ ] **Step 1: Write failing schedule tests**

```python
# tests/test_scheduling.py
from datetime import datetime, timedelta, timezone
from pathlib import Path
import pytest
from iptv_manager.domain import MediaItem
from iptv_manager.scheduling import advance_queue, build_program, locate_cyclic, locate_entry, remaining_entries

START = datetime(2026, 12, 20, 6, tzinfo=timezone.utc)

def item(key: str, seconds: float) -> MediaItem:
    return MediaItem(key,"my",key,Path(f"/{key}.mp4"),seconds,"local")

def test_short_queue_repeats_to_exact_24_hours():
    program = build_program("my",[item("a",30),item("b",60)],START)
    assert sum(e.duration for e in program.entries) == 86_400
    assert program.entries[-1].duration == 30
    assert program.entries[-1].item_id == "a"

def test_long_queue_preserves_unused_items_and_clips_last():
    program = build_program("my",[item("a",80_000),item("b",10_000),item("c",60)],START)
    assert [e.item_id for e in program.entries] == ["a","b"]
    assert program.entries[-1].duration == 6_400
    assert [m.id for m in advance_queue([item("a",80_000),item("b",10_000),item("c",60)],program)] == ["c","a","b"]

def test_locate_and_remaining_resume_inside_item():
    program = build_program("my",[item("a",60)],START)
    now = START + timedelta(seconds=42)
    entry, elapsed = locate_entry(program,now)
    assert (entry.item_id,elapsed) == ("a",42)
    remaining = remaining_entries(program,now)
    assert remaining[0].source_offset == 42
    assert remaining[0].duration == 18
    assert sum(e.duration for e in remaining) == 86_358

def test_cyclic_fallback_uses_previous_program():
    program = build_program("my",[item("a",60)],START)
    entry, elapsed = locate_cyclic(program,START + timedelta(days=2,seconds=10))
    assert (entry.item_id,elapsed) == ("a",10)

def test_empty_media_is_rejected():
    with pytest.raises(ValueError,match="at least one"):
        build_program("my",[],START)
```

Run: `python -m pytest tests/test_scheduling.py -q`  
Expected: FAIL because scheduling functions are absent.

- [ ] **Step 2: Implement pure scheduling functions**

```python
# src/iptv_manager/scheduling.py
from dataclasses import replace
from datetime import datetime
from iptv_manager.domain import MediaItem, Program, ScheduleEntry

DAY = 86_400.0

def build_program(channel: str, items: list[MediaItem], start_at: datetime) -> Program:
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
        entries.append(ScheduleEntry(media.id,media.title,media.path,elapsed,duration,0.0))
        elapsed += duration
        index += 1
    return Program(channel,start_at,tuple(entries))

def locate_entry(program: Program, now: datetime) -> tuple[ScheduleEntry,float]:
    if not program.start_at <= now < program.end_at:
        raise LookupError("time is outside the program")
    offset = (now - program.start_at).total_seconds()
    for entry in program.entries:
        if entry.offset <= offset < entry.end_offset:
            return entry, offset - entry.offset
    raise LookupError("program has no entry at requested time")

def locate_cyclic(program: Program, now: datetime) -> tuple[ScheduleEntry,float]:
    offset = (now - program.start_at).total_seconds() % DAY
    for entry in program.entries:
        if entry.offset <= offset < entry.end_offset:
            return entry, offset - entry.offset
    raise LookupError("program has no entries")

def remaining_entries(program: Program, now: datetime) -> tuple[ScheduleEntry,...]:
    try:
        current, elapsed = locate_entry(program,now)
    except LookupError:
        current, elapsed = locate_cyclic(program,now)
    index = program.entries.index(current)
    first = replace(current,duration=current.duration-elapsed,source_offset=current.source_offset+elapsed)
    return (first,*program.entries[index+1:])

def advance_queue(items: list[MediaItem], program: Program) -> list[MediaItem]:
    if not items:
        return []
    consumed = min(len(program.entries),len(items))
    return items[consumed:] + items[:consumed]
```

Run: `python -m pytest tests/test_scheduling.py tests/test_repository.py -q`  
Expected: all tests PASS.

- [ ] **Step 3: Commit the tested scheduler**

```bash
git add src/iptv_manager/scheduling.py tests/test_scheduling.py tests/test_repository.py
git commit -m "feat: build exact daily schedules with resume support"
```

---

### Task 3: Media probing, initial decode validation and local scanning

**Files:**
- Create: `src/iptv_manager/media.py`
- Test: `tests/test_media.py`

**Interfaces:**
- Produces: `MediaInfo`, `MediaValidationError`, `MediaValidator.inspect(path)`, `MediaValidator.validate(path)`, `ensure_audio_track(item, cache_dir) -> MediaItem`, `LocalScanner.scan(channel, folder) -> list[MediaItem]`.
- `inspect` returns duration, byte size and audio presence; validation rejects non-video, zero-duration and initially undecodable files.

- [ ] **Step 1: Write failing validator and scanner tests**

```python
# tests/test_media.py
import json
import subprocess
from pathlib import Path
from unittest.mock import Mock
import pytest
from iptv_manager.domain import MediaItem
from iptv_manager.media import LocalScanner, MediaInfo, MediaValidationError, MediaValidator, ensure_audio_track

PROBE = {"format":{"duration":"12.5","size":"1000"},"streams":[{"codec_type":"video","codec_name":"h264","width":640,"height":360}]}

def test_inspect_parses_ffprobe():
    runner = Mock(return_value=subprocess.CompletedProcess([],0,json.dumps(PROBE),""))
    info = MediaValidator(runner=runner).inspect(Path("/film.mp4"))
    assert (info.duration,info.size,info.has_audio) == (12.5,1000,False)

def test_validation_runs_short_decode():
    runner = Mock(side_effect=[subprocess.CompletedProcess([],0,json.dumps(PROBE),""),subprocess.CompletedProcess([],0,"","")])
    MediaValidator(runner=runner).validate(Path("/film.mp4"))
    assert "-t" in runner.call_args_list[1].args[0]
    assert "2" in runner.call_args_list[1].args[0]

def test_validation_rejects_decode_error():
    runner = Mock(side_effect=[subprocess.CompletedProcess([],0,json.dumps(PROBE),""),subprocess.CompletedProcess([],1,"","bad data")])
    with pytest.raises(MediaValidationError,match="decode"):
        MediaValidator(runner=runner).validate(Path("/bad.mp4"))

def test_local_scanner_ignores_hidden_and_unsupported(tmp_path):
    (tmp_path/"film.mp4").touch()
    (tmp_path/"notes.txt").touch()
    (tmp_path/".hidden.mp4").touch()
    validator = Mock()
    validator.validate.return_value = MediaInfo(duration=10,size=0,has_audio=True)
    items = LocalScanner(validator).scan("my",tmp_path)
    assert [x.title for x in items] == ["film"]

def test_silent_media_gets_cached_audio_copy(tmp_path):
    item = MediaItem("silent","my","Silent",tmp_path/"silent.mkv",5,"local",has_audio=False)
    runner = Mock(return_value=subprocess.CompletedProcess([],0,"",""))
    result = ensure_audio_track(item,tmp_path/"normalized",runner=runner)
    assert result.has_audio is True
    assert result.path == tmp_path/"normalized"/"silent.mkv"
    assert "anullsrc=channel_layout=stereo:sample_rate=48000" in runner.call_args.args[0]
```

Run: `python -m pytest tests/test_media.py -q`  
Expected: FAIL because media helpers do not exist.

- [ ] **Step 2: Implement media helpers**

```python
# src/iptv_manager/media.py
import hashlib
import json
import subprocess
from dataclasses import dataclass, replace
from pathlib import Path
from iptv_manager.domain import MediaItem

@dataclass(frozen=True)
class MediaInfo:
    duration: float
    size: int
    has_audio: bool

class MediaValidationError(RuntimeError):
    pass

class MediaValidator:
    def __init__(self,runner=subprocess.run):
        self.runner = runner

    def inspect(self,path: Path) -> MediaInfo:
        result = self.runner(["ffprobe","-v","error","-show_entries","format=duration,size:stream=codec_type","-of","json",str(path)],capture_output=True,text=True,timeout=30)
        if result.returncode:
            raise MediaValidationError(f"ffprobe failed: {result.stderr.strip()}")
        data = json.loads(result.stdout)
        duration = float(data.get("format",{}).get("duration",0))
        streams = data.get("streams",[])
        if not any(s.get("codec_type") == "video" for s in streams):
            raise MediaValidationError("no video stream")
        if duration <= 0:
            raise MediaValidationError("duration must be positive")
        return MediaInfo(duration,int(data["format"].get("size",path.stat().st_size)),any(s.get("codec_type") == "audio" for s in streams))

    def validate(self,path: Path) -> MediaInfo:
        info = self.inspect(path)
        result = self.runner(["ffmpeg","-v","error","-xerror","-i",str(path),"-t","2","-map","0:v:0","-f","null","-"],capture_output=True,text=True,timeout=30)
        if result.returncode:
            raise MediaValidationError(f"initial decode failed: {result.stderr.strip()}")
        return info

class LocalScanner:
    extensions = {".mp4",".mkv",".mov",".avi",".m4v",".webm",".ts"}
    def __init__(self,validator: MediaValidator):
        self.validator = validator
        self.errors: list[tuple[Path,str]] = []
    def scan(self,channel: str,folder: Path) -> list[MediaItem]:
        result = []
        self.errors.clear()
        for index,path in enumerate(sorted(folder.rglob("*"))):
            if not path.is_file() or path.suffix.lower() not in self.extensions or any(p.startswith(".") for p in path.relative_to(folder).parts):
                continue
            try:
                info = self.validator.validate(path)
            except (MediaValidationError,OSError) as error:
                self.errors.append((path,str(error)))
                continue
            key = hashlib.sha256(str(path).encode()).hexdigest()[:24]
            result.append(MediaItem(key,channel,path.stem,path,info.duration,"local",None,info.has_audio,"ready",index))
        return result

def ensure_audio_track(item: MediaItem,cache_dir: Path,runner=subprocess.run) -> MediaItem:
    if item.has_audio:
        return item
    cache_dir.mkdir(parents=True,exist_ok=True)
    output = cache_dir / f"{item.id}.mkv"
    result = runner(["ffmpeg","-y","-v","error","-i",str(item.path),"-f","lavfi","-i","anullsrc=channel_layout=stereo:sample_rate=48000","-map","0:v:0","-map","1:a:0","-c:v","copy","-c:a","aac","-t",str(item.duration),"-shortest",str(output)],capture_output=True,text=True,timeout=300)
    if result.returncode:
        raise MediaValidationError(f"audio normalization failed: {result.stderr.strip()}")
    return replace(item,path=output,has_audio=True)
```

Run: `python -m pytest tests/test_media.py -q`  
Expected: the five tests PASS.

- [ ] **Step 3: Add an optional real FFmpeg integration check**

```python
# append to tests/test_media.py
def test_real_generated_clip_when_ffmpeg_available(tmp_path):
    import shutil
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        pytest.skip("FFmpeg is not installed")
    clip = tmp_path/"clip.mp4"
    subprocess.run(["ffmpeg","-v","error","-f","lavfi","-i","testsrc2=size=320x240:rate=25","-f","lavfi","-i","sine=frequency=440","-t","1","-c:v","libx264","-c:a","aac","-shortest",str(clip)],check=True)
    info = MediaValidator().validate(clip)
    assert 0.9 <= info.duration <= 1.2
    assert info.has_audio
```

Run: `python -m pytest tests/test_media.py -q`  
Expected: real clip is generated, probed and decoded successfully.

- [ ] **Step 4: Commit media validation**

```bash
git add src/iptv_manager/media.py tests/test_media.py
git commit -m "feat: validate media before broadcast"
```

---

### Task 4: YouTube and VK discovery, downloading and quarantine

**Files:**
- Create: `src/iptv_manager/sources.py`
- Test: `tests/test_sources.py`

**Interfaces:**
- Produces: `SourceVideo`, `YtDlpGateway.discover(source) -> list[SourceVideo]`, `YtDlpGateway.download(video, channel, position) -> MediaItem`, `DownloadService.ingest(source)`.
- Downloaded IDs are deterministic from canonical source URLs; failed validation is moved to quarantine and never becomes `ready`.

- [ ] **Step 1: Write failing source tests with no network access**

```python
# tests/test_sources.py
from pathlib import Path
from unittest.mock import Mock
from iptv_manager.domain import SourceSpec
from iptv_manager.sources import DownloadService, SourceVideo, YtDlpGateway


def test_playlist_discovery_returns_canonical_entries():
    source = SourceSpec(1,"my","youtube_playlist","https://youtube.com/playlist?list=abc")
    ydl = Mock()
    ydl.extract_info.return_value = {"entries":[{"id":"one","title":"One","url":"https://youtu.be/one"}]}
    gateway = YtDlpGateway(Path("/cache"),ydl_factory=lambda options:ydl)
    videos = gateway.discover(source)
    assert videos == [SourceVideo("https://youtu.be/one","One","youtube")]
    ydl.extract_info.assert_called_once_with(source.url,download=False)


def test_vk_origin_is_preserved():
    source = SourceSpec(1,"relax","vk_video","https://vk.com/video-123_456")
    ydl = Mock()
    ydl.extract_info.return_value = {"id":"-123_456","title":"VK film","webpage_url":source.url}
    gateway = YtDlpGateway(Path("/cache"),ydl_factory=lambda options:ydl)
    assert gateway.discover(source)[0].origin == "vk"


def test_invalid_download_is_quarantined(tmp_path):
    repo = Mock()
    repo.media_by_source_url.return_value = None
    gateway = Mock()
    video = SourceVideo("https://vk.com/video-1_2","Bad","vk")
    downloaded = Mock(id="bad",path=tmp_path/"bad.mp4",source_url=video.url)
    gateway.download.return_value = downloaded
    downloaded.path.touch()
    validator = Mock()
    validator.validate.side_effect = RuntimeError("broken")
    service = DownloadService(repo,gateway,validator,tmp_path/"quarantine")
    source = SourceSpec(1,"my","vk_video",video.url)
    gateway.discover.return_value = [video]
    service.ingest(source)
    assert not downloaded.path.exists()
    assert (tmp_path/"quarantine"/"bad.mp4").exists()
    repo.upsert_media.assert_not_called()
```

Run: `python -m pytest tests/test_sources.py -q`  
Expected: FAIL because source gateway and ingest service are absent.

- [ ] **Step 2: Implement yt-dlp gateway and quarantining ingest**

```python
# src/iptv_manager/sources.py
import hashlib
from dataclasses import dataclass, replace
from pathlib import Path
from urllib.parse import urlparse
from yt_dlp import YoutubeDL
from iptv_manager.domain import MediaItem, SourceSpec
from iptv_manager.media import MediaValidator

@dataclass(frozen=True)
class SourceVideo:
    url: str
    title: str
    origin: str

class YtDlpGateway:
    def __init__(self,cache_dir: Path,cookie_file: Path|None=None,ydl_factory=YoutubeDL):
        self.cache_dir = cache_dir
        self.cookie_file = cookie_file
        self.ydl_factory = ydl_factory

    def _options(self,download: bool) -> dict:
        options = {"quiet":True,"no_warnings":True,"noplaylist":False,
            "extract_flat":not download,"skip_download":not download}
        if self.cookie_file:
            options["cookiefile"] = str(self.cookie_file)
        return options

    def discover(self,source: SourceSpec) -> list[SourceVideo]:
        with self.ydl_factory(self._options(False)) as ydl:
            data = ydl.extract_info(source.url,download=False)
        origin = "vk" if source.kind == "vk_video" or "vk" in urlparse(source.url).netloc else "youtube"
        entries = data.get("entries") or [data]
        result = []
        for entry in entries:
            if not entry:
                continue
            url = entry.get("webpage_url") or entry.get("url")
            if url and not url.startswith("http") and entry.get("id"):
                url = f"https://www.youtube.com/watch?v={entry['id']}" if origin == "youtube" else source.url
            if url and url.startswith("http"):
                result.append(SourceVideo(url,entry.get("title") or entry.get("id") or "Untitled",origin))
        return result

    def download(self,video: SourceVideo,channel: str,position: int) -> MediaItem:
        self.cache_dir.mkdir(parents=True,exist_ok=True)
        key = hashlib.sha256(video.url.encode()).hexdigest()[:24]
        options = self._options(True)
        options.update({"outtmpl":str(self.cache_dir/f"{key}.%(ext)s"),"merge_output_format":"mkv",
            "format":"bestvideo[height<=1080]+bestaudio/best[height<=1080]/best","noplaylist":True,"extract_flat":False,"skip_download":False})
        with self.ydl_factory(options) as ydl:
            data = ydl.extract_info(video.url,download=True)
            requested = data.get("requested_downloads") or []
            if requested and requested[0].get("filepath"):
                path = Path(requested[0]["filepath"])
            else:
                path = Path(ydl.prepare_filename(data))
                candidates = [candidate for candidate in self.cache_dir.glob(f"{key}.*") if candidate.is_file()]
                if len(candidates) == 1:
                    path = candidates[0]
        if not path.exists():
            raise FileNotFoundError(f"yt-dlp did not produce {path}")
        return MediaItem(key,channel,video.title,path,0.0,video.origin,video.url,True,"pending",position)

class DownloadService:
    def __init__(self,repo,gateway: YtDlpGateway,validator: MediaValidator,quarantine: Path):
        self.repo,self.gateway,self.validator,self.quarantine = repo,gateway,validator,quarantine

    def ingest(self,source: SourceSpec):
        for position,video in enumerate(self.gateway.discover(source)):
            key = hashlib.sha256(video.url.encode()).hexdigest()[:24]
            attempts_path = self.quarantine/f"{key}.attempts"
            attempts = int(attempts_path.read_text()) if attempts_path.exists() else 0
            if attempts >= 3:
                self.repo.record_event(source.channel,"download_skipped",f"Retry limit reached: {video.url}")
                continue
            existing = self.repo.media_by_source_url(video.url)
            if existing and existing.status == "ready" and existing.path.exists():
                continue
            item = self.gateway.download(video,source.channel,position)
            try:
                info = self.validator.validate(item.path)
            except Exception as error:
                self.quarantine.mkdir(parents=True,exist_ok=True)
                item.path.replace(self.quarantine/item.path.name)
                attempts_path.write_text(str(attempts+1))
                self.repo.record_event(source.channel,"media_invalid",f"{video.url}: {error}")
                continue
            attempts_path.unlink(missing_ok=True)
            self.repo.upsert_media(replace(item,duration=info.duration,has_audio=info.has_audio,status="ready"))
```

Run: `python -m pytest tests/test_sources.py -q`  
Expected: all discovery and quarantine tests PASS without external network.

- [ ] **Step 3: Add a mocked cache test**

```python
# append to tests/test_sources.py
def test_ready_cached_url_is_not_downloaded(tmp_path):
    repo = Mock()
    existing = Mock(status="ready",path=tmp_path/"ready.mkv")
    existing.path.touch()
    repo.media_by_source_url.return_value = existing
    gateway = Mock()
    video = SourceVideo("https://youtu.be/cached","Cached","youtube")
    gateway.discover.return_value = [video]
    service = DownloadService(repo,gateway,Mock(),tmp_path/"quarantine")
    service.ingest(SourceSpec(1,"my","youtube_video",video.url))
    gateway.download.assert_not_called()
```

Run: `python -m pytest tests/test_sources.py -q`  
Expected: cached media is not downloaded again.

- [ ] **Step 4: Commit source ingestion**

```bash
git add src/iptv_manager/sources.py tests/test_sources.py
git commit -m "feat: ingest YouTube and VK media safely"
```

---

### Task 5: Nightly preparation, atomic programs and XMLTV

**Files:**
- Create: `src/iptv_manager/preparation.py`
- Create: `src/iptv_manager/epg.py`
- Test: `tests/test_preparation.py`
- Test: `tests/test_epg.py`

**Interfaces:**
- Produces: `PreparationService.prepare_channel(channel, now) -> Program`, `prepare_all(now)`, `render_xmltv(programs) -> bytes`, `publish_xmltv(socket_path, payload)`.
- Preparation writes a new program only after all its entries are valid; the previous program remains usable after failure.

- [ ] **Step 1: Write failing preparation and XMLTV tests**

```python
# tests/test_preparation.py
from datetime import datetime,timezone
from pathlib import Path
from unittest.mock import Mock
from iptv_manager.domain import MediaItem
from iptv_manager.preparation import PreparationService


def test_prepare_uses_ready_media_and_saves_program(tmp_path):
    repo = Mock()
    repo.list_sources.return_value = []
    repo.latest_program.return_value = None
    item = MediaItem("film","my","Film",tmp_path/"film.mkv",60,"local")
    repo.list_ready_media.return_value = [item]
    service = PreparationService(repo,Mock(),Mock(),Mock(),tmp_path/"normalized",min_free_bytes=0)
    program = service.prepare_channel("my",datetime(2026,12,20,6,tzinfo=timezone.utc))
    repo.save_program.assert_called_once_with(program)
    assert sum(e.duration for e in program.entries) == 86_400


def test_failed_preparation_does_not_replace_program(tmp_path):
    repo = Mock()
    repo.list_sources.return_value = []
    repo.list_ready_media.side_effect = RuntimeError("database busy")
    service = PreparationService(repo,Mock(),Mock(),Mock(),tmp_path/"normalized",min_free_bytes=0)
    try:
        service.prepare_channel("my",datetime(2026,12,20,6,tzinfo=timezone.utc))
    except RuntimeError:
        pass
    repo.save_program.assert_not_called()
```

```python
# tests/test_epg.py
from datetime import datetime,timezone
from pathlib import Path
from xml.etree import ElementTree
from iptv_manager.domain import Program,ScheduleEntry
from iptv_manager.epg import render_xmltv


def test_xmltv_contains_channels_and_programmes():
    start = datetime(2026,12,20,6,tzinfo=timezone.utc)
    program = Program("my",start,(ScheduleEntry("a","A&B",Path("/a.mkv"),0,60),))
    root = ElementTree.fromstring(render_xmltv([program]))
    assert root.find("channel").attrib["id"] == "my"
    assert root.find("programme/title").text == "A&B"
    assert root.find("programme").attrib["stop"] == "20261220060100 +0000"
```

Run: `python -m pytest tests/test_preparation.py tests/test_epg.py -q`  
Expected: FAIL because preparation and EPG modules do not exist.

- [ ] **Step 2: Implement preparation service**

```python
# src/iptv_manager/preparation.py
import shutil
import threading
from datetime import datetime
from pathlib import Path
from iptv_manager.media import ensure_audio_track
from iptv_manager.scheduling import build_program

class PreparationService:
    def __init__(self,repo,download_service,local_scanner,media_validator,normalized_dir: Path,min_free_bytes: int=5*1024**3,epg_socket: str|None=None):
        self.repo,self.downloads,self.local,self.validator = repo,download_service,local_scanner,media_validator
        self.normalized_dir,self.min_free_bytes = normalized_dir,min_free_bytes
        self.epg_socket = epg_socket
        self._lock = threading.Lock()

    def prepare_channel(self,channel: str,now: datetime):
        if not self._lock.acquire(blocking=False):
            raise RuntimeError("preparation is already running")
        try:
            self.normalized_dir.mkdir(parents=True,exist_ok=True)
            if shutil.disk_usage(self.normalized_dir).free < self.min_free_bytes:
                raise RuntimeError("insufficient free space for preparation")
            for source in self.repo.list_sources(channel):
                if source.kind == "local":
                    for position,item in enumerate(self.local.scan(channel,Path(source.url))):
                        normalized = ensure_audio_track(item,self.normalized_dir)
                        self.repo.upsert_media(normalized)
                    for path,error in self.local.errors:
                        self.repo.record_event(channel,"local_media_invalid",f"{path}: {error}")
                else:
                    try:
                        self.downloads.ingest(source)
                    except Exception as error:
                        self.repo.record_event(channel,"source_error",f"{source.url}: {error}")
                        continue
            ready = [ensure_audio_track(item,self.normalized_dir) for item in self.repo.list_ready_media(channel)]
            previous = self.repo.latest_program(channel,now)
            if previous:
                from iptv_manager.scheduling import advance_queue
                ready = advance_queue(ready,previous)
            self.repo.reorder_media(channel,[item.id for item in ready])
            program = build_program(channel,ready,now)
            self.repo.save_program(program)
            self.repo.record_event(channel,"prepare_success",f"Saved {len(program.entries)} entries for {now.isoformat()}")
            return program
        except Exception as error:
            self.repo.record_event(channel,"prepare_error",str(error))
            raise
        finally:
            self._lock.release()

    def prepare_all(self,now: datetime):
        result = {}
        for channel in self.repo.list_channels():
            try:
                result[channel.key] = self.prepare_channel(channel.key,now)
            except Exception as error:
                result[channel.key] = error
        programs = [program for program in result.values() if not isinstance(program,Exception)]
        if programs:
            from iptv_manager.epg import publish_xmltv,render_xmltv
            payload = render_xmltv(programs)
            target = self.normalized_dir.parent/"epg.xml"
            temporary = target.with_suffix(".tmp")
            temporary.write_bytes(payload)
            temporary.replace(target)
            if self.epg_socket and Path(self.epg_socket).exists():
                publish_xmltv(self.epg_socket,payload)
        return result
```

- [ ] **Step 3: Implement XMLTV rendering and socket publication**

```python
# src/iptv_manager/epg.py
import socket
from datetime import timezone
from xml.etree.ElementTree import Element,SubElement,tostring
from iptv_manager.domain import Program

CHANNEL_NAMES = {"my":"My","kids":"Kids","relax":"Relax"}

def xmltv_time(value):
    return value.astimezone(timezone.utc).strftime("%Y%m%d%H%M%S +0000")

def render_xmltv(programs: list[Program]) -> bytes:
    root = Element("tv",{"generator-info-name":"local-iptv-manager"})
    for program in programs:
        channel = SubElement(root,"channel",{"id":program.channel})
        SubElement(channel,"display-name").text = CHANNEL_NAMES[program.channel]
        for entry in program.entries:
            start = program.start_at.timestamp()+entry.offset
            from datetime import datetime
            start_dt = datetime.fromtimestamp(start,timezone.utc)
            stop_dt = datetime.fromtimestamp(start+entry.duration,timezone.utc)
            item = SubElement(root,"programme",{"channel":program.channel,"start":xmltv_time(start_dt),"stop":xmltv_time(stop_dt)})
            SubElement(item,"title").text = entry.title
    return tostring(root,encoding="utf-8",xml_declaration=True)

def publish_xmltv(socket_path: str,payload: bytes):
    client = socket.socket(socket.AF_UNIX,socket.SOCK_STREAM)
    try:
        client.settimeout(10)
        client.connect(socket_path)
        client.sendall(payload)
        client.shutdown(socket.SHUT_WR)
    finally:
        client.close()
```

Run: `python -m pytest tests/test_preparation.py tests/test_epg.py tests/test_scheduling.py -q`  
Expected: all tests PASS.

- [ ] **Step 4: Add APScheduler entry point**

```python
# append to src/iptv_manager/preparation.py
from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger

def start_nightly_scheduler(service: PreparationService,timezone_name: str,next_start_at):
    scheduler = BackgroundScheduler(timezone=timezone_name)
    scheduler.add_job(lambda: service.prepare_all(next_start_at()),CronTrigger(hour=1,minute=0,timezone=timezone_name),id="nightly-preparation",replace_existing=True,max_instances=1,coalesce=True)
    scheduler.start()
    return scheduler
```

`next_start_at()` returns the next 06:00 as an aware datetime; test it with a fixed clock rather than waiting for 01:00.

Run: `python -m pytest tests/test_preparation.py tests/test_epg.py -q`  
Expected: PASS with no background job left running after tests.

- [ ] **Step 5: Commit nightly preparation**

```bash
git add src/iptv_manager/preparation.py src/iptv_manager/epg.py tests/test_preparation.py tests/test_epg.py
git commit -m "feat: prepare daily programs and XMLTV nightly"
```

---

### Task 6: FFmpeg playlist generation and real MPEG-TS stream hub

**Files:**
- Create: `src/iptv_manager/ffmpeg.py`
- Create: `src/iptv_manager/stream_hub.py`
- Test: `tests/test_ffmpeg.py`
- Test: `tests/test_stream_hub.py`

**Interfaces:**
- Produces: `build_ffconcat(entries) -> str`, `FFmpegCommandBuilder.build(playlist, encoder="qsv") -> list[str]`, `build_slate(channel, encoder)`.
- Produces: `StreamHub.publish(channel, data)`, `StreamHub.subscribe(channel)`, `StreamHub.progress(channel)`.

- [ ] **Step 1: Write failing command tests**

```python
# tests/test_ffmpeg.py
from pathlib import Path
from iptv_manager.domain import ScheduleEntry
from iptv_manager.ffmpeg import FFmpegCommandBuilder,build_ffconcat


def test_ffconcat_contains_offsets_and_escaped_path():
    entry = ScheduleEntry("a","A",Path("/media/a'b.mkv"),0,30,12)
    text = build_ffconcat([entry])
    assert text.startswith("ffconcat version 1.0")
    assert "inpoint 12.000" in text
    assert "outpoint 42.000" in text
    assert "a'\\''b.mkv" in text


def test_qsv_command_writes_mpegts_to_stdout(tmp_path):
    command = FFmpegCommandBuilder().build(tmp_path/"list.ffconcat","qsv")
    assert "h264_qsv" in command
    assert command[-1] == "pipe:1"
    assert "-re" in command
    assert "aac" in command


def test_software_fallback_is_explicit(tmp_path):
    command = FFmpegCommandBuilder().build(tmp_path/"list.ffconcat","software")
    assert "libx264" in command
    assert "h264_qsv" not in command
```

Run: `python -m pytest tests/test_ffmpeg.py -q`  
Expected: FAIL because FFmpeg builders are absent.

- [ ] **Step 2: Implement ffconcat and encoder commands**

```python
# src/iptv_manager/ffmpeg.py
from pathlib import Path
from iptv_manager.domain import ScheduleEntry

def ffconcat_path(path: Path) -> str:
    return str(path.resolve()).replace("'", "'\\''")

def build_ffconcat(entries) -> str:
    lines = ["ffconcat version 1.0"]
    for entry in entries:
        lines.extend([f"file '{ffconcat_path(entry.path)}'",
            f"inpoint {entry.source_offset:.3f}",
            f"outpoint {entry.source_offset+entry.duration:.3f}"])
    return "\n".join(lines)+"\n"

class FFmpegCommandBuilder:
    def build(self,playlist: Path,encoder: str="qsv") -> list[str]:
        if encoder not in {"qsv","software"}:
            raise ValueError("encoder must be qsv or software")
        video = (["-vf","scale_qsv=w='min(iw,1920)':h='min(ih,1080)':force_original_aspect_ratio=decrease:force_divisible_by=2","-c:v","h264_qsv","-global_quality","23","-preset","medium"]
            if encoder == "qsv" else ["-vf","scale=w='min(iw,1920)':h='min(ih,1080)':force_original_aspect_ratio=decrease:force_divisible_by=2","-c:v","libx264","-crf","23","-preset","veryfast"])
        return ["ffmpeg","-hide_banner","-loglevel","info","-re","-f","concat","-safe","0","-i",str(playlist),
            "-map","0:v:0","-map","0:a:0?",*video,"-g","50","-c:a","aac","-b:a","128k","-ac","2","-ar","48000",
            "-f","mpegts","-mpegts_flags","resend_headers","pipe:1"]

    def slate(self,channel: str,encoder: str="qsv") -> list[str]:
        video = (["-c:v","h264_qsv","-global_quality","23"] if encoder == "qsv" else ["-c:v","libx264","-crf","23"])
        return ["ffmpeg","-hide_banner","-loglevel","info","-re","-f","lavfi","-i",f"color=c=0x101820:s=1280x720:r=25:d=300",
            "-f","lavfi","-i","anullsrc=channel_layout=stereo:sample_rate=48000","-vf",f"drawtext=text='{channel}: no valid content':fontcolor=white:fontsize=42:x=(w-text_w)/2:y=(h-text_h)/2",
            *video,"-c:a","aac","-b:a","128k","-t","300","-f","mpegts","pipe:1"]
```

Run: `python -m pytest tests/test_ffmpeg.py -q`  
Expected: command assertions PASS.

- [ ] **Step 3: Write failing hub tests**

```python
# tests/test_stream_hub.py
import asyncio
from iptv_manager.stream_hub import StreamHub

async def test_hub_broadcasts_and_tracks_progress_without_clients():
    hub = StreamHub()
    await hub.publish("my",b"1234")
    assert hub.progress("my").bytes_sent == 4
    queue = await hub.subscribe("my")
    await hub.publish("my",b"5678")
    assert await asyncio.wait_for(queue.get(),1) == b"5678"
    assert hub.progress("my").bytes_sent == 8
    await hub.unsubscribe("my",queue)
```

Run: `python -m pytest tests/test_stream_hub.py -q`  
Expected: FAIL because hub is absent.

- [ ] **Step 4: Implement bounded asynchronous fan-out**

```python
# src/iptv_manager/stream_hub.py
import asyncio
import time
from dataclasses import dataclass
from collections import defaultdict

@dataclass(frozen=True)
class StreamProgress:
    bytes_sent: int
    last_progress: float

class StreamHub:
    def __init__(self):
        self._subscribers = defaultdict(set)
        self._progress = defaultdict(lambda:StreamProgress(0,time.monotonic()))

    async def publish(self,channel: str,data: bytes):
        previous = self._progress[channel]
        self._progress[channel] = StreamProgress(previous.bytes_sent+len(data),time.monotonic())
        for queue in tuple(self._subscribers[channel]):
            if queue.full():
                try:
                    queue.get_nowait()
                except asyncio.QueueEmpty:
                    pass
            queue.put_nowait(data)

    async def subscribe(self,channel: str) -> asyncio.Queue:
        queue = asyncio.Queue(maxsize=32)
        self._subscribers[channel].add(queue)
        return queue

    async def unsubscribe(self,channel: str,queue: asyncio.Queue):
        self._subscribers[channel].discard(queue)

    def progress(self,channel: str) -> StreamProgress:
        return self._progress[channel]
```

Run: `python -m pytest tests/test_ffmpeg.py tests/test_stream_hub.py -q`  
Expected: all PASS.

- [ ] **Step 5: Commit stream construction**

```bash
git add src/iptv_manager/ffmpeg.py src/iptv_manager/stream_hub.py tests/test_ffmpeg.py tests/test_stream_hub.py
git commit -m "feat: build FFmpeg programs and MPEG-TS hub"
```

---

### Task 7: Independent channel supervisor and stall recovery

**Files:**
- Create: `src/iptv_manager/supervisor.py`
- Test: `tests/test_supervisor.py`

**Interfaces:**
- Consumes: `remaining_entries`, `build_ffconcat`, `FFmpegCommandBuilder`, `StreamHub`, `Repository.latest_program`.
- Produces: `ChannelSupervisor.start(channel)`, `stop(channel)`, `restart(channel)`, `status(channel)`.
- Default stall timeout 15 seconds, graceful stop timeout 5 seconds, restart backoff capped at 60 seconds.

- [ ] **Step 1: Write failing supervisor tests with a fake process**

```python
# tests/test_supervisor.py
import asyncio
from iptv_manager.stream_hub import StreamHub
from iptv_manager.supervisor import ChannelSupervisor

class FakeStdout:
    def __init__(self,chunks): self.chunks = list(chunks)
    async def read(self,size):
        await asyncio.sleep(0)
        return self.chunks.pop(0) if self.chunks else b""

class FakeProcess:
    def __init__(self,chunks): self.stdout=FakeStdout(chunks); self.returncode=None; self.terminated=False
    async def wait(self): self.returncode=0; return 0
    def terminate(self): self.terminated=True
    def kill(self): self.returncode=-9

async def test_worker_publishes_process_output(tmp_path):
    process = FakeProcess([b"abc",b"def"])
    hub = StreamHub()
    supervisor = ChannelSupervisor(hub,tmp_path,encoder="software",stall_timeout=0.01)
    await supervisor.pump_once("my",process)
    assert hub.progress("my").bytes_sent == 6

async def test_stalled_worker_is_terminated(tmp_path):
    process = FakeProcess([])
    supervisor = ChannelSupervisor(None,tmp_path,encoder="software",stall_timeout=0.01)
    await supervisor.terminate_process(process)
    assert process.terminated
```

Run: `python -m pytest tests/test_supervisor.py -q`  
Expected: FAIL because supervisor is absent.

- [ ] **Step 2: Implement process lifecycle and watchdog**

```python
# src/iptv_manager/supervisor.py
import asyncio
import time
from pathlib import Path
from iptv_manager.ffmpeg import FFmpegCommandBuilder

class ChannelSupervisor:
    def __init__(self,hub,work_dir: Path,encoder: str="qsv",stall_timeout: float=15,stop_timeout: float=5):
        self.hub,self.work_dir,self.encoder = hub,work_dir,encoder
        self.stall_timeout,self.stop_timeout = stall_timeout,stop_timeout
        self.processes = {}
        self.worker_tasks = {}
        self.program_provider = None
        self.stop_requested = set()
        self.builder = FFmpegCommandBuilder()

    async def pump_once(self,channel: str,process):
        while True:
            data = await process.stdout.read(65_536)
            if not data:
                break
            await self.hub.publish(channel,data)
        return await process.wait()

    async def watchdog(self,channel: str,process):
        while process.returncode is None:
            progress = self.hub.progress(channel)
            if time.monotonic()-progress.last_progress > self.stall_timeout:
                await self.terminate_process(process)
                return
            await asyncio.sleep(min(1,self.stall_timeout/3))

    async def terminate_process(self,process):
        if process.returncode is not None:
            return
        process.terminate()
        try:
            await asyncio.wait_for(process.wait(),self.stop_timeout)
        except asyncio.TimeoutError:
            process.kill()
            await process.wait()

    async def start_process(self,channel: str,command: list[str]):
        log_dir = self.work_dir/"logs"
        log_dir.mkdir(parents=True,exist_ok=True)
        log_file = (log_dir/f"{channel}.log").open("ab",buffering=0)
        try:
            process = await asyncio.create_subprocess_exec(*command,stdout=asyncio.subprocess.PIPE,stderr=log_file)
            self.processes[channel] = process
            watchdog = asyncio.create_task(self.watchdog(channel,process))
            try:
                return await self.pump_once(channel,process)
            finally:
                watchdog.cancel()
                if process.returncode is None:
                    await self.terminate_process(process)
        finally:
            log_file.close()

    async def start(self,channel: str):
        if self.program_provider is None:
            raise RuntimeError("program_provider is not configured")
        existing = self.worker_tasks.get(channel)
        if existing and not existing.done():
            return
        self.stop_requested.discard(channel)
        self.worker_tasks[channel] = asyncio.create_task(self.run(channel,self.program_provider))

    async def stop(self,channel: str):
        self.stop_requested.add(channel)
        process = self.processes.get(channel)
        if process:
            await self.terminate_process(process)

    async def restart(self,channel: str):
        await self.stop(channel)
        await self.start(channel)

    def status(self,channel: str) -> dict:
        process = self.processes.get(channel)
        running = bool(process and process.returncode is None)
        progress = self.hub.progress(channel) if self.hub else None
        streaming = bool(running and progress and time.monotonic()-progress.last_progress <= self.stall_timeout)
        return {"channel":channel,"pid":process.pid if process else None,"running":running,"streaming":streaming,
            "bytes_sent":progress.bytes_sent if progress else 0,"last_progress_age":time.monotonic()-progress.last_progress if progress else None,
            "stopped":channel in self.stop_requested}
```

Run: `python -m pytest tests/test_supervisor.py -q`  
Expected: tests PASS.

- [ ] **Step 3: Add wall-clock run-loop and backoff tests**

```python
# append to tests/test_supervisor.py
def test_backoff_is_capped():
    assert ChannelSupervisor.backoff(1) == 1
    assert ChannelSupervisor.backoff(2) == 2
    assert ChannelSupervisor.backoff(10) == 60
```

Add the complete loop implementation to `ChannelSupervisor`:

```python
    async def run(self,channel: str,program_provider):
        failures = 0
        while channel not in self.stop_requested:
            now = program_provider.now()
            program = program_provider.latest(channel,now)
            if program:
                from iptv_manager.scheduling import remaining_entries
                from iptv_manager.ffmpeg import build_ffconcat
                playlist = self.work_dir/f"{channel}.ffconcat"
                playlist.parent.mkdir(parents=True,exist_ok=True)
                playlist.write_text(build_ffconcat(remaining_entries(program,now)),encoding="utf-8")
                command = self.builder.build(playlist,self.encoder)
            else:
                command = self.builder.slate(channel,self.encoder)
            started = time.monotonic()
            try:
                await self.start_process(channel,command)
                failures = 0 if time.monotonic()-started >= 60 else failures+1
            except Exception:
                failures += 1
            await asyncio.sleep(self.backoff(failures))

    @staticmethod
    def backoff(failures: int) -> int:
        return min(60,2**max(0,failures-1))
```

Run: `python -m pytest tests/test_supervisor.py tests/test_scheduling.py -q`  
Expected: backoff and recovery tests PASS; use a controllable `program_provider` in integration tests rather than sleeping.

- [ ] **Step 4: Commit supervision**

```bash
git add src/iptv_manager/supervisor.py tests/test_supervisor.py
git commit -m "feat: supervise each channel stream independently"
```

---

### Task 8: Tvheadend M3U input and XMLTV socket integration

**Files:**
- Create: `src/iptv_manager/tvheadend.py`
- Create: `docs/tvheadend-setup.md`
- Test: `tests/test_tvheadend.py`

**Interfaces:**
- Produces: `render_input_playlist(base_url) -> str`, `TvheadendClient.health()`, `TvheadendClient.playlist_url()`.
- Tvheadend input URLs are `http://controller:8000/streams/my`, `/streams/kids`, `/streams/relax`; XMLTV socket is `/tvh/epggrab/xmltv.sock` inside the controller.

- [ ] **Step 1: Write failing playlist and client tests**

```python
# tests/test_tvheadend.py
from iptv_manager.tvheadend import TvheadendClient,render_input_playlist


def test_input_playlist_has_three_numbered_channels():
    text = render_input_playlist("http://controller:8000")
    assert text.count("#EXTINF") == 3
    assert 'tvg-id="my"' in text and 'tvg-chno="1"' in text
    assert "http://controller:8000/streams/relax" in text


def test_client_endpoints():
    client = TvheadendClient("http://192.168.1.10:9981","http://192.168.1.10:9982")
    assert client.health_url == "http://192.168.1.10:9981/ping"
    assert client.playlist_url() == "http://192.168.1.10:9982/playlist"
```

Run: `python -m pytest tests/test_tvheadend.py -q`  
Expected: FAIL because Tvheadend helpers are absent.

- [ ] **Step 2: Implement playlist and health client**

```python
# src/iptv_manager/tvheadend.py
import httpx

CHANNELS = (("my","My",1),("kids","Kids",2),("relax","Relax",3))

def render_input_playlist(base_url: str) -> str:
    lines = ["#EXTM3U"]
    for key,name,number in CHANNELS:
        lines.append(f'#EXTINF:-1 tvg-id="{key}" tvg-name="{name}" tvg-chno="{number}",{name}')
        lines.append(f"{base_url}/streams/{key}")
    return "\n".join(lines)+"\n"

class TvheadendClient:
    def __init__(self,admin_url: str,stream_url: str):
        self.admin_url,self.stream_url = admin_url.rstrip("/"),stream_url.rstrip("/")
        self.health_url = f"{self.admin_url}/ping"
    def health(self) -> bool:
        response = httpx.get(self.health_url,timeout=5)
        return response.status_code == 200 and "PONG" in response.text
    def playlist_url(self) -> str:
        return f"{self.stream_url}/playlist"
```

Run: `python -m pytest tests/test_tvheadend.py -q`  
Expected: PASS.

- [ ] **Step 3: Write the one-time Tvheadend setup guide**

Create `docs/tvheadend-setup.md` with these exact operations:

1. Open `http://NAS_IP:9981`, finish the first-run wizard and create an administrator plus a streaming user.
2. Under Configuration → DVB Inputs → Networks, add **IPTV Automatic Network** with URL `http://controller:8000/tvheadend/channels.m3u`; enable scanning.
3. After three services appear, use Configuration → DVB Inputs → Services → Map Services → Map All. Set numbers and names to 1/My, 2/Kids, 3/Relax.
4. Under Configuration → Channel / EPG → EPG Grabber Modules, enable **External XMLTV**. Confirm socket `/var/lib/tvheadend/epggrab/xmltv.sock`; the shared volume exposes it to the controller as `/tvh/epggrab/xmltv.sock`.
5. Map XMLTV IDs `my`, `kids`, `relax` to their Tvheadend channels if names are not matched automatically.
6. Open `http://NAS_IP:9982/playlist` in the Android TV IPTV player and verify all three channels.

Run: `python -m pytest tests/test_tvheadend.py tests/test_epg.py -q`  
Expected: PASS.

- [ ] **Step 4: Commit Tvheadend integration**

```bash
git add src/iptv_manager/tvheadend.py docs/tvheadend-setup.md tests/test_tvheadend.py
git commit -m "feat: integrate three channels with Tvheadend"
```

---

### Task 9: Authenticated API, stream endpoints and application lifecycle

**Files:**
- Create: `src/iptv_manager/config.py`
- Create: `src/iptv_manager/web.py`
- Test: `tests/test_web.py`

**Interfaces:**
- Produces: FastAPI `create_app(settings, repo, supervisor, hub, preparation)`.
- Endpoints: `/health`, `/streams/{channel}`, `/tvheadend/channels.m3u`, `/api/channels`, `/api/channels/{channel}/sources`, `/api/sources/{source}/enabled`, `/api/channels/{channel}/media`, `/api/media/{item}/status`, `/api/channels/{channel}/queue`, `/api/channels/{channel}/now`, `/api/status`, `/api/system`, `/api/jobs/prepare`, `/api/channels/{channel}/control`.
- `/health`, internal M3U and streams are unauthenticated on the private Docker network; every `/api/*` route and the web panel use HTTP Basic authentication.

- [ ] **Step 1: Write failing API tests**

```python
# tests/test_web.py
from fastapi.testclient import TestClient
from base64 import b64encode
from unittest.mock import Mock
from iptv_manager.config import Settings
from iptv_manager.web import create_app


def auth():
    return {"Authorization":"Basic "+b64encode(b"admin:secret").decode()}

def client(repo,tmp_path):
    settings = Settings(admin_user="admin",admin_password="secret",data_dir=tmp_path,tvh_admin_url="http://tvh:9981",tvh_stream_url="http://nas:9982")
    app = create_app(settings,repo,Mock(),Mock(),Mock())
    return TestClient(app)

def test_health_is_public(repo,tmp_path):
    assert client(repo,tmp_path).get("/health").json() == {"status":"ok"}

def test_api_requires_password(repo,tmp_path):
    assert client(repo,tmp_path).get("/api/channels").status_code == 401

def test_channels_and_playlist(repo,tmp_path):
    api = client(repo,tmp_path)
    assert len(api.get("/api/channels",headers=auth()).json()) == 3
    playlist = api.get("/tvheadend/channels.m3u")
    assert playlist.status_code == 200
    assert playlist.text.count("#EXTINF") == 3

def test_rejects_unknown_channel_control(repo,tmp_path):
    response = client(repo,tmp_path).post("/api/channels/unknown/control",json={"action":"restart"},headers=auth())
    assert response.status_code == 404
```

Run: `python -m pytest tests/test_web.py -q`  
Expected: FAIL because settings and web application are absent.

- [ ] **Step 2: Implement validated settings**

```python
# src/iptv_manager/config.py
from pathlib import Path
from pydantic_settings import BaseSettings,SettingsConfigDict

class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="IPTV_",env_file=".env",extra="ignore")
    admin_user: str = "admin"
    admin_password: str = "change-me"
    data_dir: Path = Path("/data")
    media_dir: Path = Path("/media")
    timezone: str = "Europe/Saratov"
    encoder: str = "qsv"
    tvh_admin_url: str = "http://tvheadend:9981"
    tvh_stream_url: str = "http://localhost:9982"
    tvh_xmltv_socket: str = "/tvh/epggrab/xmltv.sock"
    cookie_file: Path | None = None
    min_free_bytes: int = 5*1024**3
    stall_timeout: float = 15
```

- [ ] **Step 3: Implement API, streaming response and control actions**

```python
# src/iptv_manager/web.py
import asyncio
import secrets
from fastapi import Depends,FastAPI,HTTPException
from fastapi.responses import PlainTextResponse,StreamingResponse
from fastapi.security import HTTPBasic,HTTPBasicCredentials
from pydantic import BaseModel
from iptv_manager.scheduling import locate_cyclic,locate_entry
from iptv_manager.tvheadend import CHANNELS,render_input_playlist

security = HTTPBasic()
class SourceInput(BaseModel):
    kind: str
    url: str
class ControlInput(BaseModel):
    action: str
class EnabledInput(BaseModel):
    enabled: bool
class MediaStatusInput(BaseModel):
    status: str
class QueueInput(BaseModel):
    item_ids: list[str]

def create_app(settings,repo,supervisor,hub,preparation):
    app = FastAPI(title="Local IPTV Manager")

    def require_auth(credentials: HTTPBasicCredentials=Depends(security)):
        valid = secrets.compare_digest(credentials.username,settings.admin_user) and secrets.compare_digest(credentials.password,settings.admin_password)
        if not valid:
            raise HTTPException(401,"Invalid credentials",{"WWW-Authenticate":"Basic"})

    @app.get("/health")
    def health(): return {"status":"ok"}

    @app.get("/tvheadend/channels.m3u")
    def playlist(): return PlainTextResponse(render_input_playlist("http://controller:8000"),media_type="audio/x-mpegurl")

    @app.get("/streams/{channel}")
    async def stream(channel: str):
        if channel not in {c[0] for c in CHANNELS}:
            raise HTTPException(404)
        queue = await hub.subscribe(channel)
        async def body():
            try:
                while True:
                    yield await queue.get()
            finally:
                await hub.unsubscribe(channel,queue)
        return StreamingResponse(body(),media_type="video/mp2t")

    @app.get("/api/channels",dependencies=[Depends(require_auth)])
    def channels(): return [c.__dict__ for c in repo.list_channels()]

    @app.get("/api/channels/{channel}/sources",dependencies=[Depends(require_auth)])
    def sources(channel: str): return [s.__dict__ for s in repo.list_sources(channel,enabled_only=False)]

    @app.post("/api/channels/{channel}/sources",dependencies=[Depends(require_auth)])
    def add_source(channel: str,source: SourceInput):
        from iptv_manager.domain import SourceSpec
        if channel not in {c[0] for c in CHANNELS}:
            raise HTTPException(404)
        source_id = repo.add_source(SourceSpec(None,channel,source.kind,source.url,True,0))
        return {"id":source_id}

    @app.post("/api/sources/{source_id}/enabled",dependencies=[Depends(require_auth)])
    def enable_source(source_id: int,command: EnabledInput):
        repo.set_source_enabled(source_id,command.enabled)
        return {"id":source_id,"enabled":command.enabled}

    @app.get("/api/channels/{channel}/media",dependencies=[Depends(require_auth)])
    def media(channel: str): return [item.__dict__ | {"path":str(item.path)} for item in repo.list_ready_media(channel)]

    @app.post("/api/media/{item_id}/status",dependencies=[Depends(require_auth)])
    def media_status(item_id: str,command: MediaStatusInput):
        repo.set_media_status(item_id,command.status)
        return {"id":item_id,"status":command.status}

    @app.post("/api/channels/{channel}/queue",dependencies=[Depends(require_auth)])
    def reorder(channel: str,command: QueueInput):
        if channel not in {c[0] for c in CHANNELS}:
            raise HTTPException(404)
        repo.reorder_media(channel,command.item_ids)
        return {"channel":channel,"item_ids":command.item_ids}

    @app.get("/api/system",dependencies=[Depends(require_auth)])
    def system():
        import shutil
        disk = shutil.disk_usage(settings.data_dir)
        cache = settings.data_dir/"cache"
        cache_bytes = sum(path.stat().st_size for path in cache.rglob("*") if path.is_file()) if cache.exists() else 0
        return {"disk":{"total":disk.total,"used":disk.used,"free":disk.free},"cache_bytes":cache_bytes,"events":repo.list_events(limit=100)}

    @app.get("/api/status",dependencies=[Depends(require_auth)])
    def status(): return {key:supervisor.status(key) for key,_,_ in CHANNELS}

    @app.post("/api/jobs/prepare",dependencies=[Depends(require_auth)])
    async def prepare():
        from datetime import datetime
        from zoneinfo import ZoneInfo
        now = datetime.now(ZoneInfo(settings.timezone))
        next_start = now.replace(hour=6,minute=0,second=0,microsecond=0)
        if next_start <= now:
            from datetime import timedelta
            next_start += timedelta(days=1)
        results = await asyncio.to_thread(preparation.prepare_all,next_start)
        return {channel:({"status":"ok","entries":len(result.entries)} if hasattr(result,"entries") else {"status":"error","error":str(result)}) for channel,result in results.items()}

    @app.post("/api/channels/{channel}/control",dependencies=[Depends(require_auth)])
    async def control(channel: str,command: ControlInput):
        if channel not in {c[0] for c in CHANNELS}:
            raise HTTPException(404)
        if command.action not in {"start","stop","restart"}:
            raise HTTPException(422,"action must be start, stop or restart")
        if command.action == "stop":
            await supervisor.stop(channel)
        else:
            await supervisor.restart(channel)
        return supervisor.status(channel)
    return app
```

Run: `python -m pytest tests/test_web.py -q`  
Expected: all API tests PASS. Add `pid` to the supervisor test double or use a real `ChannelSupervisor` so `/api/status` serialization is explicit.

- [ ] **Step 4: Add now/next endpoint**

```python
# insert in create_app in src/iptv_manager/web.py
    @app.get("/api/channels/{channel}/now",dependencies=[Depends(require_auth)])
    def now_playing(channel: str):
        from datetime import datetime
        from zoneinfo import ZoneInfo
        now = datetime.now(ZoneInfo(settings.timezone))
        program = repo.latest_program(channel,now)
        if not program:
            return {"current":None,"next":None}
        try:
            current,_ = locate_entry(program,now)
        except LookupError:
            current,_ = locate_cyclic(program,now)
        index = program.entries.index(current)
        following = program.entries[(index+1)%len(program.entries)]
        return {"current":{"title":current.title,"item_id":current.item_id},"next":{"title":following.title,"item_id":following.item_id}}
```

Run: `python -m pytest tests/test_web.py -q`  
Expected: PASS, including a new test that stores a program and asserts current/next titles.

- [ ] **Step 5: Commit API**

```bash
git add src/iptv_manager/config.py src/iptv_manager/web.py tests/test_web.py
git commit -m "feat: expose authenticated IPTV management API"
```

---

### Task 10: Functional Russian web panel

**Files:**
- Create: `src/iptv_manager/templates/base.html`
- Create: `src/iptv_manager/templates/dashboard.html`
- Create: `src/iptv_manager/static/app.css`
- Create: `src/iptv_manager/static/app.js`
- Modify: `src/iptv_manager/web.py`
- Test: `tests/test_web.py`

**Interfaces:**
- Consumes: all `/api` endpoints from Task 9.
- Produces: `/` dashboard with channel tabs, source form, media/queue state, now/next, stream state, preparation button, channel start/stop/restart and M3U link.

- [ ] **Step 1: Invoke the UI design skill before producing the panel**

Use `musepool:musepool` for the 2D web UI direction. Keep the panel compact and operational rather than marketing-like; no account registration, external fonts or third-party JavaScript.

- [ ] **Step 2: Write failing dashboard test**

```python
# append to tests/test_web.py
def test_dashboard_contains_channel_controls(repo,tmp_path):
    response = client(repo,tmp_path).get("/",headers=auth())
    assert response.status_code == 200
    assert "My" in response.text and "Kids" in response.text and "Relax" in response.text
    assert 'data-action="prepare"' in response.text
    assert "/static/app.js" in response.text
```

Run: `python -m pytest tests/test_web.py::test_dashboard_contains_channel_controls -q`  
Expected: FAIL with 404 for `/`.

- [ ] **Step 3: Add the dashboard template and styles**

```html
<!-- src/iptv_manager/templates/base.html -->
<!doctype html>
<html lang="ru">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width,initial-scale=1">
  <title>Менеджер эфира</title>
  <link rel="stylesheet" href="/static/app.css">
</head>
<body>{% block content %}{% endblock %}<script src="/static/app.js"></script></body>
</html>
```

```html
<!-- src/iptv_manager/templates/dashboard.html -->
{% extends "base.html" %}
{% block content %}
<header><div><p class="eyebrow">TVHEADEND / NAS</p><h1>Менеджер эфира</h1></div><button data-action="prepare">Подготовить программу</button></header>
<nav aria-label="Каналы">
  <button data-channel="my" class="active">01 · My</button>
  <button data-channel="kids">02 · Kids</button>
  <button data-channel="relax">03 · Relax</button>
</nav>
<main>
  <section class="hero"><div><span id="stream-state">Проверка потока…</span><h2 id="now-title">Загрузка…</h2><p id="next-title"></p></div><div class="controls"><button data-control="start">Старт</button><button data-control="stop">Стоп</button><button data-control="restart">Перезапуск</button></div></section>
  <section><h3>Добавить источник</h3><form id="source-form"><select name="kind"><option value="youtube_video">YouTube: ролик</option><option value="youtube_playlist">YouTube: плейлист</option><option value="youtube_channel">YouTube: канал</option><option value="vk_video">VK Video: ролик</option><option value="local">Локальная папка</option></select><input name="url" required placeholder="https://… или /media/My"><button>Добавить</button></form></section>
  <section><h3>Источники</h3><div id="sources"></div></section>
  <section><h3>Очередь</h3><div id="media"></div></section>
  <section><h3>Диагностика</h3><pre id="status">Загрузка…</pre><pre id="system"></pre><a href="{{ playlist_url }}">Открыть M3U-плейлист</a></section>
</main>
<div id="toast" role="status"></div>
{% endblock %}
```

```css
/* src/iptv_manager/static/app.css */
:root{font-family:Inter,system-ui,sans-serif;color:#ecf2f0;background:#0d1413;color-scheme:dark}body{margin:0;max-width:1180px;margin:auto;padding:32px}header,.hero{display:flex;justify-content:space-between;align-items:center;gap:24px}header{margin-bottom:32px}.eyebrow{color:#79a69b;letter-spacing:.14em}nav{display:flex;gap:8px;margin-bottom:20px}button,input,select{font:inherit;padding:11px 14px;border:1px solid #344a44;border-radius:8px;background:#182421;color:#ecf2f0}button{cursor:pointer}button:hover,.active{border-color:#75d7b6;background:#203b32}section{padding:22px;margin-bottom:16px;border:1px solid #293b36;border-radius:14px;background:#131d1a}form{display:grid;grid-template-columns:240px 1fr auto;gap:10px}#stream-state{color:#75d7b6}pre{white-space:pre-wrap;color:#b6c7c1}#toast{position:fixed;right:24px;bottom:24px;background:#d8f5e9;color:#10231b;padding:12px;border-radius:8px;opacity:0}#toast.show{opacity:1}@media(max-width:700px){body{padding:16px}header,.hero{align-items:flex-start;flex-direction:column}form{grid-template-columns:1fr}nav{overflow:auto}}
```

- [ ] **Step 4: Implement panel behavior**

```javascript
// src/iptv_manager/static/app.js
let channel = "my";
const toast = message => { const el=document.querySelector("#toast"); el.textContent=message; el.classList.add("show"); setTimeout(()=>el.classList.remove("show"),2500); };
async function api(path,options={}) { const response=await fetch(path,{headers:{"Content-Type":"application/json"},...options}); if(!response.ok) throw new Error(await response.text()); return response.json(); }
async function refresh() {
  const [now,status,sources,media,system]=await Promise.all([api(`/api/channels/${channel}/now`),api("/api/status"),api(`/api/channels/${channel}/sources`),api(`/api/channels/${channel}/media`),api("/api/system")]);
  document.querySelector("#now-title").textContent=now.current?`Сейчас: ${now.current.title}`:"Нет программы";
  document.querySelector("#next-title").textContent=now.next?`Далее: ${now.next.title}`:"";
  document.querySelector("#stream-state").textContent=status[channel].streaming?"Поток активен":"Поток отсутствует";
  document.querySelector("#status").textContent=JSON.stringify(status[channel],null,2);
  document.querySelector("#system").textContent=`Свободно: ${Math.round(system.disk.free/1024**3)} ГБ · Кэш: ${Math.round(system.cache_bytes/1024**3)} ГБ\n${system.events.map(e=>`${e.created_at} ${e.kind}: ${e.message}`).join("\n")}`;
  const sourceRoot=document.querySelector("#sources");sourceRoot.replaceChildren();
  sources.forEach(source=>{const row=document.createElement("div");const label=document.createElement("span");label.textContent=`${source.kind} — ${source.url}`;const button=document.createElement("button");button.textContent=source.enabled?"Отключить":"Включить";button.addEventListener("click",async()=>{await api(`/api/sources/${source.id}/enabled`,{method:"POST",body:JSON.stringify({enabled:!source.enabled})});await refresh();});row.append(label,button);sourceRoot.append(row);});
  const mediaRoot=document.querySelector("#media");mediaRoot.replaceChildren();
  media.forEach((item,index)=>{const row=document.createElement("div");const label=document.createElement("span");label.textContent=`${index+1}. ${item.title} (${Math.round(item.duration)} с)`;const up=document.createElement("button");up.textContent="Выше";up.disabled=index===0;up.addEventListener("click",async()=>{const ids=media.map(x=>x.id);[ids[index-1],ids[index]]=[ids[index],ids[index-1]];await api(`/api/channels/${channel}/queue`,{method:"POST",body:JSON.stringify({item_ids:ids})});await refresh();});const exclude=document.createElement("button");exclude.textContent="Исключить";exclude.addEventListener("click",async()=>{await api(`/api/media/${item.id}/status`,{method:"POST",body:JSON.stringify({status:"excluded"})});await refresh();});row.append(label,up,exclude);mediaRoot.append(row);});
}
document.querySelectorAll("[data-channel]").forEach(button=>button.addEventListener("click",()=>{channel=button.dataset.channel;document.querySelectorAll("[data-channel]").forEach(b=>b.classList.toggle("active",b===button));refresh().catch(error=>toast(error.message));}));
document.querySelector("#source-form").addEventListener("submit",async event=>{event.preventDefault();const data=Object.fromEntries(new FormData(event.target));await api(`/api/channels/${channel}/sources`,{method:"POST",body:JSON.stringify(data)});event.target.reset();await refresh();});
document.querySelectorAll("[data-control]").forEach(button=>button.addEventListener("click",async()=>{await api(`/api/channels/${channel}/control`,{method:"POST",body:JSON.stringify({action:button.dataset.control})});await refresh();}));
document.querySelector('[data-action="prepare"]').addEventListener("click",async()=>{toast("Подготовка запущена");await api("/api/jobs/prepare",{method:"POST"});await refresh();});
refresh().catch(error=>toast(error.message));setInterval(()=>refresh().catch(()=>{}),10000);
```

- [ ] **Step 5: Mount templates/static files and run tests**

Add to `create_app` before returning:

```python
    from fastapi.staticfiles import StaticFiles
    from fastapi.templating import Jinja2Templates
    from fastapi import Request
    from pathlib import Path
    package_dir = Path(__file__).parent
    app.mount("/static",StaticFiles(directory=package_dir/"static"),name="static")
    templates = Jinja2Templates(directory=package_dir/"templates")
    @app.get("/",dependencies=[Depends(require_auth)])
    def dashboard(request: Request):
        return templates.TemplateResponse(request,"dashboard.html",{"playlist_url":f"{settings.tvh_stream_url}/playlist"})
```

Run: `python -m pytest tests/test_web.py -q`  
Expected: dashboard and existing API tests PASS. Then exercise add-source, prepare and each control in a browser against mocked services; no button may be inert.

- [ ] **Step 6: Commit web panel**

```bash
git add src/iptv_manager/templates src/iptv_manager/static src/iptv_manager/web.py tests/test_web.py
git commit -m "feat: add Russian broadcast management panel"
```

---

### Task 11: Docker Compose, QSV diagnostics and operator documentation

**Files:**
- Create: `Dockerfile`
- Create: `compose.yaml`
- Create: `.env.example`
- Create: `scripts/check_qsv.sh`
- Create: `README.md`
- Modify: `pyproject.toml`

**Interfaces:**
- Produces: `docker compose up --build -d`, controller on `http://NAS_IP:8080`, Tvheadend on ports 9981/9982.
- Controller command starts nightly scheduler and all three supervisors; shutdown stops scheduler and child FFmpeg processes.

- [ ] **Step 1: Add production image and Compose configuration**

```dockerfile
# Dockerfile
FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg vainfo libmfx1 intel-media-va-driver && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY pyproject.toml ./
COPY src ./src
COPY scripts ./scripts
RUN pip install --no-cache-dir .
RUN mkdir -p /data /media && chown -R 1000:1000 /app /data
USER 1000:1000
EXPOSE 8000
CMD ["python","-m","iptv_manager"]
```

```yaml
# compose.yaml
services:
  controller:
    build: .
    environment:
      IPTV_ADMIN_USER: ${ADMIN_USER:?Set ADMIN_USER}
      IPTV_ADMIN_PASSWORD: ${ADMIN_PASSWORD:?Set ADMIN_PASSWORD}
      IPTV_TIMEZONE: ${TZ:-Europe/Saratov}
      IPTV_ENCODER: ${IPTV_ENCODER:-qsv}
      IPTV_TVH_STREAM_URL: http://${LAN_IP:?Set LAN_IP}:9982
      TZ: ${TZ:-Europe/Saratov}
    volumes:
      - ./data:/data
      - ${MEDIA_ROOT:?Set MEDIA_ROOT}:/media:ro
      - tvheadend_config:/tvh
    devices:
      - /dev/dri:/dev/dri
    group_add:
      - ${VIDEO_GID:?Set VIDEO_GID}
      - ${RENDER_GID:?Set RENDER_GID}
    ports:
      - ${LAN_IP}:8080:8000
    expose:
      - "8000"
    cap_drop: [ALL]
    security_opt: [no-new-privileges:true]
    restart: unless-stopped
    healthcheck:
      test: ["CMD","python","-c","import urllib.request;urllib.request.urlopen('http://localhost:8000/health')"]
      interval: 30s
      timeout: 5s
      retries: 3
  tvheadend:
    image: ghcr.io/tvheadend/tvheadend:latest
    environment:
      TZ: ${TZ:-Europe/Saratov}
    volumes:
      - tvheadend_config:/var/lib/tvheadend
    ports:
      - ${LAN_IP}:9981:9981
      - ${LAN_IP}:9982:9982
    depends_on:
      controller:
        condition: service_healthy
    restart: unless-stopped
    healthcheck:
      test: ["CMD","wget","-O","-","-q","http://localhost:9981/ping"]
      interval: 30s
      timeout: 5s
      retries: 3
volumes:
  tvheadend_config:
```

```dotenv
# .env.example
LAN_IP=192.168.1.10
ADMIN_USER=admin
ADMIN_PASSWORD=replace-with-a-long-random-password
MEDIA_ROOT=/volume1/iptv-media
TZ=Europe/Saratov
VIDEO_GID=44
RENDER_GID=109
IPTV_ENCODER=qsv
```

- [ ] **Step 2: Add the executable module and clean lifespan**

Create `src/iptv_manager/__main__.py` with this complete startup:

```python
import asyncio
from datetime import datetime,timedelta
from zoneinfo import ZoneInfo
import uvicorn
from iptv_manager.config import Settings
from iptv_manager.domain import SourceSpec
from iptv_manager.media import LocalScanner,MediaValidator
from iptv_manager.preparation import PreparationService,start_nightly_scheduler
from iptv_manager.repository import Repository
from iptv_manager.sources import DownloadService,YtDlpGateway
from iptv_manager.stream_hub import StreamHub
from iptv_manager.supervisor import ChannelSupervisor
from iptv_manager.web import create_app

class ProgramProvider:
    def __init__(self,repo,timezone_name): self.repo,self.zone=repo,ZoneInfo(timezone_name)
    def now(self): return datetime.now(self.zone)
    def latest(self,channel,now): return self.repo.latest_program(channel,now)

async def main():
    settings=Settings()
    settings.data_dir.mkdir(parents=True,exist_ok=True)
    repo=Repository(settings.data_dir/"db"/"manager.db")
    repo.path.parent.mkdir(parents=True,exist_ok=True)
    repo.init_schema()
    for key,name,number in (("my","My",1),("kids","Kids",2),("relax","Relax",3)):
        local_url=str(settings.media_dir/name)
        if not any(s.kind=="local" and s.url==local_url for s in repo.list_sources(key)):
            repo.add_source(SourceSpec(None,key,"local",local_url,True,0))
    validator=MediaValidator()
    gateway=YtDlpGateway(settings.data_dir/"cache",settings.cookie_file)
    downloads=DownloadService(repo,gateway,validator,settings.data_dir/"quarantine")
    preparation=PreparationService(repo,downloads,LocalScanner(validator),validator,
        settings.data_dir/"normalized",settings.min_free_bytes,settings.tvh_xmltv_socket)
    zone=ZoneInfo(settings.timezone)
    def next_start_at():
        now=datetime.now(zone)
        target=now.replace(hour=6,minute=0,second=0,microsecond=0)
        return target if target>now else target+timedelta(days=1)
    scheduler=start_nightly_scheduler(preparation,settings.timezone,next_start_at)
    hub=StreamHub()
    supervisor=ChannelSupervisor(hub,settings.data_dir/"schedules",settings.encoder,settings.stall_timeout)
    provider=ProgramProvider(repo,settings.timezone)
    supervisor.program_provider=provider
    await asyncio.gather(*(supervisor.start(channel) for channel in ("my","kids","relax")))
    app=create_app(settings,repo,supervisor,hub,preparation)
    server=uvicorn.Server(uvicorn.Config(app,host="0.0.0.0",port=8000,log_level="info"))
    try:
        await server.serve()
    finally:
        scheduler.shutdown(wait=False)
        await asyncio.gather(*(supervisor.stop(c) for c in ("my","kids","relax")))
        workers = list(supervisor.worker_tasks.values())
        for worker in workers:
            worker.cancel()
        await asyncio.gather(*workers,return_exceptions=True)

if __name__ == "__main__":
    asyncio.run(main())
```

Add `tests/test_main.py` to assert with mocked services that exactly three worker tasks are created and `scheduler.shutdown(wait=False)` plus all three supervisor stops run during shutdown.

- [ ] **Step 3: Add QSV diagnostic script**

```sh
# scripts/check_qsv.sh
#!/bin/sh
set -eu
set -- /dev/dri/renderD*
test -r "$1"
ffmpeg -hide_banner -hwaccels
ffmpeg -hide_banner -encoders | grep h264_qsv
ffmpeg -v error -re -f lavfi -i testsrc2=size=1280x720:rate=25 -t 3 -c:v h264_qsv -global_quality 23 -f mpegts /tmp/qsv-check.ts
test -s /tmp/qsv-check.ts
rm /tmp/qsv-check.ts
echo "QSV encode OK"
```

Run on NAS: `docker compose exec controller sh /app/scripts/check_qsv.sh`  
Expected: `QSV encode OK`; if it fails, do not silently switch to software. Fix device/GID/driver mapping or set `IPTV_ENCODER=software` explicitly for diagnosis.

- [ ] **Step 4: Write operator README**

Include exact commands:

```bash
cp .env.example .env
set -a
. ./.env
set +a
mkdir -p data
mkdir -p "$MEDIA_ROOT/My" "$MEDIA_ROOT/Kids" "$MEDIA_ROOT/Relax"
getent group video
getent group render
docker compose up --build -d
docker compose ps
docker compose logs --tail=100 controller
```

Document first-run Tvheadend setup via `docs/tvheadend-setup.md`, source examples for YouTube and VK, local media paths, manual preparation, M3U URL, software diagnostic mode, disk behavior, backup of `data/` and the Tvheadend volume, and the prohibition on exposing ports to the internet.

- [ ] **Step 5: Validate Compose and commit deployment**

Run: `docker compose config -q`  
Expected: no output and exit 0 with a populated local `.env`.

Run: `docker compose build controller`  
Expected: image builds and imports `iptv_manager` successfully.

```bash
git add Dockerfile compose.yaml .env.example README.md scripts src/iptv_manager/__main__.py pyproject.toml
git commit -m "feat: deploy controller and Tvheadend with Docker Compose"
```

---

### Task 12: End-to-end smoke tests and NAS acceptance

**Files:**
- Create: `scripts/generate_samples.py`
- Create: `scripts/smoke_test.py`
- Test: `tests/test_smoke.py`
- Modify: `README.md`

**Interfaces:**
- Produces: reproducible local three-channel smoke environment without external downloads; real YouTube/VK checks use user-supplied authorized URLs separately.
- Acceptance covers exact schedules, validation, independent restart, recovery, M3U, XMLTV, QSV and web status.

- [ ] **Step 1: Add sample generator and failing smoke test**

```python
# scripts/generate_samples.py
import subprocess
from pathlib import Path

root=Path("samples")
for channel,color in (("My","blue"),("Kids","green"),("Relax","purple")):
    folder=root/channel
    folder.mkdir(parents=True,exist_ok=True)
    for index in range(2):
        output=folder/f"sample-{index}.mp4"
        subprocess.run(["ffmpeg","-y","-v","error","-f","lavfi","-i",f"testsrc2=size=640x360:rate=25","-f","lavfi","-i",f"sine=frequency={440+index*110}","-t","3","-vf",f"drawbox=c={color}:t=fill,drawtext=text='{channel} {index+1}':fontcolor=white:fontsize=36:x=20:y=20","-c:v","libx264","-c:a","aac","-shortest",str(output)],check=True)
print(root.resolve())
```

```python
# tests/test_smoke.py
from datetime import datetime,timezone
from pathlib import Path
from iptv_manager.domain import MediaItem
from iptv_manager.ffmpeg import build_ffconcat
from iptv_manager.scheduling import build_program,remaining_entries


def test_generated_program_can_be_rendered_for_ffmpeg(tmp_path):
    items=[MediaItem("a","my","A",tmp_path/"a.mp4",3,"local"),MediaItem("b","my","B",tmp_path/"b.mp4",3,"local")]
    start=datetime(2026,12,20,6,tzinfo=timezone.utc)
    program=build_program("my",items,start)
    text=build_ffconcat(remaining_entries(program,start))
    assert text.count("file '") == 28_800
    assert text.count("inpoint") == 28_800
```

Run: `python -m pytest tests/test_smoke.py -q`  
Expected: PASS; this catches repeat-list generation errors before launching real FFmpeg.

- [ ] **Step 2: Add executable smoke checker**

```python
# scripts/smoke_test.py
import json
import urllib.request

base="http://localhost:8080"
for channel in ("my","kids","relax"):
    with urllib.request.urlopen(f"{base}/streams/{channel}",timeout=20) as response:
        data=response.read(188*7)
        assert len(data)==188*7,(channel,len(data))
        assert all(packet==0x47 for packet in data[::188]),channel
        print(channel,"MPEG-TS sync OK")
with urllib.request.urlopen(f"{base}/tvheadend/channels.m3u",timeout=5) as response:
    playlist=response.read().decode()
    assert playlist.count("#EXTINF")==3
print("M3U OK")
```

Run in a software-encoded smoke deployment: `IPTV_ENCODER=software docker compose up --build -d`  
Then: `python scripts/smoke_test.py`  
Expected: each channel prints `MPEG-TS sync OK`, followed by `M3U OK`.

- [ ] **Step 3: Test independent failure and wall-clock recovery**

1. Start three sample channels and record their current titles from `/api/channels/{channel}/now`.
2. Freeze only the Kids FFmpeg process with this container-side Python command:

```bash
docker compose exec controller python -c 'import os,signal,pathlib; targets=[]
for entry in pathlib.Path("/proc").iterdir():
    if entry.name.isdigit():
        try: cmd=(entry/"cmdline").read_bytes().decode(errors="ignore")
        except OSError: continue
        if "ffmpeg" in cmd and "kids.ffconcat" in cmd: targets.append(int(entry.name))
assert len(targets)==1,targets
os.kill(targets[0],signal.SIGSTOP)
print("Frozen Kids FFmpeg PID",targets[0])'
```
3. Verify the Kids watchdog terminates and restarts it after 15 seconds while My and Relax continue returning MPEG-TS sync packets.
4. Run `docker compose restart controller` after at least 30 seconds of playback.
5. Compare the new current item and elapsed offset with wall time; playback must not restart at the first item.
6. Stop any development/smoke containers after validation: `docker compose down`.

Expected: only the affected worker restarts; recovery position differs from the program start by the actual elapsed wall time.

- [ ] **Step 4: Test validation, sources and nightly boundary**

1. Put a text file renamed as `broken.mp4` into `samples/My` and run manual preparation; confirm it is rejected and the original remains unchanged.
2. Add one authorized YouTube URL and one authorized VK URL through the panel; run preparation and confirm no duplicate download on the second run.
3. Use a short test program with a mocked clock at 05:59:59 and 06:00:00; assert atomically switched program IDs.
4. Confirm XMLTV contains current/next entries and Tvheadend displays them on the correct channels.
5. Fill the cache path to the configured free-space threshold in a disposable test volume; assert downloads stop while current streams continue.

Expected: all failures are visible in the panel, no invalid item enters a program, and current playback is never interrupted by preparation.

- [ ] **Step 5: Run hardware and Android TV acceptance on the actual NAS**

Run:

```bash
docker compose exec controller sh /app/scripts/check_qsv.sh
python scripts/smoke_test.py
docker stats
```

Verify three simultaneous QSV encodes, acceptable CPU/GPU load and temperature, all three channels in the Android TV player, channel numbers 1/2/3, current/next EPG, LAN-only access and working administrator authentication. Record actual NAS model, CPU, FFmpeg version and player used in `README.md` under “Проверено у владельца”.

- [ ] **Step 6: Run the full verification suite and commit**

Run: `python -m pytest -q`  
Expected: all tests PASS with no skipped unit tests; environment-only hardware tests may be explicitly marked and reported separately.

Run: `docker compose config -q`  
Expected: exit 0.

```bash
git add scripts tests/test_smoke.py README.md
git commit -m "test: verify three-channel IPTV operation end to end"
```

---

## Plan Self-Review Notes

- The schedule tests explicitly cover short, long and empty queues, clipped final items, leftover rotation, cyclic fallback and wall-clock offsets.
- Download tests never contact YouTube or VK; only explicit owner-authorized URLs are used during NAS acceptance.
- Stream health is based on bytes progressing through `StreamHub`, not merely a live PID. Every worker owns a separate process and watchdog.
- The internal hub continues consuming FFmpeg even with no Tvheadend subscriber, so idle viewers do not look like a stalled stream.
- Tvheadend requires a documented one-time service/channel mapping; no undocumented private Tvheadend API is assumed.
- XMLTV is written to Tvheadend’s external XMLTV Unix socket on the shared configuration volume.
- QSV failure remains visible; software mode is a deliberate diagnostic configuration.
- The web panel is a management interface, not a custom Android TV application.
- Real deployment validation cannot be completed on the development machine: QSV, NAS permissions and Android TV playback must pass on the owner’s equipment before the system is called production-ready.
