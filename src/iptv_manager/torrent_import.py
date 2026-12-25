"""Stop completed series torrents and publish their verified video files."""
import hashlib
import json
import os
import re
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path, PurePosixPath

import httpx

from iptv_manager.media import LocalScanner, MediaValidator

CATEGORY = "iptv-my-series"
CATEGORIES = {
    CATEGORY: ("my", "/series"),
    "iptv-my-movies": ("my", "/library/My/Movies"),
    "iptv-relax-movies": ("relax", "/library/Relax/Movies"),
    "iptv-relax-series": ("relax", "/library/Relax/Series"),
    "iptv-relax-shows": ("relax", "/library/Relax/Shows"),
    "iptv-kids-movies": ("kids", "/library/Kids/Movies"),
    "iptv-kids-series": ("kids", "/library/Kids/Series"),
    "iptv-kids-gaming": ("kids", "/library/Kids/Gaming"),
}


class QbittorrentAuthError(RuntimeError):
    pass


class QbittorrentClient:
    def __init__(self, base_url, credentials):
        self.base = base_url.rstrip("/")
        self.credentials = credentials
        self.http = httpx.Client(base_url=self.base + "/api/v2/", timeout=20,
                                 headers={"Referer": self.base, "Origin": self.base})
        try:
            # qBittorrent can authorize a configured LAN subnet without a password.
            probe = self.http.get("app/version")
            if probe.status_code != 200:
                self.login()
        except Exception:
            self.http.close()
            raise

    def login(self):
        response = self.http.post("auth/login", data=self.credentials)
        if response.status_code in {401, 403}:
            raise QbittorrentAuthError(f"qBittorrent: вход отклонён (HTTP {response.status_code})")
        response.raise_for_status()
        if response.content not in (b"Ok.", b""):
            raise QbittorrentAuthError("qBittorrent отклонил данные входа")

    def call(self, endpoint, data=None, files=None):
        response = self.http.get(endpoint) if data is None and files is None else self.http.post(endpoint, data=data, files=files)
        if response.status_code in {401,403}:
            self.login()
            response = self.http.get(endpoint) if data is None and files is None else self.http.post(endpoint, data=data, files=files)
        response.raise_for_status()
        if not response.content:
            return None
        if response.content == b"Ok.":
            return {"ok": True}
        if response.content == b"Fails.":
            raise RuntimeError("qBittorrent отклонил запрос")
        return response.json()

    def stop(self, torrent_hash):
        try:
            self.call("torrents/stop", {"hashes": torrent_hash})
        except httpx.HTTPStatusError as error:
            if error.response.status_code != 404:
                raise
            self.call("torrents/pause", {"hashes": torrent_hash})
        for _ in range(10):
            rows = self.call("torrents/info?hashes=" + torrent_hash)
            if rows and rows[0]["state"] in {"stoppedUP","stoppedDL","pausedUP","pausedDL","missingFiles"}:
                return
            time.sleep(1)
        raise RuntimeError("Ожидание остановки раздачи")


def sync_directory(path):
    if os.name == "nt":
        return
    descriptor = os.open(path, os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def checksum(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def confined(root, relative):
    relative = PurePosixPath(relative)
    if relative.is_absolute() or ".." in relative.parts or not relative.parts:
        raise ValueError("Недопустимый путь файла раздачи")
    result = root.joinpath(*relative.parts)
    if result.absolute() != result.resolve():
        raise ValueError("Символические ссылки в импорте запрещены")
    if not result.resolve().is_relative_to(root.resolve()):
        raise ValueError("Файл находится вне каталога импорта")
    return result


class TorrentImporter:
    def __init__(self, client, repo, downloads, series, manifests, validator=None, *, channel="my", category=CATEGORY):
        self.channel, self.category = channel, category
        self.client = client
        self.repo = repo
        self.downloads = downloads
        self.series = series
        self.manifests = manifests
        self.validator = validator or MediaValidator()
        self.series.mkdir(parents=True, exist_ok=True)
        self.manifests.mkdir(parents=True, exist_ok=True)

    def save(self, path, manifest):
        temporary = path.with_suffix(".tmp")
        with temporary.open("w") as stream:
            json.dump(manifest,stream,ensure_ascii=False)
            stream.flush()
            os.fsync(stream.fileno())
        temporary.replace(path)
        sync_directory(path.parent)

    def process(self, torrent):
        key = torrent["hash"]
        if not re.fullmatch(r"[a-fA-F0-9]{40,64}", key):
            raise ValueError("Недопустимый идентификатор раздачи")
        path = self.manifests / (key + ".json")
        manifest = json.loads(path.read_text()) if path.exists() else None
        job = "torrent:" + key
        name = torrent["name"]
        size = torrent.get("size") or 0
        if manifest and manifest["state"] == "imported":
            # Repair manifests written by versions which committed them before tagging.
            if self.repo.download_state(job) != "imported":
                self.finish(job, key, name, size)
            return manifest.get("prepare_pending", False)
        if not manifest and (torrent.get("progress", 0) < 1 or torrent.get("amount_left", 1) != 0):
            state = "paused" if torrent["state"] in {"stoppedDL","pausedDL"} else "downloading"
            self.repo.update_download(job,self.channel,"torrent",name,state,
                int(size * torrent.get("progress",0)),size,torrent.get("dlspeed"),torrent.get("eta"))
            return False

        self.client.stop(key)
        self.repo.update_download(job,self.channel,"torrent",name,"checking",size,size)
        if manifest is None:
            prefix = PurePosixPath("/data/downloads")
            save_path = PurePosixPath(torrent["save_path"])
            download_path = torrent.get("download_path")
            content_path = PurePosixPath(torrent.get("content_path") or str(save_path))
            if download_path and content_path.is_relative_to(PurePosixPath(download_path)):
                save_path = PurePosixPath(download_path)
            if not save_path.is_relative_to(prefix):
                raise ValueError("Категория сериалов должна загружаться в /data/downloads")
            files = self.client.call("torrents/files?hash=" + key)
            videos = [f for f in files if f["priority"] > 0 and
                      PurePosixPath(f["name"]).suffix.lower() in LocalScanner.extensions]
            if not videos:
                raise ValueError("В выбранной раздаче нет видеофайлов")
            plan = []
            sidecars = [f for f in files if f["priority"] > 0 and PurePosixPath(f["name"]).suffix.lower() == ".nfo"]
            for file in videos + sidecars:
                if file.get("progress",0) < 1:
                    raise ValueError("Серия ещё не полностью скачана")
                source_relative = str(save_path.relative_to(prefix) / file["name"])
                source = confined(self.downloads,source_relative)
                if source.stat().st_size != file["size"]:
                    raise ValueError("Размер серии не совпадает с данными раздачи")
                if source.suffix.lower() in LocalScanner.extensions:
                    self.validator.validate(source)
                confined(self.series,file["name"])
                plan.append({"source":source_relative,"target":file["name"],
                             "size":file["size"],"sha256":checksum(source)})
            label = re.sub(r'[\/:*?"<>|]', "_",name).strip(". ")[:80] or "Series"
            manifest = {"state":"planned","folder":label + "-" + key[:8],
                        "files":plan,"prepare_pending":True}
            self.save(path,manifest)

        destination = confined(self.series,manifest["folder"])
        staging = confined(self.series,".incoming-" + key)
        if not destination.exists():
            staging.mkdir(mode=0o700,exist_ok=True)
            self.repo.update_download(job,self.channel,"torrent",name,"copying",0,size)
            transferred = 0
            started = time.monotonic()
            for file in manifest["files"]:
                source = confined(self.downloads,file["source"])
                target = confined(staging,file["target"])
                target.parent.mkdir(parents=True,exist_ok=True)
                temporary = target.with_name("." + target.name + ".copying")
                confined(staging,str(temporary.relative_to(staging)))
                with source.open("rb") as incoming, temporary.open("wb") as outgoing:
                    last_update = 0
                    for chunk in iter(lambda: incoming.read(4 * 1024 * 1024), b""):
                        outgoing.write(chunk)
                        transferred += len(chunk)
                        if time.monotonic() - last_update >= 1:
                            last_update = time.monotonic()
                            self.repo.update_download(job,self.channel,"torrent",name,"copying",
                                transferred,size,transferred/max(.1,last_update-started))
                    outgoing.flush()
                    os.fsync(outgoing.fileno())
                if temporary.stat().st_size != file["size"] or checksum(temporary) != file["sha256"]:
                    raise ValueError("Проверка скопированной серии не прошла")
                temporary.chmod(0o644)
                temporary.replace(target)
            for directory in sorted((p for p in staging.rglob("*") if p.is_dir()), reverse=True):
                sync_directory(directory)
            sync_directory(staging)
            staging.chmod(0o755)
            staging.rename(destination)
            sync_directory(self.series)

        # The complete batch is visible before any original video is removed.
        for file in manifest["files"]:
            target = confined(destination,file["target"])
            if target.stat().st_size != file["size"] or checksum(target) != file["sha256"]:
                raise ValueError("Опубликованный файл не прошёл проверку")
        manifest["state"] = "published"
        self.save(path,manifest)
        for file in manifest["files"]:
            source = confined(self.downloads,file["source"])
            if source.exists():
                if checksum(source) != file["sha256"]:
                    raise ValueError("Исходная серия изменилась во время переноса")
                source.unlink()
                sync_directory(source.parent)
        self.finish(job, key, name, size)
        manifest["state"] = "imported"
        self.save(path,manifest)
        return True

    def finish(self, job, key, name, size):
        self.client.stop(key)
        self.client.call("torrents/addTags", {"hashes":key, "tags":"iptv-imported"})
        self.repo.update_download(job,self.channel,"torrent",name,"imported",size,size)

    def tick(self):
        rows = self.client.call("torrents/info?category=" + self.category)
        pending = any(
            (data := json.loads(path.read_text())).get("prepare_pending",False)
            and data["state"] == "imported"
            for path in self.manifests.glob("*.json")
        )
        for torrent in rows:
            if torrent.get("category") != self.category:
                continue
            try:
                pending = self.process(torrent) or pending
            except Exception as error:
                self.repo.update_download("torrent:"+torrent["hash"],self.channel,"torrent",
                    torrent["name"],"error",error=str(error))
        return pending

    def prepared(self):
        for path in self.manifests.glob("*.json"):
            manifest = json.loads(path.read_text())
            if manifest["state"] == "imported" and manifest.get("prepare_pending"):
                manifest["prepare_pending"] = False
                self.save(path,manifest)


def main():
    import fcntl
    from iptv_manager.config import Settings
    from iptv_manager.repository import Repository

    settings = Settings()
    lock = (settings.data_dir / "torrent-import.lock").open("a")
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    repo = Repository(settings.data_dir / "db" / "manager.db")
    repo.init_schema()
    failures = 0
    last_error = None
    status_path = settings.data_dir / "torrent-import-status.json"
    while True:
        delay = 30
        client = None
        try:
            credentials = json.loads(settings.qbittorrent_credentials.read_text()) if settings.qbittorrent_credentials.is_file() else {}
            client = QbittorrentClient(os.environ["QBITTORRENT_URL"],credentials)
            categories = client.call("torrents/categories")
            pending = []
            for category, (channel, target) in CATEGORIES.items():
                if category not in categories:
                    client.call("torrents/createCategory", {"category": category,
                        "savePath": "/data/downloads/complete/" + category})
                manifests = settings.data_dir / "torrent-imports"
                if category != CATEGORY:
                    manifests = manifests / category
                importer = TorrentImporter(client, repo, Path("/downloads"), Path(target), manifests,
                                           channel=channel, category=category)
                if importer.tick():
                    pending.append(importer)
            if pending:
                from iptv_manager.access import AccessStore
                response = httpx.post("http://controller:8000/api/jobs/prepare-cached",
                    headers={'Authorization': 'Bearer ' + AccessStore(repo).worker_token()}, timeout=240)
                response.raise_for_status()
                result = response.json()
                failed = []
                for importer in pending:
                    if result.get(importer.channel, {}).get("status") == "ok":
                        importer.prepared()
                    else:
                        failed.append(importer.channel)
                if failed:
                    raise RuntimeError("Не подготовлены каналы: " + ", ".join(sorted(set(failed))))
            if last_error:
                repo.record_event("my", "torrent_import_recovered", "Подключение восстановлено")
            last_error = None
            failures = 0
        except Exception as error:
            failures += 1
            base = 900 if isinstance(error, QbittorrentAuthError) else 30
            delay = min(3600, base * 2 ** min(failures - 1, 7))
            message = str(error)
            if message != last_error:
                repo.record_event("my", "torrent_import_error", message)
            last_error = message
        finally:
            if client is not None:
                client.http.close()
        status = {"error": last_error, "failures": failures,
                  "next_check": (datetime.now(timezone.utc) + timedelta(seconds=delay)).isoformat()}
        temp = status_path.with_suffix(".tmp")
        temp.write_text(json.dumps(status))
        temp.replace(status_path)
        time.sleep(delay)


if __name__ == "__main__":
    main()
