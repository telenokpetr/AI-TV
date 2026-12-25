"""Metadata recommendations and automatic admission of completed local files."""
import hashlib
import json
import re
import threading
from datetime import datetime, timedelta
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit
from xml.etree import ElementTree
from zoneinfo import ZoneInfo

import httpx
from pydantic import BaseModel, ConfigDict, Field

from iptv_manager.domain import CHANNEL_NAMES, MediaItem
from iptv_manager.media import LocalScanner
from iptv_manager.preparation import PreparationBusy
from iptv_manager.scheduling import next_program_start


class CurationPolicy(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: bool = True
    min_rating: float = Field(default=7, ge=0, le=10)
    min_votes: int = Field(default=100, ge=0, le=1_000_000)
    recent_years: int = Field(default=2, ge=1, le=10)
    max_age: int = Field(default=12, ge=0, le=17)


ROMANCE = re.compile(r"мелодрам|любов|романти|свадьб|жених|romanti|romance|love|marriage", re.I)
UNSUITABLE_GAMING = re.compile(r"18\+|хоррор|страш|казино|ставки|horror|casino|\b(?:мат|секс|убийства|blood)\b", re.I)
GAMES = re.compile(r"minecraft|майнкрафт|roblox|роблокс|fortnite|фортнайт|игр|game|бравл|brawl|lego|лего|марио|mario|sonic|соник|terraria|террар", re.I)
GAME_QUERIES = ("Майнкрафт без мата", "Roblox без мата", "Fortnite без мата",
                "популярные игры для детей без мата")
SHOW_SITES = {"u": ("Ю", "https://www.u-tv.ru/shows/"),
              "domashniy": ("Домашний", "https://domashniy.ru/projects/program")}


def title_key(text):
    return "".join(c for c in text.casefold().replace("ё", "е") if c.isalnum())


def error_label(error):
    return f"HTTP {error.response.status_code}" if isinstance(error, httpx.HTTPStatusError) else type(error).__name__


def age_value(value):
    text = (value or "").strip().upper()
    fixed = {"G": 0, "PG": 6, "TV-Y": 0, "TV-Y7": 7, "TV-G": 0, "TV-PG": 12,
             "PG-13": 13, "TV-14": 14, "R": 17, "NC-17": 18, "TV-MA": 18}
    if text in fixed:
        return fixed[text]
    match = re.fullmatch(r"(?:RU[: -]*)?(\d{1,2})\+?", text)
    return int(match[1]) if match else None


def suitable(channel, item, policy, today):
    if item.get("adult") or item["rating"] < policy.min_rating or item["votes"] < policy.min_votes:
        return False
    if item["date"] and item["date"] > today.isoformat():
        return False
    genres = set(item["genres"])
    if channel == "my":
        if genres & {16, 10762, 10764, 10763, 10767}:
            return False
        return item["kind"] == "series" or item["date"] >= (today - timedelta(days=365 * policy.recent_years)).isoformat()
    if channel == "relax":
        return (10749 in genres and not genres & {16, 27, 10752}) if item["kind"] == "movie" else (
            10766 in genres or item.get("romance", False) or bool(ROMANCE.search(item.get("description", ""))))
    return 16 in genres and bool(genres & {10751, 10762})


class ShowLinks(HTMLParser):
    def __init__(self, base):
        super().__init__()
        self.base = base
        self.link = None
        self.parts = []
        self.label = ""
        self.links = {}

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "a":
            self.link = urljoin(self.base, attrs.get("href", ""))
            self.parts = [attrs.get("title", "")]
            self.label = attrs.get("title", "")
        elif tag == "img" and self.link:
            self.parts.append(attrs.get("alt", ""))
            self.label = self.label or attrs.get("alt", "") or attrs.get("title", "")

    def handle_data(self, data):
        if self.link:
            self.parts.append(data)

    def handle_endtag(self, tag):
        if tag != "a" or not self.link:
            return
        parsed = urlsplit(self.link)
        title = " ".join((self.label or " ".join(self.parts)).split())
        path = parsed.path.rstrip("/")
        if (parsed.scheme in {"http", "https"} and parsed.hostname == urlsplit(self.base).hostname
                and re.fullmatch(r"/(?:shows|program|programmy)/[^/]+", path)
                and 3 < len(title) < 150 and title.lower() not in {"смотреть", "подробнее"}):
            self.links[self.link] = title
        self.link = None


class CatalogGateway:
    def __init__(self, integrations_file, youtube):
        self.integrations_file = integrations_file
        self.youtube = youtube

    def seerr(self, endpoint, params=None):
        settings = json.loads(self.integrations_file.read_text())["seerr"]
        with httpx.Client(base_url=settings["url"].rstrip("/") + "/api/v1/",
                          headers={"X-Api-Key": settings["api_key"], "Accept-Language": "ru"},
                          timeout=httpx.Timeout(20, connect=5)) as client:
            for attempt in range(2):
                try:
                    response = client.get(endpoint, params=params)
                    response.raise_for_status()
                    return response.json()
                except (httpx.TimeoutException, httpx.NetworkError):
                    if attempt:
                        raise

    def certification(self, kind, item_id):
        data = self.seerr(("movie/" if kind == "movie" else "tv/") + str(item_id))
        ratings = data.get("releases", {}).get("results", []) if kind == "movie" else data.get("contentRatings", {}).get("results", [])
        for country in ("RU", "US"):
            for entry in ratings:
                if entry.get("iso_3166_1") != country:
                    continue
                values = entry.get("release_dates", []) if kind == "movie" else [entry]
                ages = []
                for value in values:
                    text = value.get("certification") or value.get("rating")
                    if age_value(text) is not None:
                        ages.append(age_value(text))
                if ages:
                    return max(ages)
        return None

    def films(self, channel, kind, policy, today):
        params = {"sortBy": "vote_average.desc", "voteAverageGte": policy.min_rating,
                  "voteCountGte": policy.min_votes, "page": 1}
        if channel == "my" and kind == "movie":
            params.update(sortBy="primary_release_date.desc",
                          primaryReleaseDateGte=(today - timedelta(days=365 * policy.recent_years)).isoformat(),
                          primaryReleaseDateLte=today.isoformat())
        if channel == "relax":
            params["genre"] = "10749" if kind == "movie" else "18|10766"
        if channel == "kids":
            params.update(genre="16,10751" if kind == "movie" else "16,10762", sortBy="popularity.desc")
        endpoint = "discover/movies" if kind == "movie" else "discover/tv"
        rows = self.seerr(endpoint, params).get("results", [])
        items = []
        for row in rows:
            item_id = int(row["id"])
            votes = int(row.get("voteCount") or 0)
            rating = float(row.get("voteAverage") or 0)
            item = {"id": f"tmdb:{kind}:{item_id}", "provider_id": str(item_id),
                    "title": row.get("title") or row.get("name") or "Без названия",
                    "original_title": row.get("originalTitle") or row.get("originalName") or "",
                    "kind": kind, "source": "TMDB / Seerr", "rating": rating, "votes": votes,
                    "genres": row.get("genreIds", []), "date": row.get("releaseDate") or row.get("firstAirDate") or "",
                    "description": row.get("overview", ""), "adult": row.get("adult", False),
                    "romance": bool(ROMANCE.search(row.get("overview", "") + " " + (row.get("name") or ""))),
                    "url": f"https://www.themoviedb.org/{'movie' if kind == 'movie' else 'tv'}/{item_id}",
                    "score": (rating * votes + 650) / (votes + 100), "age": None}
            if not suitable(channel, item, policy, today):
                continue
            if channel == "kids":
                item["age"] = self.certification(kind, item_id)
                if item["age"] is None or item["age"] > policy.max_age:
                    continue
            item.pop("description")
            items.append(item)
            if channel == "kids" and len(items) == 8:
                break
        return sorted(items, key=lambda x: (x["date"] if channel == "my" and kind == "movie" else "", x["score"]), reverse=True)[:8]

    def shows(self, site):
        name, url = SHOW_SITES[site]
        response = httpx.get(url, timeout=20, follow_redirects=True)
        response.raise_for_status()
        parser = ShowLinks(url)
        parser.feed(response.text)
        if not parser.links:
            raise ValueError(f"{name}: в каталоге не найдены названия передач")
        return [{"id": "show:" + hashlib.sha256(link.encode()).hexdigest()[:20],
                 "provider_id": "", "title": title, "original_title": "", "kind": "show",
                 "source": name, "url": link, "rating": None, "votes": None, "score": 0,
                 "date": "", "age": None} for link, title in list(parser.links.items())[:24]]

    def gaming(self):
        return self.youtube.gaming_candidates(GAME_QUERIES, GAMES, UNSUITABLE_GAMING)


def local_metadata(path, root):
    """Use explicit provider IDs first, then exact titles and year in local names."""
    metadata = {"tmdb": "", "title": "", "year": "", "age": None, "kind": ""}
    sidecars = [path.with_suffix(".nfo")]
    for parent in path.parents:
        if parent == root.parent:
            break
        sidecars.append(parent / "tvshow.nfo")
    for sidecar in sidecars:
        if not sidecar.is_file() or sidecar.stat().st_size > 1_000_000:
            continue
        if not sidecar.resolve().is_relative_to(root):
            continue
        try:
            data = ElementTree.fromstring(sidecar.read_bytes())
        except (ElementTree.ParseError, OSError):
            continue
        if data.tag == "episodedetails":
            continue
        metadata["kind"] = "series" if data.tag == "tvshow" else metadata["kind"]
        tmdb = data.findtext("uniqueid[@type='tmdb']") or data.findtext("tmdbid")
        if tmdb and tmdb.isdigit():
            metadata["tmdb"] = tmdb
        metadata["title"] = data.findtext("title") or metadata["title"]
        metadata["year"] = data.findtext("year") or metadata["year"]
        metadata["age"] = age_value(data.findtext("mpaa")) if data.findtext("mpaa") else metadata["age"]
    return metadata


def matches_file(item, path, root, metadata):
    relative = path.relative_to(root)
    names = [path.stem, *relative.parts[:-1]]
    is_episode = metadata.get("kind") == "series" or bool(re.search(r"s\d{1,2}[ ._-]*e\d{1,3}", path.stem, re.I)) or any(
        part.casefold() in {"series", "сериалы", "shows", "шоу"} or re.match(r"(?i)(season|сезон)[ ._-]*\d", part)
        for part in relative.parts[:-1])
    if item["kind"] == "movie" and is_episode:
        return False
    if item["kind"] == "series" and not is_episode:
        return False
    if item["id"].startswith("tmdb:"):
        tagged = re.search(r"tmdb[-= ](\d+)", str(relative), re.I)
        explicit = metadata["tmdb"] or (tagged[1] if tagged else "")
        if explicit:
            return explicit == item["provider_id"]
    if item["kind"] == "gaming" and re.search(r"(?<![A-Za-z0-9_-])" + re.escape(item["provider_id"]) + r"(?![A-Za-z0-9_-])", path.stem):
        return True
    titles = {title_key(item["title"]), title_key(item.get("original_title", ""))} - {""}
    if metadata["title"]:
        names.append(metadata["title"])
    for name in names:
        cleaned = re.split(r"(?i)[ ._-]+s\d{1,2}[ ._-]*e\d{1,3}", name)[0]
        cleaned = re.sub(r"\s*[\[(]?(?:19|20)\d{2}[\])]?.*$", "", cleaned)
        if title_key(cleaned) not in titles:
            continue
        if item["kind"] == "movie":
            year = metadata["year"] or next(iter(re.findall(r"(?:19|20)\d{2}", str(relative))), "")
            if year != item.get("date", "")[:4]:
                continue
        return True
    return False


class CurationService:
    def __init__(self, repo, gateway, validator, library, timezone, preparation):
        self.repo, self.gateway, self.validator = repo, gateway, validator
        self.library = library
        self.zone = ZoneInfo(timezone)
        self.preparation = preparation
        self.lock = threading.RLock()
        self.refresh_lock = threading.Lock()

    def policy(self, channel):
        defaults = {"min_rating": 6, "min_votes": 10} if channel == "relax" else {}
        return CurationPolicy(**(defaults | self.repo.curation_policy(channel)))

    def catalog(self, channel):
        items = [item | {"eligible": self.eligible(channel, item)} for item in self.repo.list_candidates(channel)]
        return {"policy": self.policy(channel).model_dump(), "items": items,
                "status": self.repo.curation_state("metadata"), "library": str(self.library),
                "pending_prepare": bool(self.repo.curation_state("pending_prepare")),
                "refreshing": self.refresh_lock.locked()}

    def eligible(self, channel, item):
        if item["kind"] not in {"movie", "series"}:
            return True
        policy = self.policy(channel)
        if channel == "kids" and (item.get("age") is None or item["age"] > policy.max_age):
            return False
        return suitable(channel, item, policy, datetime.now(self.zone).date())

    def refresh(self):
        if not self.refresh_lock.acquire(blocking=False):
            return {"status": "busy"}
        try:
            return self._refresh()
        finally:
            self.refresh_lock.release()

    def _refresh(self):
        today = datetime.now(self.zone).date()
        errors, counts = {}, {}
        for channel in CHANNEL_NAMES:
            for kind in ("movie", "series"):
                group = channel + "-" + kind
                try:
                    items = self.gateway.films(channel, kind, self.policy(channel), today)
                    self.repo.replace_candidates(channel, group, items)
                    counts[group] = len(items)
                except Exception as error:
                    errors[group] = error_label(error)
        for site in SHOW_SITES:
            group = "relax-" + site
            try:
                items = self.gateway.shows(site)
                self.repo.replace_candidates("relax", group, items)
                counts[group] = len(items)
            except Exception as error:
                errors[group] = error_label(error)
        try:
            items = self.gateway.gaming()
            self.repo.replace_candidates("kids", "kids-gaming", items)
            counts["kids-gaming"] = len(items)
        except Exception as error:
            errors["kids-gaming"] = error_label(error)
        state = {"at": datetime.now(self.zone).isoformat(), "counts": counts, "errors": errors}
        self.repo.save_curation_state("metadata", state)
        self.reconcile()
        return state

    def bind(self, channel, item, asset, *, automatic=False):
        with self.lock:
            if not self.eligible(channel, item):
                raise ValueError("Материал не проходит правила канала")
            if asset.channel != channel:
                raise ValueError("Неверный канал файла")
            self.validator.validate(asset.path)
            return self.repo.admit_curated_media(asset, item["id"], automatic=automatic)

    def reconcile(self, *, prepare=True):
        with self.lock:
            root = self.library.resolve()
            linked = 0
            indexed = 0
            inspected = 0
            errors = []
            fingerprints = self.repo.library_fingerprints()
            candidates = {c: [i for i in self.repo.list_candidates(c) if i["active"] and not i["excluded"] and self.eligible(c, i)]
                          for c in CHANNEL_NAMES if self.policy(c).enabled}
            known = {c: self.repo.candidate_links(c) for c in candidates}
            paths = sorted(self.library.rglob("*")) if self.library.is_dir() else []
            for path in paths:
                if not path.is_file() or path.suffix.lower() not in LocalScanner.extensions:
                    continue
                if any(p.startswith(".") for p in path.relative_to(self.library).parts):
                    continue
                resolved = path.resolve()
                if not resolved.is_relative_to(root):
                    continue
                stat = path.stat()
                if datetime.now().timestamp() - stat.st_mtime < 120:
                    continue
                metadata = local_metadata(resolved, root)
                key = hashlib.sha256(str(path).encode()).hexdigest()[:24]
                fingerprint = (stat.st_size, stat.st_mtime_ns)
                if fingerprints.get(key) != fingerprint:
                    if inspected >= 20:
                        continue
                    inspected += 1
                    try:
                        info = self.validator.validate(path)
                        asset = MediaItem(key, "", path.stem, path, info.duration, "local", has_audio=info.has_audio)
                        self.repo.save_library_asset(asset, *fingerprint)
                        indexed += 1
                    except Exception as error:
                        errors.append({"path": str(path), "error": type(error).__name__})
                        continue
                for channel, items in candidates.items():
                    for item in items:
                        if (item["id"], key) in known[channel] or not matches_file(item, resolved, root, metadata):
                            continue
                        if channel == "kids" and metadata["age"] is not None and metadata["age"] > self.policy(channel).max_age:
                            continue
                        try:
                            saved = self.repo.media_asset(key, channel)
                            title = item["title"] if item["kind"] in {"movie", "gaming"} else item["title"] + " · " + path.stem
                            asset = MediaItem(key, channel, title, path, saved.duration, "local", has_audio=saved.has_audio)
                            linked += self.bind(channel, item, asset, automatic=True)
                            known[channel].add((item["id"], key))
                        except Exception as error:
                            errors.append({"path": str(path), "error": type(error).__name__})
            if prepare and self.repo.curation_state("pending_prepare"):
                try:
                    results = self.preparation.prepare_cached(next_program_start(datetime.now(self.zone)))
                    if all(not isinstance(result, Exception) for result in results.values()):
                        self.repo.save_curation_state("pending_prepare", False)
                except PreparationBusy:
                    pass
            state = {"at": datetime.now(self.zone).isoformat(), "linked": linked, "indexed": indexed, "errors": errors}
            self.repo.save_curation_state("library", state)
            return state
