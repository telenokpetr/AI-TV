import argparse
import asyncio
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import uvicorn

from iptv_manager.config import Settings
from iptv_manager.domain import SourceSpec
from iptv_manager.media import LocalScanner, MediaValidator
from iptv_manager.preparation import PreparationService, start_nightly_scheduler
from iptv_manager.releases import refresh_releases
from iptv_manager.repository import Repository
from iptv_manager.sources import DownloadService, YtDlpGateway
from iptv_manager.stream_hub import StreamHub
from iptv_manager.supervisor import ChannelSupervisor
from iptv_manager.web import create_app

CHANNEL_KEYS = ("my", "kids", "relax")
CHANNEL_NAMES = {"my": "My", "kids": "Kids", "relax": "Relax"}


class ProgramProvider:
    def __init__(self, repo, timezone_name: str):
        self.repo = repo
        self.zone = ZoneInfo(timezone_name)

    def now(self):
        return datetime.now(self.zone)

    def latest(self, channel: str, now: datetime):
        return self.repo.latest_program(channel, now)


def next_program_start(now: datetime) -> datetime:
    target = now.replace(hour=6, minute=0, second=0, microsecond=0)
    return target if target > now else target + timedelta(days=1)


async def main(host: str = "0.0.0.0", port: int = 8000):
    settings = Settings()
    if settings.admin_password == "change-me":
        raise RuntimeError("Set IPTV_ADMIN_PASSWORD before starting the controller")
    settings.data_dir.mkdir(parents=True, exist_ok=True)

    repo = Repository(settings.data_dir / "db" / "manager.db")
    repo.init_schema()
    repo.seed_ready_downloads()
    for key in CHANNEL_KEYS:
        local_url = str(settings.media_dir / CHANNEL_NAMES[key])
        if not any(
            source.kind == "local" and source.url == local_url
            for source in repo.list_sources(key, enabled_only=False)
        ):
            repo.add_source(SourceSpec(None, key, "local", local_url, True, 0))

    validator = MediaValidator()
    gateway = YtDlpGateway(settings.data_dir / "cache", settings.cookie_file, repo=repo)
    downloads = DownloadService(
        repo, gateway, validator, settings.data_dir / "quarantine"
    )
    preparation = PreparationService(
        repo,
        downloads,
        LocalScanner(validator),
        validator,
        settings.data_dir / "normalized",
        settings.min_free_bytes,
        settings.tvh_xmltv_socket,
    )
    zone = ZoneInfo(settings.timezone)
    scheduler = start_nightly_scheduler(
        preparation,
        settings.timezone,
        lambda: next_program_start(datetime.now(zone)),
    )
    scheduler.add_job(refresh_releases, "cron", hour=0, minute=45,
                      args=[repo, settings.data_dir / "rutracker-cookies.txt"],
                      id="rutracker-releases", coalesce=True, max_instances=1)
    supervisor = ChannelSupervisor(
        StreamHub(),
        settings.data_dir / "schedules",
        settings.encoder,
        settings.stall_timeout,
    )
    supervisor.program_provider = ProgramProvider(repo, settings.timezone)
    try:
        await asyncio.gather(
            *(supervisor.start(channel) for channel in CHANNEL_KEYS)
        )
        app = create_app(
            settings, repo, supervisor, supervisor.hub, preparation
        )
        server = uvicorn.Server(
            uvicorn.Config(app, host=host, port=port, log_level="info", access_log=False)
        )
        await server.serve()
    finally:
        scheduler.shutdown(wait=False)
        await asyncio.gather(
            *(supervisor.stop(channel) for channel in CHANNEL_KEYS),
            return_exceptions=True,
        )
        workers = list(supervisor.worker_tasks.values())
        for worker in workers:
            worker.cancel()
        if workers:
            await asyncio.gather(*workers, return_exceptions=True)


def cli():
    parser = argparse.ArgumentParser(description="Local IPTV Manager")
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()
    asyncio.run(main(args.host, args.port))


if __name__ == "__main__":
    cli()
