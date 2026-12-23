import asyncio
import secrets
import shutil
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from pathlib import Path
from urllib.parse import urlparse

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import PlainTextResponse, StreamingResponse
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, ConfigDict, Field

from iptv_manager.releases import refresh_releases
from iptv_manager.torrent_import import QbittorrentClient, CATEGORY
import json
from iptv_manager.preparation import PreparationBusy
from iptv_manager.domain import SourceKind, SourceSpec
from iptv_manager.scheduling import locate_cyclic, locate_entry
from iptv_manager.tvheadend import CHANNELS, render_input_playlist

security = HTTPBasic()
CHANNEL_KEYS = {channel[0] for channel in CHANNELS}


class SourceInput(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    kind: SourceKind
    url: str = Field(min_length=1)


class ControlInput(BaseModel):
    action: str


class EnabledInput(BaseModel):
    enabled: bool


class MediaStatusInput(BaseModel):
    status: str


class QueueInput(BaseModel):
    item_ids: list[str]


def create_app(settings, repo, supervisor, hub, preparation):
    app = FastAPI(title="Local IPTV Manager")
    app.supervisor = supervisor
    app.preparation = preparation

    @app.middleware("http")
    async def embedded_prefix(request: Request, call_next):
        if request.headers.get("x-forwarded-prefix") == "/ai-tv":
            request.scope["root_path"] = "/ai-tv"
            if not request.scope["path"].startswith("/ai-tv/"):
                request.scope["path"] = "/ai-tv" + request.scope["path"]
        response = await call_next(request)
        response.headers["Content-Security-Policy"] = "frame-ancestors 'self'"
        return response

    def require_auth(credentials: HTTPBasicCredentials = Depends(security)):
        valid = secrets.compare_digest(
            credentials.username, settings.admin_user
        ) and secrets.compare_digest(credentials.password, settings.admin_password)
        if not valid:
            raise HTTPException(
                401, "Invalid credentials", {"WWW-Authenticate": "Basic"}
            )

    def require_channel(channel: str):
        if channel not in CHANNEL_KEYS:
            raise HTTPException(404, "Unknown channel")

    @app.get("/health")
    def health():
        return {"status": "ok"}

    @app.get("/tvheadend/channels.m3u")
    def playlist():
        return PlainTextResponse(
            render_input_playlist("http://controller:8000"),
            media_type="audio/x-mpegurl",
        )

    @app.get("/streams/{channel}")
    async def stream(channel: str):
        require_channel(channel)
        queue = await hub.subscribe(channel)

        async def body():
            try:
                while True:
                    yield await queue.get()
            finally:
                await hub.unsubscribe(channel, queue)

        return StreamingResponse(body(), media_type="video/mp2t")

    @app.get("/api/channels", dependencies=[Depends(require_auth)])
    def channels():
        return [channel.__dict__ for channel in repo.list_channels()]

    @app.get("/api/channels/{channel}/sources", dependencies=[Depends(require_auth)])
    def sources(channel: str):
        require_channel(channel)
        return [
            source.__dict__
            for source in repo.list_sources(channel, enabled_only=False)
        ]

    @app.post("/api/channels/{channel}/sources", dependencies=[Depends(require_auth)])
    def add_source(channel: str, source: SourceInput):
        require_channel(channel)
        source_id = repo.add_source(
            SourceSpec(None, channel, source.kind, source.url, True, 0)
        )
        return {"id": source_id}

    @app.post("/api/sources/{source_id}/enabled", dependencies=[Depends(require_auth)])
    def enable_source(source_id: int, command: EnabledInput):
        repo.set_source_enabled(source_id, command.enabled)
        return {"id": source_id, "enabled": command.enabled}

    @app.delete("/api/sources/{source_id}", dependencies=[Depends(require_auth)])
    def delete_source(source_id: int):
        repo.delete_source(source_id)
        return {"id": source_id, "deleted": True}

    @app.get("/api/channels/{channel}/media", dependencies=[Depends(require_auth)])
    def media(channel: str, include_excluded: bool = False):
        require_channel(channel)
        return [
            item.__dict__ | {"path": str(item.path)}
            for item in repo.list_ready_media(channel, include_excluded)
        ]

    @app.post("/api/channels/{channel}/media/{item_id}", dependencies=[Depends(require_auth)])
    def attach_media(channel: str, item_id: str):
        require_channel(channel)
        try:
            return {"status": repo.attach_media(channel, item_id)}
        except KeyError:
            raise HTTPException(404, "Unknown media item")

    @app.post("/api/channels/{channel}/media/{item_id}/status", dependencies=[Depends(require_auth)])
    @app.post("/api/media/{item_id}/status", dependencies=[Depends(require_auth)])
    def media_status(item_id: str, command: MediaStatusInput, channel: str = None):
        try:
            repo.set_media_status(item_id, command.status, channel)
        except KeyError:
            raise HTTPException(404, "Unknown channel media item")
        except ValueError as error:
            raise HTTPException(422, str(error)) from error
        return {"id": item_id, "status": command.status}

    @app.post("/api/channels/{channel}/queue", dependencies=[Depends(require_auth)])
    def reorder(channel: str, command: QueueInput):
        require_channel(channel)
        repo.reorder_media(channel, command.item_ids)
        return {"channel": channel, "item_ids": command.item_ids}

    @app.post("/api/releases/refresh", dependencies=[Depends(require_auth)])
    def fetch_releases():
        return refresh_releases(repo, settings.data_dir / "rutracker-cookies.txt")

    @app.get("/api/channels/{channel}/releases", dependencies=[Depends(require_auth)])
    def releases(channel: str):
        require_channel(channel)
        account = None
        status = settings.data_dir / "rutracker-status.json"
        if status.is_file():
            try:
                account = json.loads(status.read_text())
            except (OSError, ValueError):
                pass
        return {"topics": repo.releases_for(channel), "library": repo.release_library(), "account": account}

    @app.post("/api/channels/{channel}/releases/{topic}", dependencies=[Depends(require_auth)])
    def select_release(channel: str, topic: int, media_id: str | None = None):
        require_channel(channel)
        try:
            repo.pick_release(channel, topic, media_id)
        except KeyError:
            raise HTTPException(404, "Тема или файл не найдены")
        except ValueError as error:
            raise HTTPException(409, str(error)) from error
        return {"selected": True}

    @app.delete("/api/channels/{channel}/releases/{topic}", dependencies=[Depends(require_auth)])
    def unselect_release(channel: str, topic: int):
        require_channel(channel)
        repo.remove_pick(channel, topic)
        return {"selected": False}

    @app.get("/api/channels/{channel}/downloads", dependencies=[Depends(require_auth)])
    def downloads(channel: str):
        require_channel(channel)
        return repo.list_downloads(channel)

    @app.post("/api/channels/{channel}/downloads", dependencies=[Depends(require_auth)])
    async def download_video(channel: str, source: SourceInput):
        require_channel(channel)
        url = urlparse(source.url)
        hosts = {"youtube_video": {"youtube.com","www.youtube.com","m.youtube.com","youtu.be"},
                 "vk_video": {"vk.com","www.vk.com","m.vk.com","vkvideo.ru","www.vkvideo.ru"}}
        if source.kind not in hosts or url.scheme not in {"http","https"} or url.hostname not in hosts[source.kind] or url.username:
            raise HTTPException(422, "Добавьте ссылку на отдельный ролик YouTube или VK")

        def download_and_prepare():
            ids = preparation.download_one(SourceSpec(None, channel, source.kind, source.url))
            now = datetime.now(ZoneInfo(settings.timezone))
            next_start = now.replace(hour=6, minute=0, second=0, microsecond=0)
            if next_start <= now:
                next_start += timedelta(days=1)
            programs = preparation.prepare_cached(next_start)
            result = programs[channel]
            return {"downloaded": len(ids), "program_ready": not isinstance(result, Exception),
                    "program_error": str(result) if isinstance(result, Exception) else None}
        try:
            result = await asyncio.to_thread(download_and_prepare)
        except PreparationBusy as error:
            raise HTTPException(409, str(error)) from error
        except Exception as error:
            raise HTTPException(502, str(error)) from error
        return result

    @app.post("/api/jobs/prepare-cached", dependencies=[Depends(require_auth)])
    async def prepare_cached():
        now = datetime.now(ZoneInfo(settings.timezone))
        next_start = now.replace(hour=6, minute=0, second=0, microsecond=0)
        if next_start <= now:
            next_start += timedelta(days=1)
        try:
            results = await asyncio.to_thread(preparation.prepare_cached, next_start)
        except PreparationBusy as error:
            raise HTTPException(409, str(error)) from error
        return {key: {"status": "error", "error": str(value)} if isinstance(value, Exception)
                else {"status": "ok", "entries": len(value.entries)}
                for key, value in results.items()}

    def qbit_client():
        url = getattr(settings, "qbittorrent_url", None)
        path = getattr(settings, "qbittorrent_credentials", None)
        if not url or not path or not path.is_file():
            raise HTTPException(503, "Интеграция qBittorrent не настроена")
        try:
            return QbittorrentClient(url, json.loads(path.read_text()))
        except Exception as error:
            raise HTTPException(502, "qBittorrent недоступен или отклонил вход") from error

    @app.post("/api/torrents", dependencies=[Depends(require_auth)])
    async def add_torrent(request: Request):
        payload = bytearray()
        async for part in request.stream():
            payload.extend(part)
            if len(payload) > 8 * 1024 * 1024:
                raise HTTPException(413, "Файл torrent слишком большой")
        data = {"category": CATEGORY, "savepath": "/data/downloads/complete/" + CATEGORY,
                "autoTMM": "false"}
        if request.headers.get("content-type", "").split(";")[0] == "application/x-bittorrent":
            files = {"torrents": ("series.torrent", bytes(payload), "application/x-bittorrent")}
        else:
            try:
                magnet = json.loads(payload)["magnet"]
            except (ValueError, KeyError, TypeError):
                raise HTTPException(422, "Укажите magnet-ссылку или файл torrent")
            if not isinstance(magnet, str) or not magnet.startswith("magnet:?xt=urn:btih:") or len(magnet) > 32000:
                raise HTTPException(422, "Некорректная magnet-ссылка")
            data["urls"] = magnet
            files = None

        def submit():
            client = qbit_client()
            try:
                return client.call("torrents/add", data, files=files)
            finally:
                client.http.close()
        await asyncio.to_thread(submit)
        return {"added": True}

    @app.post("/api/torrents/{torrent_hash}/control", dependencies=[Depends(require_auth)])
    def torrent_control(torrent_hash: str, command: ControlInput):
        import re
        if not re.fullmatch(r"[a-fA-F0-9]{40,64}", torrent_hash) or command.action not in {"start", "stop"}:
            raise HTTPException(422, "Некорректная команда")
        if command.action == "start" and any(j["id"] == "torrent:" + torrent_hash and j["state"] == "imported"
                                              for j in repo.list_downloads("my")):
            raise HTTPException(409, "Серии уже перенесены в медиатеку")
        client = qbit_client()
        try:
            rows = client.call("torrents/info?hashes=" + torrent_hash)
            if not rows or rows[0].get("category") != CATEGORY:
                raise HTTPException(404, "Раздача сериала не найдена")
            if command.action == "stop":
                client.stop(torrent_hash)
            else:
                client.call("torrents/start", {"hashes": torrent_hash})
        finally:
            client.http.close()
        return {"action": command.action}

    @app.get("/api/system", dependencies=[Depends(require_auth)])
    def system():
        settings.data_dir.mkdir(parents=True, exist_ok=True)
        disk = shutil.disk_usage(settings.data_dir)
        cache = settings.data_dir / "cache"
        cache_bytes = (
            sum(path.stat().st_size for path in cache.rglob("*") if path.is_file())
            if cache.exists()
            else 0
        )
        return {
            "disk": {
                "total": disk.total,
                "used": disk.used,
                "free": disk.free,
            },
            "cache_bytes": cache_bytes,
            "events": repo.list_events(limit=100),
        }

    @app.get("/api/status", dependencies=[Depends(require_auth)])
    def status():
        return {key: supervisor.status(key) for key, _, _ in CHANNELS}

    @app.post("/api/jobs/prepare", dependencies=[Depends(require_auth)])
    async def prepare():
        now = datetime.now(ZoneInfo(settings.timezone))
        next_start = now.replace(hour=6, minute=0, second=0, microsecond=0)
        if next_start <= now:
            next_start += timedelta(days=1)
        try:
            results = await asyncio.to_thread(preparation.prepare_all, next_start)
        except PreparationBusy as error:
            raise HTTPException(409, str(error)) from error
        return {
            channel: (
                {"status": "ok", "entries": len(result.entries)}
                if hasattr(result, "entries")
                else {"status": "error", "error": str(result)}
            )
            for channel, result in results.items()
        }

    @app.post("/api/channels/{channel}/control", dependencies=[Depends(require_auth)])
    async def control(channel: str, command: ControlInput):
        require_channel(channel)
        if command.action not in {"start", "stop", "restart"}:
            raise HTTPException(422, "action must be start, stop or restart")
        if command.action == "start":
            await supervisor.start(channel)
        elif command.action == "stop":
            await supervisor.stop(channel)
        else:
            await supervisor.restart(channel)
        return supervisor.status(channel)

    @app.get("/api/channels/{channel}/now", dependencies=[Depends(require_auth)])
    def now_playing(channel: str):
        require_channel(channel)
        now = datetime.now(ZoneInfo(settings.timezone))
        program = repo.latest_program(channel, now)
        if not program or not program.entries:
            return {"current": None, "next": None}
        try:
            current, _ = locate_entry(program, now)
        except LookupError:
            current, _ = locate_cyclic(program, now)
        index = program.entries.index(current)
        following = program.entries[(index + 1) % len(program.entries)]
        return {
            "current": {"title": current.title, "item_id": current.item_id},
            "next": {"title": following.title, "item_id": following.item_id},
        }

    package_dir = Path(__file__).parent
    app.mount(
        "/static",
        StaticFiles(directory=package_dir / "static"),
        name="static",
    )
    templates = Jinja2Templates(directory=package_dir / "templates")

    @app.get("/", dependencies=[Depends(require_auth)])
    def dashboard(request: Request):
        return templates.TemplateResponse(
            request,
            "dashboard.html",
            {"timezone": settings.timezone, "playlist_url": f"{settings.tvh_stream_url.rstrip('/')}/playlist"},
        )

    return app
