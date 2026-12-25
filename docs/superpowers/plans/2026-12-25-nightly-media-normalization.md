# Nightly Media Normalization Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use `superpowers:executing-plans` to implement this plan task-by-task in the current session. Do not dispatch subagents. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Перенести актуальную NAS-версию в Git `main`, добавить ночное обслуживание в 04:00 и устойчивый кэш H.264/AAC с нормализацией громкости −23 LUFS и пиками не выше −1 dBTP.

**Architecture:** Существующий `PreparationService` остаётся владельцем последовательной подготовки и программ. Новый `MediaNormalizer` отвечает только за преобразование одного `MediaItem`, двухпроходный звук и атомарный кэш; `NightlyMaintenance` координирует остановку supervisor, подготовку в worker-потоке и гарантированный перезапуск каналов в основном event loop.

**Tech Stack:** Python 3.12, FFmpeg/ffprobe с QSV, yt-dlp, APScheduler AsyncIOScheduler, asyncio, pytest.

## Global Constraints

- Работа выполняется в `C:\Users\Admin\Documents\kimi\tasks\2026-12-25\18-39-12-ade03454\AI-TV-github`, ветка `main`; субагенты не используются.
- Источник базовой синхронизации: `C:\Users\Admin\Documents\kimi\tasks\2026-12-25\18-39-12-ade03454\AI-TV-nas`; рабочий NAS и его контейнеры не изменяются.
- Не переносить `.git`, `__pycache__`, `.pyc` и `docs/audit-2026-12-24.md`; утверждённый design spec не перезаписывать.
- Ночная подготовка запускается в 04:00 по `IPTV_TIMEZONE`, использует только `prepare_cached()` и не скачивает новые видео.
- Целевой звук: −23 LUFS, −1 dBTP, LRA 11 LU, AAC 48 kHz stereo 128 kbit/s; финальный limiter без auto-level.
- Видео результата: H.264, не выше 1920×1080, исходный fps; не-H.264 кодируется `h264_qsv -q:v 23 -preset medium -g 50`.
- Программный входной декодер ограничен двумя потоками, CPU filter graph — одним; скрытый fallback на libx264 запрещён.
- Оригиналы не перезаписываются; результат и sidecar применяются атомарно; `.pending` удаляется после ошибки.
- `IPTV_NORMALIZATION_TIMEOUT_SECONDS=14400` по умолчанию охватывает оба прохода одного файла; `IPTV_MIN_FREE_BYTES` проверяется перед каждым новым заданием.
- Эфирный аппаратный H.264 decode и QSV scale не входят в этот план.

---

### Task 1: Синхронизировать актуальную NAS-базу

**Files:**
- Modify: все рабочие файлы проекта, отличающиеся в `AI-TV-nas`, кроме исключений Global Constraints
- Preserve: `docs/superpowers/specs/2026-12-25-nightly-media-normalization-design.md`

**Interfaces:**
- Produces: проверяемая Git-база с curation, soak и текущим supervisor; последующие задачи изменяют только её.

- [ ] **Step 1: Скопировать актуальные файлы без служебных артефактов**

Выполнить из рабочей папки задачи:

```bash
python - <<'PY'
from pathlib import Path
import shutil

root = Path(r"C:\Users\Admin\Documents\kimi\tasks\2026-12-25\18-39-12-ade03454")
source = root / "AI-TV-nas"
target = root / "AI-TV-github"
for path in source.rglob("*"):
    relative = path.relative_to(source)
    if ".git" in relative.parts or "__pycache__" in relative.parts:
        continue
    if path.suffix == ".pyc" or relative.as_posix() == "docs/audit-2026-12-24.md":
        continue
    if path.is_file():
        destination = target / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, destination)
PY
git -C "C:/Users/Admin/Documents/kimi/tasks/2026-12-25/18-39-12-ade03454/AI-TV-github" status --short
```

Expected: изменены исходники, тесты, compose и документация NAS; `.pyc`, audit и служебные каталоги отсутствуют в `git status`.

- [ ] **Step 2: Запустить базовый регрессионный прогон**

Run: `python -m pytest -q`
Expected: все перенесённые тесты PASS. Если среда сообщает только об отсутствующих зависимостях, установить проект локально командой `python -m pip install -e ".[dev]"` и повторить тот же прогон; код ради зелёного базового прогона не менять.

- [ ] **Step 3: Проверить diff и закоммитировать базу**

```bash
git diff --check
git add .
git commit -m "Sync current NAS implementation"
```

Expected: один базовый коммит; design spec предыдущего коммита остаётся в истории.

---

### Task 2: Предпочитать H.264/AAC при скачивании

**Files:**
- Modify: `src/iptv_manager/sources.py:217-276`
- Test: `tests/test_sources.py:98-117`

**Interfaces:**
- Produces: модульную константу `DOWNLOAD_FORMAT: str`, используемую только `YtDlpGateway.download()`.

- [ ] **Step 1: Добавить failing test на порядок selector и fallback**

Заменить создание gateway в `test_download_uses_actual_requested_filepath` и добавить проверки:

```python
def test_download_uses_actual_requested_filepath(tmp_path):
    cache = tmp_path / "cache"
    video = SourceVideo("https://youtu.be/film", "Film", "youtube")
    output = cache / "abc.mkv"
    ydl = Mock()
    captured = []

    def extract(url, download):
        output.parent.mkdir(parents=True, exist_ok=True)
        output.touch()
        return {"requested_downloads": [{"filepath": str(output)}]}

    ydl.extract_info.side_effect = extract
    gateway = YtDlpGateway(cache, ydl_factory=factory_for(ydl, captured))

    item = gateway.download(video, "my", 4)

    assert item.path == output
    assert item.status == "pending"
    assert item.position == 4
    assert item.id == hashlib.sha256(video.url.encode()).hexdigest()[:24]
    assert captured[0]["format"] == (
        "bestvideo[height<=1080][vcodec^=avc][fps<=30]+bestaudio[acodec^=mp4a]/"
        "bestvideo[height<=1080][vcodec^=avc]+bestaudio[acodec^=mp4a]/"
        "bestvideo[height<=1080][vcodec^=avc]+bestaudio/"
        "best[height<=1080][vcodec^=avc]/"
        "bestvideo[height<=1080]+bestaudio[acodec^=mp4a]/"
        "bestvideo[height<=1080]+bestaudio/"
        "best[height<=1080]/best"
    )
```

- [ ] **Step 2: Убедиться, что тест падает на старом selector**

Run: `python -m pytest tests/test_sources.py::test_download_uses_actual_requested_filepath -q`
Expected: FAIL на assert `captured[0]["format"]`.

- [ ] **Step 3: Задать полный selector**

Добавить в `sources.py` после импортов и использовать его в `download()`:

```python
DOWNLOAD_FORMAT = (
    "bestvideo[height<=1080][vcodec^=avc][fps<=30]+bestaudio[acodec^=mp4a]/"
    "bestvideo[height<=1080][vcodec^=avc]+bestaudio[acodec^=mp4a]/"
    "bestvideo[height<=1080][vcodec^=avc]+bestaudio/"
    "best[height<=1080][vcodec^=avc]/"
    "bestvideo[height<=1080]+bestaudio[acodec^=mp4a]/"
    "bestvideo[height<=1080]+bestaudio/"
    "best[height<=1080]/best"
)
```

В словаре `options.update()` заменить значение ключа:

```python
"format": DOWNLOAD_FORMAT,
```

- [ ] **Step 4: Прогнать тесты источников**

Run: `python -m pytest tests/test_sources.py -q`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/iptv_manager/sources.py tests/test_sources.py
git commit -m "Prefer H264 downloads with safe fallbacks"
```

---

### Task 3: Добавить видеокодек в MediaInfo

**Files:**
- Modify: `src/iptv_manager/media.py:11-55`
- Test: `tests/test_media.py:18-39`

**Interfaces:**
- Produces: `MediaInfo(duration: float, size: int, has_audio: bool, video_codec: str = "", audio_codec: str = "")`; `MediaValidator.inspect()` и `validate()` возвращают этот тип.

- [ ] **Step 1: Расширить тест probe**

```python
def test_inspect_parses_ffprobe():
    runner = Mock(return_value=completed(json.dumps(PROBE)))
    info = MediaValidator(runner=runner).inspect(Path("/film.mp4"))
    assert info == MediaInfo(duration=12.5, size=1000, has_audio=False, video_codec="h264")
    entries = runner.call_args.args[0][runner.call_args.args[0].index("-show_entries") + 1]
    assert entries == "format=duration,size:stream=codec_type,codec_name"


def test_inspect_detects_audio_codec():
    data = PROBE | {"streams": [*PROBE["streams"], {"codec_type": "audio", "codec_name": "aac"}]}
    runner = Mock(return_value=completed(json.dumps(data)))
    info = MediaValidator(runner=runner).inspect(Path("/film.mp4"))
    assert info.has_audio is True
    assert info.audio_codec == "aac"
```

- [ ] **Step 2: Проверить FAIL**

Run: `python -m pytest tests/test_media.py::test_inspect_parses_ffprobe -q`
Expected: FAIL, потому что старый `MediaInfo` не принимает `video_codec`.

- [ ] **Step 3: Реализовать codec metadata**

```python
@dataclass(frozen=True)
class MediaInfo:
    duration: float
    size: int
    has_audio: bool
    video_codec: str = ""
    audio_codec: str = ""
```

В команде ffprobe использовать:

```python
"format=duration,size:stream=codec_type,codec_name",
```

Перед return в `inspect()` добавить и вернуть codec:

```python
video = next((stream for stream in streams if stream.get("codec_type") == "video"), {})
audio = next((stream for stream in streams if stream.get("codec_type") == "audio"), {})
return MediaInfo(
    duration, size, has_audio,
    video.get("codec_name") or "", audio.get("codec_name") or "",
)
```

- [ ] **Step 4: Прогнать media tests**

Run: `python -m pytest tests/test_media.py -q`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/iptv_manager/media.py tests/test_media.py
git commit -m "Expose media video codec metadata"
```

---

### Task 4: Реализовать MediaNormalizer с двухпроходным звуком и кэшем

**Files:**
- Create: `src/iptv_manager/normalization.py`
- Create: `tests/test_normalization.py`

**Interfaces:**
- Consumes: `MediaItem`, `MediaInfo`, `MediaValidator`, `MediaValidationError` из Task 3.
- Produces: `MediaNormalizer(cache_dir: Path, validator: MediaValidator, runner=subprocess.run, timeout: int = 14400, min_free_bytes: int = 0)` и `ensure(item: MediaItem, info: MediaInfo | None = None) -> MediaItem`.

- [ ] **Step 1: Написать failing unit tests команд, кэша и ошибок**

Создать `tests/test_normalization.py`:

```python
import json
import subprocess
from pathlib import Path
from unittest.mock import Mock

import pytest

from iptv_manager.domain import MediaItem
from iptv_manager.media import MediaInfo, MediaValidationError
from iptv_manager.normalization import MediaNormalizer

LOUDNESS = json.dumps({
    "input_i": "-12.5", "input_tp": "0.5", "input_lra": "8.2",
    "input_thresh": "-22.5", "target_offset": "-0.2"
})


def completed(stderr="", code=0):
    return subprocess.CompletedProcess([], code, "", stderr)


def source(tmp_path, codec="av1", audio=True):
    path = tmp_path / "source.mkv"
    path.write_bytes(b"original")
    item = MediaItem("film", "my", "Film", path, 60, "local", has_audio=audio)
    return item, MediaInfo(60, 8, audio, codec)


def successful_runner():
    calls = []

    def run(command, **kwargs):
        calls.append(command)
        if command[-1] == "-":
            return completed(stderr="measurements\n" + LOUDNESS + "\n")
        Path(command[-1]).write_bytes(b"normalized")
        return completed()

    return Mock(side_effect=run), calls


def ready_validator():
    validator = Mock()
    validator.validate.return_value = MediaInfo(60, 10, True, "h264", "aac")
    validator.inspect.return_value = MediaInfo(60, 10, True, "h264", "aac")
    return validator


def test_av1_uses_qsv_and_two_pass_audio(tmp_path):
    item, info = source(tmp_path)
    runner, calls = successful_runner()
    normalizer = MediaNormalizer(tmp_path / "normalized", ready_validator(), runner=runner)

    result = normalizer.ensure(item, info)

    assert len(calls) == 2
    assert "-threads" in calls[0] and calls[0][calls[0].index("-threads") + 1] == "2"
    assert "-vn" in calls[0]
    output = calls[1]
    assert output[output.index("-c:v") + 1] == "h264_qsv"
    assert "h264_qsv" in output and "hwupload=extra_hw_frames=64" in output[-1] + " ".join(output)
    assert output[output.index("-filter_threads") + 1] == "1"
    audio_filter = output[output.index("-af") + 1]
    assert "I=-23:TP=-1:LRA=11" in audio_filter
    assert "measured_I=-12.5" in audio_filter
    assert "alimiter=limit=0.891250938" in audio_filter
    assert result.path.read_bytes() == b"normalized"
    assert item.path.read_bytes() == b"original"


def test_h264_copies_video_while_normalizing_audio(tmp_path):
    item, info = source(tmp_path, codec="h264")
    runner, calls = successful_runner()
    result = MediaNormalizer(tmp_path / "normalized", ready_validator(), runner=runner).ensure(item, info)

    output = calls[1]
    assert output[output.index("-c:v") + 1] == "copy"
    assert "h264_qsv" not in output
    assert result.has_audio is True


def test_silent_av1_adds_audio_without_loudness_pass(tmp_path):
    item, info = source(tmp_path, audio=False)
    runner, calls = successful_runner()
    MediaNormalizer(tmp_path / "normalized", ready_validator(), runner=runner).ensure(item, info)

    assert len(calls) == 1
    output = calls[0]
    assert output[output.index("-map", output.index("-map") + 1) + 1] == "1:a:0"
    assert "-af" not in output
    assert "-shortest" in output


def test_matching_cache_skips_all_ffmpeg_runs(tmp_path):
    item, info = source(tmp_path)
    runner, calls = successful_runner()
    normalizer = MediaNormalizer(tmp_path / "normalized", ready_validator(), runner=runner)
    first = normalizer.ensure(item, info)
    runner.reset_mock()

    second = normalizer.ensure(item, info)

    assert second == first
    runner.assert_not_called()


def test_changed_source_invalidates_cache(tmp_path):
    item, info = source(tmp_path)
    runner, calls = successful_runner()
    normalizer = MediaNormalizer(tmp_path / "normalized", ready_validator(), runner=runner)
    normalizer.ensure(item, info)
    item.path.write_bytes(b"changed original")

    normalizer.ensure(item, info)

    assert len(calls) == 4
    assert item.path.read_bytes() == b"changed original"


def test_failed_output_removes_pending_and_preserves_original(tmp_path):
    item, info = source(tmp_path)

    def run(command, **kwargs):
        if command[-1] == "-":
            return completed(stderr=LOUDNESS)
        Path(command[-1]).write_bytes(b"broken")
        return completed(stderr="qsv failed", code=1)

    runner = Mock(side_effect=run)
    normalizer = MediaNormalizer(tmp_path / "normalized", ready_validator(), runner=runner)
    with pytest.raises(MediaValidationError, match="qsv failed"):
        normalizer.ensure(item, info)

    assert not (tmp_path / "normalized" / "film.pending.mkv").exists()
    assert item.path.read_bytes() == b"original"


def test_timeout_and_free_space_are_enforced(tmp_path, monkeypatch):
    item, info = source(tmp_path)
    runner = Mock(side_effect=subprocess.TimeoutExpired("ffmpeg", 1))
    normalizer = MediaNormalizer(tmp_path / "normalized", ready_validator(), runner=runner, timeout=1)
    with pytest.raises(MediaValidationError, match="timed out"):
        normalizer.ensure(item, info)

    runner.reset_mock()
    monkeypatch.setattr("iptv_manager.normalization.shutil.disk_usage", lambda path: type("Usage", (), {"free": 0})())
    normalizer = MediaNormalizer(tmp_path / "normalized", ready_validator(), runner=runner, min_free_bytes=1)
    with pytest.raises(MediaValidationError, match="insufficient free space"):
        normalizer.ensure(item, info)
    runner.assert_not_called()
```

- [ ] **Step 2: Проверить FAIL из-за отсутствующего модуля**

Run: `python -m pytest tests/test_normalization.py -q`
Expected: collection FAIL `ModuleNotFoundError: iptv_manager.normalization`.

- [ ] **Step 3: Создать полный нормализатор**

Создать `src/iptv_manager/normalization.py`:

```python
import json
import math
import re
import shutil
import subprocess
import time
from dataclasses import dataclass, replace
from pathlib import Path

from iptv_manager.domain import MediaItem
from iptv_manager.media import MediaInfo, MediaValidationError, MediaValidator

SCALE = "scale=w='min(iw,1920)':h='min(ih,1080)':force_original_aspect_ratio=decrease:force_divisible_by=2"
COMPRESSOR = "acompressor=threshold=-18dB:ratio=4:attack=20:release=250:makeup=1"
LIMITER = "alimiter=limit=0.891250938:attack=5:release=50:level=false"


@dataclass(frozen=True)
class Loudness:
    integrated: float
    true_peak: float
    loudness_range: float
    threshold: float
    offset: float


class MediaNormalizer:
    def __init__(self, cache_dir: Path, validator: MediaValidator, runner=subprocess.run,
                 timeout: int = 14400, min_free_bytes: int = 0):
        self.cache_dir = cache_dir
        self.validator = validator
        self.runner = runner
        self.timeout = timeout
        self.min_free_bytes = min_free_bytes

    def ensure(self, item: MediaItem, info: MediaInfo | None = None) -> MediaItem:
        info = info or self.validator.validate(item.path)
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        output = self.cache_dir / f"{item.id}.mkv"
        metadata = self.cache_dir / f"{item.id}.normalization.json"
        signature = self._signature(item)
        if self._cache_valid(output, metadata, signature):
            return replace(item, path=output, has_audio=True)
        if shutil.disk_usage(self.cache_dir).free < self.min_free_bytes:
            raise MediaValidationError("insufficient free space for media normalization")

        pending = output.with_name(output.stem + ".pending.mkv")
        pending_metadata = metadata.with_name(metadata.name + ".pending")
        deadline = time.monotonic() + self.timeout
        try:
            loudness = None
            if info.has_audio:
                analysis = self._run(self._analysis_command(item.path), deadline)
                loudness = self._parse_loudness(analysis.stderr)
            self._run(self._output_command(item.path, pending, info, loudness), deadline)
            normalized = self.validator.validate(pending)
            if normalized.video_codec != "h264" or normalized.audio_codec != "aac" or not normalized.has_audio:
                raise MediaValidationError("normalized media must contain H264 video and AAC audio")
            pending.replace(output)
            pending_metadata.write_text(json.dumps(signature, sort_keys=True), encoding="utf-8")
            pending_metadata.replace(metadata)
            return replace(item, path=output, has_audio=True)
        except subprocess.TimeoutExpired as error:
            raise MediaValidationError("media normalization timed out") from error
        finally:
            pending.unlink(missing_ok=True)
            pending_metadata.unlink(missing_ok=True)

    def _run(self, command: list[str], deadline: float):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise subprocess.TimeoutExpired(command, self.timeout)
        result = self.runner(command, capture_output=True, text=True, timeout=remaining)
        if result.returncode:
            raise MediaValidationError(f"media normalization failed: {result.stderr.strip()}")
        return result

    def _cache_valid(self, output: Path, metadata: Path, signature: dict) -> bool:
        try:
            if not output.is_file() or json.loads(metadata.read_text(encoding="utf-8")) != signature:
                return False
            info = self.validator.inspect(output)
            return info.video_codec == "h264" and info.audio_codec == "aac" and info.has_audio
        except (OSError, ValueError, MediaValidationError, subprocess.TimeoutExpired):
            return False

    def _signature(self, item: MediaItem) -> dict:
        stat = item.path.stat()
        return {
            "algorithm": "h264-qsv-aac-ebu-r128-v1",
            "source": {"path": str(item.path.resolve()), "size": stat.st_size, "mtime_ns": stat.st_mtime_ns},
            "video": {"codec": "h264", "q": 23, "preset": "medium", "gop": 50, "max_width": 1920, "max_height": 1080},
            "audio": {"codec": "aac", "bitrate": "128k", "rate": 48000, "channels": 2,
                      "integrated": -23, "true_peak": -1, "loudness_range": 11,
                      "compressor": COMPRESSOR, "limiter": LIMITER},
        }

    @staticmethod
    def _analysis_command(path: Path) -> list[str]:
        return ["ffmpeg", "-hide_banner", "-nostats", "-loglevel", "info",
                "-threads", "2", "-i", str(path), "-map", "0:a:0", "-vn",
                "-filter_threads", "1", "-af", f"{COMPRESSOR},loudnorm=I=-23:TP=-1:LRA=11:print_format=json",
                "-f", "null", "-"]

    @staticmethod
    def _parse_loudness(stderr: str) -> Loudness | None:
        matches = re.findall(r'\{\s*"input_i".*?\}', stderr, re.DOTALL)
        if not matches:
            raise MediaValidationError("loudness analysis returned no measurements")
        data = json.loads(matches[-1])
        values = [float(data[key]) for key in
                  ("input_i", "input_tp", "input_lra", "input_thresh", "target_offset")]
        if not all(math.isfinite(value) for value in values):
            return None
        return Loudness(*values)

    @staticmethod
    def _audio_filter(loudness: Loudness | None) -> str:
        loudnorm = "loudnorm=I=-23:TP=-1:LRA=11"
        if loudness:
            loudnorm += (
                f":measured_I={loudness.integrated}:measured_TP={loudness.true_peak}"
                f":measured_LRA={loudness.loudness_range}:measured_thresh={loudness.threshold}"
                f":offset={loudness.offset}:linear=true:print_format=summary"
            )
        return f"{COMPRESSOR},{loudnorm},{LIMITER}"

    def _output_command(self, source: Path, output: Path, info: MediaInfo,
                        loudness: Loudness | None) -> list[str]:
        transcode = info.video_codec != "h264"
        command = ["ffmpeg", "-y", "-hide_banner", "-nostats", "-loglevel", "warning"]
        if transcode:
            command += ["-init_hw_device", "qsv=hw", "-filter_hw_device", "hw"]
        command += ["-threads", "2", "-i", str(source)]
        if not info.has_audio:
            command += ["-f", "lavfi", "-i", "anullsrc=channel_layout=stereo:sample_rate=48000"]
        command += ["-map", "0:v:0", "-map", "0:a:0" if info.has_audio else "1:a:0", "-filter_threads", "1"]
        if transcode:
            command += ["-vf", f"{SCALE},format=nv12,hwupload=extra_hw_frames=64",
                        "-c:v", "h264_qsv", "-q:v", "23", "-preset", "medium", "-g", "50"]
        else:
            command += ["-c:v", "copy"]
        if info.has_audio:
            command += ["-af", self._audio_filter(loudness)]
        command += ["-c:a", "aac", "-b:a", "128k", "-ac", "2", "-ar", "48000"]
        if not info.has_audio:
            command += ["-shortest"]
        command += ["-f", "matroska", str(output)]
        return command
```

- [ ] **Step 4: Прогнать unit tests**

Run: `python -m pytest tests/test_normalization.py -q`
Expected: PASS. Если assert об ошибке выявил несоответствие, исправить реализацию, не ослабляя проверки оригинала, кэша и параметров звука.

- [ ] **Step 5: Commit**

```bash
git add src/iptv_manager/normalization.py tests/test_normalization.py
git commit -m "Add cached QSV media and loudness normalization"
```

---

### Task 5: Подключить нормализатор к подготовке и настройкам

**Files:**
- Modify: `src/iptv_manager/preparation.py:19-128`
- Modify: `src/iptv_manager/config.py:8-28`
- Modify: `src/iptv_manager/__main__.py:53-76`
- Test: `tests/test_preparation.py`
- Test: `tests/test_smoke.py:61-77`
- Test: `tests/test_main.py:19-61`

**Interfaces:**
- Consumes: `MediaNormalizer.ensure(item, info)` из Task 4.
- Produces: `PreparationService(repo, download_service, local_scanner, media_validator, normalized_dir: Path, min_free_bytes: int = 5 * 1024**3, epg_socket: str | None = None, normalizer: MediaNormalizer | None = None)`; в сохранённые программы попадают normalized paths, а репозиторий продолжает хранить original paths.

- [ ] **Step 1: Добавить failing integration tests и identity-normalizer в test fixtures**

В `tests/test_preparation.py` обновить helper:

```python
def service(repo, tmp_path, min_free_bytes=0):
    normalizer = Mock()
    normalizer.ensure.side_effect = lambda item, info=None: item
    return PreparationService(
        repo, Mock(), Mock(), Mock(), tmp_path / "normalized",
        min_free_bytes=min_free_bytes, normalizer=normalizer,
    )
```

Добавить тест:

```python
def test_ready_media_is_normalized_and_original_remains_in_repository(tmp_path):
    original = media("film")
    normalized_path = tmp_path / "normalized" / "film.mkv"
    normalized = replace(original, path=normalized_path)
    repo = configured_repo(original)
    preparation = service(repo, tmp_path)
    preparation.validator.validate.return_value = Mock(video_codec="av1")
    preparation.normalizer.ensure.return_value = normalized

    program = preparation.prepare_channel("my", START)

    assert program.entries[0].path == normalized_path
    preparation.normalizer.ensure.assert_called_once()
    assert preparation.normalizer.ensure.call_args.args[0] == original
    repo.upsert_media.assert_not_called()
```

Добавить `from dataclasses import replace` в импорты. В `test_smoke.py` перед созданием `PreparationService` создать identity normalizer и передать его именованным аргументом:

```python
normalizer = Mock()
normalizer.ensure.side_effect = lambda item, info=None: item
preparation = PreparationService(
    repo, Mock(), Mock(), Mock(), tmp_path / "normalized",
    min_free_bytes=0, normalizer=normalizer,
)
```

В `test_main.py` добавить в settings:

```python
normalization_timeout_seconds=14400,
```

- [ ] **Step 2: Проверить FAIL нового integration test**

Run: `python -m pytest tests/test_preparation.py::test_ready_media_is_normalized_and_original_remains_in_repository -q`
Expected: FAIL, потому что `PreparationService` ещё не принимает `normalizer`.

- [ ] **Step 3: Подключить MediaNormalizer**

В `preparation.py` заменить импорт `ensure_audio_track`:

```python
from iptv_manager.normalization import MediaNormalizer
```

Добавить параметр после `epg_socket` и инициализацию:

```python
normalizer: MediaNormalizer | None = None,
```

```python
self.normalizer = normalizer or MediaNormalizer(
    normalized_dir, media_validator, min_free_bytes=min_free_bytes,
)
```

В local source loop сохранять оригинал, нормализацию выполнять только в общем ready loop:

```python
for item in items:
    self.repo.upsert_media(item)
    if source.kind == "local_series":
        self.repo.register_episode(channel, item.id, item.path)
        scanned_episodes.add(item.id)
```

Ready loop:

```python
for item in self.repo.list_ready_media(channel):
    try:
        info = self.validator.validate(item.path)
        ready.append(self.normalizer.ensure(item, info))
    except Exception as error:
        self.repo.set_media_status(item.id, "error", channel)
        self.repo.record_event(channel, "media_invalid", f"{item.path}: {error}")
```

В `config.py` добавить:

```python
normalization_timeout_seconds: int = Field(default=14400, gt=0)
```

В `__main__.py` импортировать `MediaNormalizer` и передать production-инстанс:

```python
normalizer = MediaNormalizer(
    settings.data_dir / "normalized",
    validator,
    timeout=settings.normalization_timeout_seconds,
    min_free_bytes=settings.min_free_bytes,
)
preparation = PreparationService(
    repo, downloads, LocalScanner(validator), validator,
    settings.data_dir / "normalized", settings.min_free_bytes,
    settings.tvh_xmltv_socket, normalizer=normalizer,
)
```

- [ ] **Step 4: Прогнать затронутые тесты**

Run: `python -m pytest tests/test_preparation.py tests/test_smoke.py tests/test_main.py -q`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/iptv_manager/preparation.py src/iptv_manager/config.py src/iptv_manager/__main__.py tests/test_preparation.py tests/test_smoke.py tests/test_main.py
git commit -m "Normalize media during cached preparation"
```

---

### Task 6: Остановка эфира и ночное обслуживание в 04:00

**Files:**
- Modify: `src/iptv_manager/preparation.py:1-188`
- Modify: `src/iptv_manager/__main__.py:71-96`
- Test: `tests/test_preparation.py:190-199`
- Test: `tests/test_main.py:19-61`

**Interfaces:**
- Consumes: `PreparationService.prepare_cached(now)`, `ChannelSupervisor.start/stop(channel)`.
- Produces: `NightlyMaintenance(preparation, supervisor, channels, next_start_at).run() -> None` и `start_nightly_scheduler(maintenance, timezone_name) -> AsyncIOScheduler`.

- [ ] **Step 1: Написать failing tests порядка, ошибки и overlap**

Добавить в `tests/test_preparation.py` импорты `asyncio` и `AsyncMock`, затем:

```python
async def test_nightly_maintenance_stops_prepares_and_restarts():
    order = []
    preparation = Mock()
    preparation.prepare_cached.side_effect = lambda now: order.append(("prepare", now))
    supervisor = Mock()
    supervisor.stop = AsyncMock(side_effect=lambda channel: order.append(("stop", channel)))
    supervisor.start = AsyncMock(side_effect=lambda channel: order.append(("start", channel)))
    maintenance = NightlyMaintenance(preparation, supervisor, ("my", "kids", "relax"), lambda: START)

    await maintenance.run()

    assert order == [
        ("stop", "my"), ("stop", "kids"), ("stop", "relax"),
        ("prepare", START),
        ("start", "my"), ("start", "kids"), ("start", "relax"),
    ]


async def test_nightly_maintenance_restarts_after_failure():
    preparation = Mock()
    preparation.prepare_cached.side_effect = RuntimeError("normalization failed")
    supervisor = Mock()
    supervisor.stop = AsyncMock()
    supervisor.start = AsyncMock()
    maintenance = NightlyMaintenance(preparation, supervisor, ("my", "kids"), lambda: START)

    with pytest.raises(RuntimeError, match="normalization failed"):
        await maintenance.run()

    assert supervisor.start.await_args_list == [call("my"), call("kids")]


async def test_nightly_maintenance_skips_overlap(monkeypatch):
    entered = asyncio.Event()
    release = asyncio.Event()
    preparation = Mock()
    supervisor = Mock()
    supervisor.stop = AsyncMock()
    supervisor.start = AsyncMock()

    async def blocked_to_thread(function, *args):
        entered.set()
        await release.wait()
        return function(*args)

    monkeypatch.setattr("iptv_manager.preparation.asyncio.to_thread", blocked_to_thread)
    maintenance = NightlyMaintenance(preparation, supervisor, ("my",), lambda: START)
    first = asyncio.create_task(maintenance.run())
    await entered.wait()
    await maintenance.run()
    release.set()
    await first

    preparation.prepare_cached.assert_called_once_with(START)
```

Обновить scheduler test:

```python
async def test_nightly_scheduler_runs_at_four_and_shuts_down():
    maintenance = Mock()
    scheduler = start_nightly_scheduler(maintenance, "Europe/Saratov")
    try:
        job = scheduler.get_job("nightly-preparation")
        assert job is not None
        assert "hour='4'" in str(job.trigger)
        assert "minute='0'" in str(job.trigger)
    finally:
        scheduler.shutdown(wait=False)
```

Добавить `NightlyMaintenance` в import из `iptv_manager.preparation` и `call` в import из `unittest.mock`.

- [ ] **Step 2: Проверить FAIL**

Run: `python -m pytest tests/test_preparation.py -q`
Expected: collection FAIL, потому что `NightlyMaintenance` отсутствует.

- [ ] **Step 3: Реализовать async coordinator и scheduler**

В `preparation.py` добавить:

```python
import asyncio
from apscheduler.schedulers.asyncio import AsyncIOScheduler
```

Заменить старый `start_nightly_scheduler` следующим кодом:

```python
class NightlyMaintenance:
    def __init__(self, preparation, supervisor, channels, next_start_at):
        self.preparation = preparation
        self.supervisor = supervisor
        self.channels = tuple(channels)
        self.next_start_at = next_start_at
        self._lock = asyncio.Lock()

    async def run(self):
        if self._lock.locked():
            return
        async with self._lock:
            try:
                await asyncio.gather(*(self.supervisor.stop(channel) for channel in self.channels))
                await asyncio.to_thread(self.preparation.prepare_cached, self.next_start_at())
            finally:
                await asyncio.gather(
                    *(self.supervisor.start(channel) for channel in self.channels),
                    return_exceptions=True,
                )


def start_nightly_scheduler(maintenance: NightlyMaintenance, timezone_name: str):
    scheduler = AsyncIOScheduler(timezone=timezone_name)
    scheduler.add_job(
        maintenance.run,
        CronTrigger(hour=4, minute=0, timezone=timezone_name),
        id="nightly-preparation",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
    )
    scheduler.start()
    return scheduler
```

В `__main__.py` импортировать `NightlyMaintenance`, создать supervisor до scheduler и заменить запуск scheduler:

```python
supervisor = ChannelSupervisor(
    StreamHub(), settings.data_dir / "schedules", settings.encoder, settings.stall_timeout,
)
supervisor.program_provider = ProgramProvider(repo, settings.timezone)
maintenance = NightlyMaintenance(
    preparation, supervisor, CHANNEL_KEYS,
    lambda: next_program_start(datetime.now(zone)),
)
scheduler = start_nightly_scheduler(maintenance, settings.timezone)
```

Старый блок создания supervisor после scheduler удалить; остальные `scheduler.add_job()` и startup `asyncio.gather()` сохранить.

- [ ] **Step 4: Прогнать scheduler и main tests**

Run: `python -m pytest tests/test_preparation.py tests/test_main.py tests/test_supervisor.py -q`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/iptv_manager/preparation.py src/iptv_manager/__main__.py tests/test_preparation.py tests/test_main.py
git commit -m "Run cached preparation in a 4 AM broadcast window"
```

---

### Task 7: Реальная FFmpeg-проверка и полный регрессионный прогон

**Files:**
- Create: `tests/test_normalization_integration.py`

**Interfaces:**
- Consumes: production `MediaNormalizer` и `MediaValidator`; QSV не требуется для H.264 copy-path.

- [ ] **Step 1: Добавить реальный H.264/AAC loudness test**

```python
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from iptv_manager.domain import MediaItem
from iptv_manager.media import MediaValidator
from iptv_manager.normalization import MediaNormalizer

pytestmark = pytest.mark.skipif(
    not shutil.which("ffmpeg") or not shutil.which("ffprobe"),
    reason="FFmpeg is not installed",
)


def test_real_h264_audio_is_normalized_to_ebu_target(tmp_path):
    source = tmp_path / "loud.mkv"
    subprocess.run([
        "ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=320x240:rate=25",
        "-f", "lavfi", "-i", "sine=frequency=1000:sample_rate=48000",
        "-t", "8", "-c:v", "libx264", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-shortest", str(source),
    ], check=True)
    validator = MediaValidator()
    item = MediaItem("loud", "my", "Loud", source, 8, "local")

    result = MediaNormalizer(tmp_path / "normalized", validator, timeout=120).ensure(item)

    assert result.path != source
    assert source.is_file()
    assert validator.inspect(result.path).video_codec == "h264"
    probe = subprocess.run([
        "ffprobe", "-v", "error", "-select_streams", "a:0",
        "-show_entries", "stream=codec_name,sample_rate,channels", "-of", "json", str(result.path),
    ], check=True, capture_output=True, text=True)
    audio = json.loads(probe.stdout)["streams"][0]
    assert audio == {"codec_name": "aac", "sample_rate": "48000", "channels": 2}
    measured = subprocess.run([
        "ffmpeg", "-hide_banner", "-nostats", "-i", str(result.path), "-map", "0:a:0",
        "-af", "loudnorm=I=-23:TP=-1:LRA=11:print_format=json", "-f", "null", "-",
    ], check=True, capture_output=True, text=True)
    matches = re.findall(r'\{\s*"input_i".*?\}', measured.stderr, re.DOTALL)
    loudness = json.loads(matches[-1])
    assert -24.0 <= float(loudness["input_i"]) <= -22.0
    assert float(loudness["input_tp"]) <= 0.2
```

- [ ] **Step 2: Запустить integration test**

Run: `python -m pytest tests/test_normalization_integration.py -q`
Expected: PASS при установленном FFmpeg; явный SKIP только при его отсутствии.

- [ ] **Step 3: Прогнать весь проект и проверить diff**

Run: `python -m pytest -q`
Expected: все тесты PASS или только environment-dependent SKIP; ни одного FAIL.

Run: `git diff --check`
Expected: пустой вывод.

- [ ] **Step 4: Commit и отправка в GitHub main**

```bash
git add tests/test_normalization_integration.py
git commit -m "Verify normalized loudness with real FFmpeg"
git push origin main
```

Expected: удалённый `origin/main` содержит базовый и все feature/test коммиты. NAS не обновлять; изолированную QSV-проверку предлагать только после этого как отдельный шаг.

---

## Final Verification

- `git log --oneline` показывает design, NAS baseline и отдельные feature commits без перезаписи истории.
- `python -m pytest -q` завершается без FAIL.
- В коде scheduler стоит `hour=4`, используется `prepare_cached`, а `NightlyMaintenance.run()` запускает каналы в `finally`.
- `MediaNormalizer` хранит source fingerprint и algorithm version, использует один общий deadline на файл, не изменяет source и не содержит libx264 fallback.
- Аудиоцепочка содержит компрессор, measured loudnorm −23 LUFS/−1 dBTP/LRA 11 и `alimiter=limit=0.891250938:attack=5:release=50:level=false`.
- Программы ссылаются на H.264/AAC normalized copies; repository media paths остаются оригинальными.
- Работающий NAS и его контейнеры не изменялись.
