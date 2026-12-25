import asyncio
import secrets
import shutil
import ipaddress
import time
from datetime import datetime
from threading import Lock
from zoneinfo import ZoneInfo

from pathlib import Path
from urllib.parse import urlparse, urlencode

from fastapi import BackgroundTasks, Depends, FastAPI, HTTPException, Request
from fastapi.responses import PlainTextResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, ConfigDict, Field

from iptv_manager.releases import refresh_releases
from iptv_manager.curation import CurationPolicy
from iptv_manager.media import MediaValidationError
from iptv_manager.access import AccessStore, basic_credentials, client_password
from iptv_manager.torrent_import import QbittorrentClient, CATEGORY
import json
from iptv_manager.preparation import PreparationBusy
from iptv_manager.domain import SourceKind, SourceSpec
from iptv_manager.scheduling import locate_cyclic, locate_entry, next_program_start
from iptv_manager.tvheadend import CHANNELS, TvheadendClient, render_input_playlist

CHANNEL_KEYS = {channel[0] for channel in CHANNELS}
SESSION_COOKIE = "ai_tv_session"
SESSION_MAX_AGE = 365 * 24 * 60 * 60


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


class AccountInput(BaseModel):
    current_password: str = Field(min_length=1, max_length=128)
    username: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]{2,63}$")
    password: str = Field(min_length=12, max_length=128)


class ClientUpdateInput(BaseModel):
    enabled: bool | None = None
    channels: list[str] | None = Field(default=None, min_length=1, max_length=3)


class CandidateInput(BaseModel):
    id: str = Field(min_length=1, max_length=160)
    excluded: bool = False
    media_id: str | None = None


def create_app(settings, repo, supervisor, hub, preparation, *, curation=None):
    app = FastAPI(title="Local IPTV Manager")
    app.supervisor = supervisor
    app.preparation = preparation
    app.curation = curation
    access = AccessStore(repo)
    access.initialize(settings.admin_user, settings.admin_password)
    internal_networks = [ipaddress.ip_network(n) for n in getattr(settings, 'internal_stream_networks',
                                                                ['127.0.0.0/8', '::1/128', '172.16.0.0/12'])]

    @app.middleware("http")
    async def embedded_prefix(request: Request, call_next):
        if request.headers.get("x-forwarded-prefix") == "/ai-tv":
            request.scope["root_path"] = "/ai-tv"
            if not request.scope["path"].startswith("/ai-tv/"):
                request.scope["path"] = "/ai-tv" + request.scope["path"]
        response = await call_next(request)
        if getattr(request.state, "admin_authenticated", False) and response.status_code < 400:
            token = request.cookies.get(SESSION_COOKIE, "")
            username = await asyncio.to_thread(access.session_username, token)
            if username is None:
                login = getattr(request.state, "session_login", None)
                html = response.headers.get("content-type", "").startswith("text/html")
                token = await asyncio.to_thread(access.create_session, *login) if login and html else None
            if token:
                response.set_cookie(SESSION_COOKIE, token, max_age=SESSION_MAX_AGE,
                                    httponly=True, secure=request.url.scheme == "https" or
                                    request.headers.get("x-forwarded-proto") == "https",
                                    samesite="strict", path="/")
        response.headers["Content-Security-Policy"] = "frame-ancestors 'self'"
        response.headers["Referrer-Policy"] = "no-referrer"
        if request.url.path.startswith(("/api/", "/iptv/", "/ai-tv/api/", "/ai-tv/iptv/")) or request.url.path.rstrip('/').endswith(('account', 'clients')):
            response.headers["Cache-Control"] = "no-store"
        return response

    def require_auth(request: Request):
        header = request.headers.get('authorization', '')
        credentials = basic_credentials(header)
        authenticated = bool(credentials and access.authenticate_admin(*credentials))
        request.state.session_login = credentials if authenticated else None
        if not header:
            username = access.session_username(request.cookies.get(SESSION_COOKIE, ""))
            if username:
                credentials = (username, "")
                authenticated = True
        if not authenticated:
            raise HTTPException(
                401, "Invalid credentials", {"WWW-Authenticate": 'Basic realm="AI-TV", charset="UTF-8"'}
            )
        if request.method not in {'GET', 'HEAD', 'OPTIONS'}:
            origin = request.headers.get('origin')
            parsed = urlparse(str(request.base_url))
            if origin and origin.rstrip('/') != f'{parsed.scheme}://{parsed.netloc}':
                raise HTTPException(403, 'Запрос с другого сайта запрещён')
        request.state.admin_authenticated = True
        return credentials

    def require_prepare_auth(request: Request):
        header = request.headers.get('authorization', '')
        if secrets.compare_digest(header, 'Bearer ' + access.worker_token()):
            return
        require_auth(request)

    def require_internal(request: Request):
        try:
            peer = ipaddress.ip_address(request.client.host)
        except ValueError:
            raise HTTPException(403, 'Internal input only')
        if not any(peer in network for network in internal_networks):
            raise HTTPException(403, 'Используйте ссылку клиента из панели')

    def require_channel(channel: str):
        if channel not in CHANNEL_KEYS:
            raise HTTPException(404, "Unknown channel")

    @app.get("/health")
    def health():
        return {"status": "ok"}

    @app.get("/ready")
    def readiness():
        unavailable = [key for key in CHANNEL_KEYS if not supervisor.status(key)["streaming"]]
        if unavailable:
            raise HTTPException(503, {"channels": sorted(unavailable)})
        return {"status": "ready"}

    @app.get("/tvheadend/channels.m3u", dependencies=[Depends(require_internal)])
    def playlist():
        return PlainTextResponse(
            render_input_playlist("http://controller:8000"),
            media_type="audio/x-mpegurl",
        )

    async def stream_response(channel: str, playback=None):
        require_channel(channel)
        queue = await hub.subscribe(channel)

        async def body():
            next_check = time.monotonic() + 5
            try:
                while True:
                    try:
                        chunk = await asyncio.wait_for(queue.get(), timeout=5)
                    except asyncio.TimeoutError:
                        chunk = None
                    if playback and time.monotonic() >= next_check:
                        if channel not in (await asyncio.to_thread(access.playback_channels, *playback) or []):
                            break
                        next_check = time.monotonic() + 5
                    if chunk is not None:
                        yield chunk
            finally:
                await hub.unsubscribe(channel, queue)

        return StreamingResponse(body(), media_type="video/mp2t")

    @app.get("/streams/{channel}", dependencies=[Depends(require_internal)])
    async def stream(channel: str):
        return await stream_response(channel)

    def playlist_url(request, username, password):
        return str(request.base_url).rstrip('/') + '/iptv/playlist.m3u?' + urlencode({'username': username, 'password': password})

    def client_view(request, row):
        return row | {'playlist_url': playlist_url(request, row['username'], row['password'])}

    @app.get('/api/account')
    def account(request: Request, credentials=Depends(require_auth)):
        return {'username': credentials[0], 'playlist_url': playlist_url(request, credentials[0], access.playback_secret())}

    @app.post('/api/account')
    def change_account(command: AccountInput, request: Request, credentials=Depends(require_auth)):
        try:
            access.change_admin(credentials[0], command.current_password, command.username, command.password)
        except PermissionError as error:
            raise HTTPException(403, str(error))
        except ValueError as error:
            raise HTTPException(409, str(error))
        return {'username': command.username, 'playlist_url': playlist_url(request, command.username, access.playback_secret())}

    @app.post('/api/account/playlist')
    def rotate_playlist(request: Request, credentials=Depends(require_auth)):
        url = playlist_url(request, credentials[0], access.playback_secret(rotate=True))
        return {"username": credentials[0], "playlist_url": url}

    @app.get('/api/clients', dependencies=[Depends(require_auth)])
    def clients(request: Request):
        return [client_view(request, row) for row in access.clients()]

    @app.post('/api/clients', dependencies=[Depends(require_auth)], status_code=201)
    def create_client(request: Request):
        client_id = access.create_automatic_client()
        return client_view(request, next(row for row in access.clients() if row['id'] == client_id))

    @app.patch('/api/clients/{client_id}', dependencies=[Depends(require_auth)])
    def update_client(client_id: str, command: ClientUpdateInput):
        if command.channels is not None and (len(set(command.channels)) != len(command.channels) or not set(command.channels) <= CHANNEL_KEYS):
            raise HTTPException(422, 'Выберите каналы My, Kids или Relax')
        try:
            access.update_client(client_id, enabled=command.enabled, channels=command.channels)
        except KeyError:
            raise HTTPException(404, 'Клиент не найден')
        return {'updated': True}

    @app.post('/api/clients/{client_id}/password', dependencies=[Depends(require_auth)])
    def reset_client_password(client_id: str, request: Request):
        try:
            access.update_client(client_id, password=client_password())
        except KeyError:
            raise HTTPException(404, 'Клиент не найден')
        return client_view(request, next(row for row in access.clients() if row['id'] == client_id))

    @app.delete('/api/clients/{client_id}', dependencies=[Depends(require_auth)])
    def delete_client(client_id: str):
        try:
            access.update_client(client_id, delete=True)
        except KeyError:
            raise HTTPException(404, 'Клиент не найден')
        return {'deleted': True}

    def require_playback(username: str, password: str):
        channels = access.playback_channels(username, password)
        if channels is None:
            raise HTTPException(401, 'Доступ к IPTV отключён или данные неверны')
        return channels

    @app.get('/iptv/playlist.m3u')
    def client_playlist(request: Request, username: str = '', password: str = ''):
        allowed = require_playback(username, password)
        base = str(request.base_url).rstrip('/')
        query = urlencode({'username': username, 'password': password})
        lines = ['#EXTM3U']
        for key, name, number in CHANNELS:
            if key in allowed:
                lines.extend([f'#EXTINF:-1 tvg-id="{key}" tvg-name="{name}" tvg-chno="{number}" group-title="AI-TV",{name}',
                              f'{base}/iptv/streams/{key}?{query}'])
        return PlainTextResponse('\n'.join(lines) + '\n', media_type='audio/x-mpegurl',
                                 headers={'Cache-Control': 'no-store', 'Content-Disposition': 'inline; filename="ai-tv.m3u"'})

    @app.get('/iptv/streams/{channel}')
    async def client_stream(channel: str, username: str = '', password: str = ''):
        require_channel(channel)
        allowed = await asyncio.to_thread(require_playback, username, password)
        if channel not in allowed:
            raise HTTPException(403, 'Канал недоступен этому клиенту')
        return await stream_response(channel, (username, password))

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

    def require_curation():
        if curation is None:
            raise HTTPException(503, "Автоподбор не настроен")

    @app.get("/api/channels/{channel}/curation", dependencies=[Depends(require_auth)])
    def candidates(channel: str):
        require_channel(channel)
        require_curation()
        return curation.catalog(channel) | {"library_files": repo.release_library(),
                                            "library_status": repo.curation_state("library")}

    @app.put("/api/channels/{channel}/curation", dependencies=[Depends(require_auth)])
    def curation_policy(channel: str, policy: CurationPolicy):
        require_channel(channel)
        require_curation()
        repo.save_curation_policy(channel, policy.model_dump())
        return policy.model_dump()

    @app.post("/api/curation/refresh", dependencies=[Depends(require_auth)], status_code=202)
    def refresh_curation(background_tasks: BackgroundTasks):
        require_curation()
        if curation.refresh_lock.locked():
            return {"status": "running"}
        background_tasks.add_task(curation.refresh)
        return {"status": "started"}

    @app.post("/api/curation/library", dependencies=[Depends(require_prepare_auth)])
    async def reconcile_library():
        require_curation()
        return await asyncio.to_thread(curation.reconcile)

    @app.post("/api/channels/{channel}/curation/item", dependencies=[Depends(require_auth)])
    async def select_candidate(channel: str, command: CandidateInput):
        require_channel(channel)
        require_curation()
        try:
            if command.media_id:
                item = next((item for item in repo.list_candidates(channel) if item["id"] == command.id), None)
                asset = repo.media_asset(command.media_id, channel)
                if item is None or asset is None:
                    raise KeyError(command.id)
                await asyncio.to_thread(curation.bind, channel, item, asset)
            else:
                repo.exclude_candidate(channel, command.id, command.excluded)
            await asyncio.to_thread(curation.reconcile)
        except KeyError:
            raise HTTPException(404, "Материал или файл не найден")
        except (ValueError, OSError, MediaValidationError) as error:
            raise HTTPException(422, str(error)) from error
        return {"updated": True}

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
            next_start = next_program_start(now)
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

    @app.post("/api/jobs/prepare-cached", dependencies=[Depends(require_prepare_auth)])
    async def prepare_cached():
        now = datetime.now(ZoneInfo(settings.timezone))
        next_start = next_program_start(now)
        try:
            if curation:
                await asyncio.to_thread(curation.reconcile, prepare=False)
            results = await asyncio.to_thread(preparation.prepare_cached, next_start)
        except PreparationBusy as error:
            raise HTTPException(409, str(error)) from error
        return {key: {"status": "error", "error": str(value)} if isinstance(value, Exception)
                else {"status": "ok", "entries": len(value.entries)}
                for key, value in results.items()}

    def qbit_client():
        url = getattr(settings, "qbittorrent_url", None)
        path = getattr(settings, "qbittorrent_credentials", None)
        if not url:
            raise HTTPException(503, "Интеграция qBittorrent не настроена")
        try:
            return QbittorrentClient(url, json.loads(path.read_text()) if path and path.is_file() else {})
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
        torrent_hash = torrent_hash.lower()
        if command.action == "start" and repo.download_state("torrent:" + torrent_hash) == "imported":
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

    usage_lock = Lock()
    usage_snapshot = None
    usage_checked = 0.0
    tvh = TvheadendClient(settings.tvh_admin_url, settings.tvh_stream_url)

    @app.get("/api/system", dependencies=[Depends(require_auth)])
    def system():
        settings.data_dir.mkdir(parents=True, exist_ok=True)
        disk = shutil.disk_usage(settings.data_dir)
        cache = settings.data_dir / "cache"
        nonlocal usage_snapshot, usage_checked
        with usage_lock:
            if usage_snapshot is None or time.monotonic() - usage_checked >= 120:
                total = 0
                for path in cache.rglob("*"):
                    try:
                        if path.is_file():
                            total += path.stat().st_size
                    except FileNotFoundError:
                        continue
                usage_snapshot = {"cache_bytes": total, "tvheadend_online": tvh.health(),
                                  "measured_at": datetime.now().astimezone().isoformat()}
                usage_checked = time.monotonic()
        try:
            importer = json.loads((settings.data_dir / "torrent-import-status.json").read_text())
        except (OSError, ValueError):
            importer = None
        return {
            "disk": {
                "total": disk.total,
                "used": disk.used,
                "free": disk.free,
            },
            **usage_snapshot,
            "torrent_import": importer,
            "events": repo.list_events(limit=100),
        }

    @app.get("/api/status", dependencies=[Depends(require_auth)])
    def status():
        return {key: supervisor.status(key) for key, _, _ in CHANNELS}

    @app.post("/api/jobs/prepare", dependencies=[Depends(require_auth)])
    async def prepare():
        now = datetime.now(ZoneInfo(settings.timezone))
        next_start = next_program_start(now)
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

    @app.get('/clients', dependencies=[Depends(require_auth)])
    def clients_page(request: Request):
        return templates.TemplateResponse(request, 'clients.html', {})

    @app.get('/account', dependencies=[Depends(require_auth)])
    def account_page(request: Request):
        return templates.TemplateResponse(request, 'account.html', {})

    return app
