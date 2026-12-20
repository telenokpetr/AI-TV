import asyncio
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from iptv_manager.domain import Program, ScheduleEntry
from iptv_manager.stream_hub import StreamHub
from iptv_manager.supervisor import ChannelSupervisor


class FakeStdout:
    def __init__(self, chunks):
        self.chunks = list(chunks)

    async def read(self, size):
        await asyncio.sleep(0)
        return self.chunks.pop(0) if self.chunks else b""


class FakeProcess:
    def __init__(self, chunks):
        self.stdout = FakeStdout(chunks)
        self.returncode = None
        self.terminated = False
        self.killed = False
        self.pid = 123

    async def wait(self):
        self.returncode = 0 if not self.killed else -9
        return self.returncode

    def terminate(self):
        self.terminated = True

    def kill(self):
        self.killed = True
        self.returncode = -9


async def test_worker_publishes_process_output(tmp_path):
    process = FakeProcess([b"abc", b"def"])
    hub = StreamHub()
    supervisor = ChannelSupervisor(hub, tmp_path, encoder="software", stall_timeout=0.01)

    await supervisor.pump_once("my", process)

    assert hub.progress("my").bytes_sent == 6


async def test_stalled_worker_is_terminated(tmp_path):
    process = FakeProcess([])
    hub = StreamHub()
    hub.progress("my")
    supervisor = ChannelSupervisor(hub, tmp_path, encoder="software", stall_timeout=0.01, stop_timeout=0.01)

    await asyncio.wait_for(supervisor.watchdog("my", process), timeout=1)

    assert process.terminated


async def test_watchdog_does_not_kill_progressing_process(tmp_path):
    process = FakeProcess([])
    hub = StreamHub()
    supervisor = ChannelSupervisor(hub, tmp_path, encoder="software", stall_timeout=0.04)

    async def progress():
        for _ in range(3):
            await asyncio.sleep(0.015)
            await hub.publish("my", b"data")
        process.returncode = 0

    await asyncio.gather(supervisor.watchdog("my", process), progress())

    assert not process.terminated


async def test_graceful_stop_escalates_to_kill(tmp_path):
    class StubbornProcess(FakeProcess):
        def __init__(self):
            super().__init__([])
            self.waits = 0

        async def wait(self):
            self.waits += 1
            if self.killed:
                self.returncode = -9
                return -9
            await asyncio.sleep(10)

    process = StubbornProcess()
    supervisor = ChannelSupervisor(None, tmp_path, encoder="software", stop_timeout=0.01)

    await supervisor.terminate_process(process)

    assert process.terminated
    assert process.killed


async def test_run_resumes_program_at_wall_clock(tmp_path):
    start = datetime(2026, 12, 20, 6, tzinfo=timezone.utc)
    program = Program(
        "my",
        start,
        (
            ScheduleEntry("a", "A", Path("/a.mkv"), 0, 60),
            ScheduleEntry("b", "B", Path("/b.mkv"), 60, 60),
        ),
    )

    class Provider:
        def now(self):
            return start + timedelta(seconds=42)

        def latest(self, channel, now):
            return program

    supervisor = ChannelSupervisor(None, tmp_path, encoder="software")
    supervisor.program_provider = Provider()
    commands = []

    async def fake_start(channel, command):
        commands.append(command)
        supervisor.stop_requested.add(channel)
        return 0

    supervisor.start_process = fake_start
    await supervisor.run("my", supervisor.program_provider)

    playlist = (tmp_path / "my.ffconcat").read_text(encoding="utf-8")
    assert "inpoint 42.000" in playlist
    assert "outpoint 60.000" in playlist
    assert len(commands) == 1


async def test_run_uses_slate_without_program(tmp_path):
    class Provider:
        def now(self):
            return datetime.now(timezone.utc)

        def latest(self, channel, now):
            return None

    supervisor = ChannelSupervisor(None, tmp_path, encoder="software")
    commands = []

    async def fake_start(channel, command):
        commands.append(command)
        supervisor.stop_requested.add(channel)
        return 0

    supervisor.start_process = fake_start
    await supervisor.run("kids", Provider())

    assert any("no valid content" in argument for argument in commands[0])


async def test_restart_waits_for_old_worker_and_starts_new_one(tmp_path):
    supervisor = ChannelSupervisor(StreamHub(), tmp_path, encoder="software")
    supervisor.program_provider = object()
    started = []

    async def worker(channel, provider):
        started.append(channel)
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            raise

    supervisor.run = worker
    await supervisor.start("my")
    old_task = supervisor.worker_tasks["my"]
    await asyncio.sleep(0)
    await supervisor.restart("my")
    await asyncio.sleep(0)

    assert old_task.cancelled()
    assert supervisor.worker_tasks["my"] is not old_task
    assert started == ["my", "my"]
    await supervisor.stop("my")


async def test_status_requires_recent_output_not_only_process(tmp_path, monkeypatch):
    hub = StreamHub()
    supervisor = ChannelSupervisor(hub, tmp_path, encoder="software", stall_timeout=10)
    process = FakeProcess([])
    supervisor.processes["my"] = process
    await hub.publish("my", b"x" * 100)
    monkeypatch.setattr(
        "iptv_manager.supervisor.time.monotonic",
        lambda: hub.progress("my").last_progress + 30,
    )

    status = supervisor.status("my")

    assert status["running"] is True
    assert status["streaming"] is False
    assert status["pid"] == 123
    assert status["bytes_sent"] == 100


async def test_start_failure_is_visible_in_channel_status(tmp_path):
    class Provider:
        def now(self):
            return datetime.now(timezone.utc)

        def latest(self, channel, now):
            return None

    supervisor = ChannelSupervisor(StreamHub(), tmp_path, encoder="software")

    async def fail_start(channel, command):
        supervisor.stop_requested.add(channel)
        raise RuntimeError("spawn failed")

    supervisor.start_process = fail_start
    await supervisor.run("my", Provider())

    assert supervisor.status("my")["last_error"] == "spawn failed"


def test_backoff_is_capped():
    assert ChannelSupervisor.backoff(1) == 1
    assert ChannelSupervisor.backoff(2) == 2
    assert ChannelSupervisor.backoff(10) == 60
