import asyncio
import time
from pathlib import Path

from iptv_manager.ffmpeg import FFmpegCommandBuilder, build_ffconcat
from iptv_manager.scheduling import remaining_entries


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
        self.builder = FFmpegCommandBuilder()

    async def pump_once(self, channel: str, process):
        while True:
            data = await process.stdout.read(65_536)
            if not data:
                break
            await self.hub.publish(channel, data)
        return await process.wait()

    async def watchdog(self, channel: str, process):
        while process.returncode is None:
            progress = self.hub.progress(channel)
            if time.monotonic() - progress.last_progress > self.stall_timeout:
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

    async def start_process(self, channel: str, command: list[str]):
        log_dir = self.work_dir / "logs"
        log_dir.mkdir(parents=True, exist_ok=True)
        log_file = (log_dir / f"{channel}.log").open("ab", buffering=0)
        try:
            process = await asyncio.create_subprocess_exec(
                *command,
                stdout=asyncio.subprocess.PIPE,
                stderr=log_file,
            )
            self.processes[channel] = process
            await self.hub.publish(channel, b"")
            watchdog = asyncio.create_task(self.watchdog(channel, process))
            try:
                return await self.pump_once(channel, process)
            finally:
                watchdog.cancel()
                await asyncio.gather(watchdog, return_exceptions=True)
                if process.returncode is None:
                    await self.terminate_process(process)
        finally:
            log_file.close()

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
            now = program_provider.now()
            program = program_provider.latest(channel, now)
            if program:
                playlist = self.work_dir / f"{channel}.ffconcat"
                playlist.parent.mkdir(parents=True, exist_ok=True)
                playlist.write_text(
                    build_ffconcat(remaining_entries(program, now)), encoding="utf-8"
                )
                command = self.builder.build(playlist, self.encoder)
            else:
                command = self.builder.slate(channel, self.encoder)
            started = time.monotonic()
            try:
                returncode = await self.start_process(channel, command)
                if returncode:
                    self.errors[channel] = f"FFmpeg exited with code {returncode}"
                else:
                    self.errors.pop(channel, None)
                failures = 0 if time.monotonic() - started >= 60 else failures + 1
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
        return {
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
        return min(60, 2 ** max(0, failures - 1))
