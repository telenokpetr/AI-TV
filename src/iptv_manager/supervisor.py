import asyncio
import time
from logging import Formatter, LogRecord, WARNING
from logging.handlers import RotatingFileHandler
from pathlib import Path

from iptv_manager.ffmpeg import FFmpegCommandBuilder
from iptv_manager.scheduling import locate_cyclic


class ChannelSupervisor:
    def __init__(
        self,
        hub,
        work_dir: Path,
        encoder: str = "qsv",
        stall_timeout: float = 15,
        stop_timeout: float = 5,
    ):
        self.hub = hub
        self.work_dir = work_dir
        self.encoder = encoder
        self.stall_timeout = stall_timeout
        self.stop_timeout = stop_timeout
        self.processes = {}
        self.worker_tasks = {}
        self.program_provider = None
        self.stop_requested = set()
        self.errors = {}
        self.tracks = {}
        self.stall_restarts = {}
        self.deadlines = {}
        self.boundaries = set()
        self.scheduled_cutoffs = {}
        self.builder = FFmpegCommandBuilder()

    async def pump_once(self, channel: str, process):
        while True:
            data = await process.stdout.read(65_536)
            if not data:
                break
            if channel in self.tracks:
                self.tracks[channel].feed(data)
                if self.tracks[channel].ready(time.monotonic(), self.stall_timeout):
                    self.errors.pop(channel, None)
            await self.hub.publish(channel, data)
        return await process.wait()

    async def watchdog(self, channel: str, process, log_handler=None):
        while process.returncode is None:
            progress = self.hub.progress(channel)
            now = time.monotonic()
            tracks = self.tracks.get(channel)
            missing = tracks.stalled(now, self.stall_timeout) if tracks else []
            if missing or now - progress.last_progress > self.stall_timeout:
                self.errors[channel] = "Нет новых пакетов: " + ", ".join(missing or ["MPEG-TS"])
                self.stall_restarts[channel] = self.stall_restarts.get(channel, 0) + 1
                if log_handler:
                    remaining = self.deadlines.get(channel, now) - now
                    tracks_age = now - tracks.started if tracks else 0
                    log_handler.emit(LogRecord(channel, WARNING, "", 0,
                                               f"{self.errors[channel]}; pid={process.pid}; "
                                               f"process_age={tracks_age:.1f}; boundary_in={remaining:.1f}",
                                               (), None))
                await self.terminate_process(process)
                return
            await asyncio.sleep(min(1, self.stall_timeout / 3))

    async def terminate_process(self, process):
        if process.returncode is not None:
            return
        process.terminate()
        try:
            await asyncio.wait_for(process.wait(), self.stop_timeout)
        except asyncio.TimeoutError:
            process.kill()
            await process.wait()

    async def finish_at_boundary(self, channel, process, deadline):
        await asyncio.sleep(max(0, deadline - time.monotonic()))
        if process.returncode is None and channel not in self.stop_requested:
            self.boundaries.add(channel)
            self.scheduled_cutoffs[channel] = self.scheduled_cutoffs.get(channel, 0) + 1
            try:
                process.kill()
            except ProcessLookupError:
                pass

    async def start_process(self, channel: str, command: list[str]):
        log_dir = self.work_dir / "logs"
        log_dir.mkdir(parents=True, exist_ok=True)
        handler = RotatingFileHandler(log_dir / f"{channel}.log", maxBytes=4 * 1024**2,
                                      backupCount=2, encoding="utf-8")
        handler.setFormatter(Formatter("%(asctime)s %(message)s"))
        try:
            process = await asyncio.create_subprocess_exec(
                *command, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            )
            self.processes[channel] = process
            self.tracks[channel] = TransportTracks()
            await self.hub.publish(channel, b"")
            watchdog = asyncio.create_task(self.watchdog(channel, process, handler))
            deadline = self.deadlines.get(channel)
            boundary = (asyncio.create_task(self.finish_at_boundary(channel, process, deadline))
                        if deadline is not None else None)

            async def log_errors():
                while line := await process.stderr.readline():
                    msg = line.decode(errors="replace").rstrip()
                    handler.emit(LogRecord(channel, WARNING, "", 0, msg, (), None))

            logger = asyncio.create_task(log_errors())
            try:
                return await self.pump_once(channel, process)
            finally:
                watchdog.cancel()
                if boundary:
                    boundary.cancel()
                await asyncio.gather(*(task for task in (watchdog, boundary) if task),
                                     return_exceptions=True)
                if process.returncode is None:
                    await self.terminate_process(process)
                await asyncio.gather(logger, return_exceptions=True)
        finally:
            handler.close()

    async def start(self, channel: str):
        if self.program_provider is None:
            raise RuntimeError("program_provider is not configured")
        existing = self.worker_tasks.get(channel)
        if existing and not existing.done():
            return
        self.stop_requested.discard(channel)
        self.worker_tasks[channel] = asyncio.create_task(
            self.run(channel, self.program_provider)
        )

    async def stop(self, channel: str):
        self.stop_requested.add(channel)
        process = self.processes.get(channel)
        if process:
            await self.terminate_process(process)
        worker = self.worker_tasks.get(channel)
        if worker and not worker.done():
            worker.cancel()
        if worker:
            await asyncio.gather(worker, return_exceptions=True)

    async def restart(self, channel: str):
        await self.stop(channel)
        await self.start(channel)

    async def run(self, channel: str, program_provider):
        failures = 0
        while channel not in self.stop_requested:
            started = time.monotonic()
            try:
                self.boundaries.discard(channel)
                self.deadlines.pop(channel, None)
                now = program_provider.now()
                program = await asyncio.to_thread(program_provider.latest, channel, now)
                if program:
                    entry, elapsed = locate_cyclic(program, program_provider.now())
                    # Preserve the broadcast clock even if FFmpeg waits at EOF.
                    # The extra second permits normal encoder and muxer draining.
                    self.deadlines[channel] = time.monotonic() + entry.duration - elapsed + 1
                    command = self.builder.play_entry(entry, elapsed, self.encoder)
                else:
                    command = self.builder.slate(channel, self.encoder)
                previous_error = self.errors.get(channel)
                returncode = await self.start_process(channel, command)
                if channel in self.boundaries or (returncode == 0 and time.monotonic() - started > 0.1):
                    self.errors.pop(channel, None)
                    failures = 0
                    continue
                if self.errors.get(channel) == previous_error:
                    self.errors[channel] = f"FFmpeg exited with code {returncode}"
                failures = 1 if time.monotonic() - started >= 60 else failures + 1
            except asyncio.CancelledError:
                raise
            except Exception as error:
                self.errors[channel] = str(error)
                failures += 1
            if channel not in self.stop_requested:
                await asyncio.sleep(self.backoff(failures))

    def status(self, channel: str) -> dict:
        process = self.processes.get(channel)
        running = bool(process and process.returncode is None)
        progress = self.hub.progress(channel) if self.hub else None
        now = time.monotonic()
        streaming = bool(
            running
            and progress
            and now - progress.last_progress <= self.stall_timeout
        )
        tracks = self.tracks.get(channel)
        if tracks:
            streaming = streaming and tracks.ready(now, self.stall_timeout)
        return {
            "scheduled_cutoffs": self.scheduled_cutoffs.get(channel, 0),
            "stall_restarts": self.stall_restarts.get(channel, 0),
            "video_age": tracks.age("video", now) if tracks else None,
            "audio_age": tracks.age("audio", now) if tracks else None,
            "channel": channel,
            "pid": process.pid if process else None,
            "running": running,
            "streaming": streaming,
            "bytes_sent": progress.bytes_sent if progress else 0,
            "last_progress_age": now - progress.last_progress if progress else None,
            "stopped": channel in self.stop_requested,
            "last_error": self.errors.get(channel),
        }

    @staticmethod
    def backoff(failures: int) -> int:
        return min(60, 2 ** min(6, max(0, failures - 1)))

class TransportTracks:
    """Track PES starts on the two explicitly ordered FFmpeg output streams."""

    def __init__(self):
        self.started = time.monotonic()
        self.last = {"video": None, "audio": None}
        self.tail = b""

    def feed(self, chunk):
        data = self.tail + chunk
        end = len(data) - len(data) % 188
        now = time.monotonic()
        # stdout is a fresh, packet-aligned MPEG-TS muxer for each process.
        for i in range(0, end, 188):
            if data[i] != 0x47 or not data[i+1] & 0x40 or not data[i+3] & 0x10:
                continue
            pid = (data[i+1] & 0x1f) << 8 | data[i+2]
            if pid == 256:
                self.last["video"] = now
            elif pid == 257:
                self.last["audio"] = now
        self.tail = data[end:]

    def age(self, track, now):
        last = self.last[track]
        return None if last is None else now - last

    def stalled(self, now, timeout):
        return [track for track, last in self.last.items()
                if now - (self.started if last is None else last) > timeout]

    def ready(self, now, timeout):
        return all(last is not None and now - last <= timeout for last in self.last.values())
