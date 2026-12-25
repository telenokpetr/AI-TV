import asyncio
import shutil
import threading
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger

from iptv_manager.domain import SourceSpec
from iptv_manager.normalization import MediaNormalizer
from iptv_manager.scheduling import advance_queue, build_program, build_mixed_program


class PreparationBusy(RuntimeError):
    pass


class PreparationService:
    def __init__(
        self,
        repo,
        download_service,
        local_scanner,
        media_validator,
        normalized_dir: Path,
        min_free_bytes: int = 5 * 1024**3,
        epg_socket: str | None = None,
        normalizer: MediaNormalizer | None = None,
    ):
        self.repo = repo
        self.downloads = download_service
        self.local = local_scanner
        self.validator = media_validator
        self.normalized_dir = normalized_dir
        self.min_free_bytes = min_free_bytes
        self.epg_socket = epg_socket
        self.normalizer = normalizer or MediaNormalizer(
            normalized_dir, media_validator, min_free_bytes=min_free_bytes,
        )
        self._lock = threading.RLock()

    @contextmanager
    def _exclusive(self):
        if not self._lock.acquire(blocking=False):
            raise PreparationBusy("Подготовка уже выполняется")
        try:
            yield
        finally:
            self._lock.release()

    def prepare_channel(self, channel: str, now: datetime, *, refresh_external=True):
        with self._exclusive():
            return self._prepare_channel(channel, now, refresh_external=refresh_external)

    def _prepare_channel(self, channel: str, now: datetime, *, refresh_external=True):
        try:
            self.normalized_dir.mkdir(parents=True, exist_ok=True)
            if shutil.disk_usage(self.normalized_dir).free < self.min_free_bytes:
                raise RuntimeError("insufficient free space for preparation")

            recommended_ids = []
            recommendations_ok = True
            curated = self.repo.curated_media(channel)
            curated_episodes = {key for key, kind in curated.items() if kind in {"series", "show"}}
            features = {key for key, kind in curated.items() if kind == "movie"}
            series_enabled = bool(curated_episodes)
            scanned_episodes = set()
            for source in self.repo.list_sources(channel):
                try:
                    if source.kind in {"local", "local_series"}:
                        if source.kind == "local_series":
                            series_enabled = True
                        items = self.local.scan(channel, Path(source.url))
                        for item in items:
                            self.repo.upsert_media(item)
                            if source.kind == "local_series":
                                self.repo.register_episode(channel, item.id, item.path)
                                scanned_episodes.add(item.id)
                        for path, error in self.local.errors:
                            self.repo.record_event(
                                channel, "local_media_invalid", f"{path}: {error}"
                            )
                    elif not refresh_external:
                        continue
                    elif source.kind in {"youtube_recommendations", "vk_community"}:
                        recommended_ids.extend(self.downloads.ingest(source))
                    else:
                        self.downloads.ingest(source)
                except Exception as error:
                    if source.kind in {"youtube_recommendations", "vk_community"}:
                        recommendations_ok = False
                    self.repo.record_event(
                        channel, "source_error", f"{source.url}: {error}"
                    )

            if refresh_external and recommendations_ok:
                self.repo.refresh_recommendation_ranks(channel, recommended_ids)
            ready = []
            for item in self.repo.list_ready_media(channel):
                try:
                    info = self.validator.validate(item.path)
                    ready.append(self.normalizer.ensure(item, info))
                except Exception as error:
                    self.repo.set_media_status(item.id, "error", channel)
                    self.repo.record_event(channel, "media_invalid", f"{item.path}: {error}")
            previous = self.repo.latest_program(channel, now)
            if previous and previous.start_at < now:
                ready = advance_queue(ready, previous)
            if recommended_ids:
                rank = {key: i for i, key in enumerate(dict.fromkeys(recommended_ids))}
                ready.sort(key=lambda item: rank.get(item.id, len(rank)))
            self.repo.reorder_media(channel, [item.id for item in ready])
            if series_enabled:
                paths = self.repo.episode_paths(channel)
                episodes = [(paths[item.id], item) for item in ready if item.id in scanned_episodes | curated_episodes]
                videos = [item for item in ready if item.id not in paths]
                previous = self.repo.latest_program(channel, now - timedelta(microseconds=1))
                program = build_mixed_program(channel, episodes, videos, now, previous, feature_ids=features)
            else:
                program = build_program(channel, ready, now)
            self.repo.save_program(program)
            self.repo.record_event(
                channel,
                "prepare_success",
                f"{now.isoformat()}: {len(program.entries)} entries",
            )
            return program
        except Exception as error:
            self.repo.record_event(channel, "prepare_error", str(error))
            raise

    def prepare_all(self, now: datetime):
        with self._exclusive():
            return self._prepare_all(now)

    def download_one(self, source: SourceSpec):
        with self._exclusive():
            return self.downloads.ingest(source)

    def prepare_cached(self, now: datetime):
        with self._exclusive():
            return self._prepare_all(now, refresh_external=False)

    def _prepare_all(self, now: datetime, *, refresh_external=True):
        result = {}
        for channel in self.repo.list_channels():
            try:
                result[channel.key] = (
                    self.prepare_channel(channel.key, now)
                    if refresh_external else self.prepare_channel(channel.key, now, refresh_external=False)
                )
            except Exception as error:
                result[channel.key] = error

        programs = []
        current_cutoff = now - timedelta(microseconds=1)
        for channel in self.repo.list_channels():
            previous = self.repo.latest_program(channel.key, current_cutoff)
            if previous:
                programs.append(previous)
            prepared = result[channel.key]
            if not isinstance(prepared, Exception):
                programs.append(prepared)
        if programs:
            from iptv_manager.epg import publish_xmltv, render_xmltv

            payload = render_xmltv(programs)
            target = self.normalized_dir.parent / "epg.xml"
            temporary = target.with_suffix(".tmp")
            temporary.write_bytes(payload)
            temporary.replace(target)
            if self.epg_socket and Path(self.epg_socket).exists():
                publish_xmltv(self.epg_socket, payload)
        return result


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
