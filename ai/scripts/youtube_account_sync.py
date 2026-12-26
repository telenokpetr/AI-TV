"""Fetch the signed-in owner's YouTube home recommendations, watch history and subscriptions.

Only parsed, non-secret JSON is written to the public output folder. Raw private
responses are kept gzipped under data/youtube-account-private/raw for debugging
and are never copied to reports. Cookies are read from the caller-provided
Netscape export and are never printed or written by this script.
"""
from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import sys
import time
from collections import Counter
from datetime import datetime
from pathlib import Path
from urllib.parse import urlparse

import requests

SCRIPT_DIR = Path(__file__).resolve().parent
AGENT_ROOT = SCRIPT_DIR.parent
sys.path.insert(0, str(AGENT_ROOT / "src"))

from ai_tv_agent.youtube_account import (  # noqa: E402
    history_next_token,
    parse_history_page,
    parse_recommendation_page,
    parse_subscriptions,
    recommendation_next_token,
)

PRIVATE = AGENT_ROOT / "data" / "youtube-account-private"
RAW = PRIVATE / "raw"
OUT = AGENT_ROOT / "data" / "youtube-account-2026-12-27"
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"


def write_json(path: Path, data: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


def gzip_json(name: str, data: object) -> None:
    RAW.mkdir(parents=True, exist_ok=True)
    path = RAW / f"{name}.json.gz"
    with gzip.open(path, "wt", encoding="utf-8") as handle:
        json.dump(data, handle, ensure_ascii=False, separators=(",", ":"))


def load_cookies(path: Path) -> tuple[requests.Session, dict[str, str]]:
    session = requests.Session()
    raw: dict[str, str] = {}
    now = time.time()
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.startswith("#HttpOnly_"):
            line = line[len("#HttpOnly_") :]
        if not line or line.startswith("#"):
            continue
        cols = line.split("\t")
        if len(cols) < 7:
            continue
        domain, path_, name, value = cols[0], cols[2], cols[5], cols[6]
        raw[name] = value
        try:
            expires = int(cols[4])
        except ValueError:
            expires = 0
        if expires and expires < now:
            continue
        session.cookies.set(name, value, domain=domain, path=path_)
    if not session.cookies or "SAPISID" not in raw:
        raise SystemExit("В cookies.txt нет действующей сессии YouTube (SAPISID)")
    return session, raw


def extract_cfg(html: str) -> dict:
    import re

    cfg: dict = {}
    for match in re.finditer(r"ytcfg\.set\((\{.*?\})\);", html, re.S):
        try:
            cfg.update(json.loads(match.group(1)))
        except json.JSONDecodeError:
            continue
    if not cfg.get("LOGGED_IN") or not cfg.get("INNERTUBE_API_KEY") or not cfg.get("INNERTUBE_CONTEXT"):
        raise SystemExit("Сессия YouTube не авторизована: LOOGED_IN/контекст не получены")
    return cfg


class Client:
    def __init__(self, session: requests.Session, raw_cookies: dict[str, str], cfg: dict):
        self.session = session
        self.raw_cookies = raw_cookies
        self.cfg = cfg
        self.origin = "https://www.youtube.com"
        self.client_version = str(cfg.get("INNERTUBE_CLIENT_VERSION") or "")
        self.api_key = str(cfg["INNERTUBE_API_KEY"])
        self.context = cfg["INNERTUBE_CONTEXT"]
        self.ua = str(self.context.get("client", {}).get("userAgent") or UA)

    def headers(self, referer: str) -> dict[str, str]:
        ts = int(time.time())
        sapi = self.raw_cookies.get("SAPISID") or self.raw_cookies.get("__Secure-3PAPISID") or ""
        digest = hashlib.sha1(f"{ts} {sapi} {self.origin}".encode()).hexdigest()
        return {
            "User-Agent": self.ua,
            "Accept-Language": "ru-RU,ru;q=0.9,en;q=0.7",
            "Content-Type": "application/json",
            "X-YouTube-Client-Name": "1",
            "X-YouTube-Client-Version": self.client_version,
            "Origin": self.origin,
            "Referer": referer,
            "X-Goog-AuthUser": "0",
            "X-Origin": self.origin,
            "Authorization": f"SAPISIDHASH {ts}_{digest}",
        }

    def get_html(self, url: str, referer: str) -> str:
        response = self.session.get(url, headers={"User-Agent": self.ua, "Accept-Language": "ru-RU,ru;q=0.9,en;q=0.7", "Referer": referer}, timeout=45)
        if response.status_code != 200:
            raise RuntimeError(f"GET {url}: HTTP {response.status_code}")
        return response.text

    def post_continuation(self, token: str, referer: str) -> dict:
        body = {"context": self.context, "continuation": token}
        url = f"{self.origin}/youtubei/v1/browse"
        last = ""
        for attempt in range(4):
            try:
                response = self.session.post(url, params={"prettyPrint": "false", "key": self.api_key}, headers=self.headers(referer), json=body, timeout=45)
                if response.status_code == 429:
                    last = "HTTP 429"
                    time.sleep(5 * (attempt + 1))
                    continue
                if response.status_code != 200:
                    last = f"HTTP {response.status_code}"
                    time.sleep(2 * (attempt + 1))
                    continue
                data = response.json()
                if '"loggedOut": true' in response.text or '"loggedOut":true' in response.text:
                    last = "API вернул logged_out"
                    continue
                return data
            except (requests.RequestException, ValueError) as exc:
                last = f"{type(exc).__name__}: {exc}"
                time.sleep(2 * (attempt + 1))
        raise RuntimeError(f"Не удалось загрузить продолжение YouTube: {last}")


def extract_initial_data(html: str) -> dict:
    import re

    marker = "var ytInitialData = "
    pos = html.find(marker)
    if pos < 0:
        raise RuntimeError("В ответе нет ytInitialData")
    start = pos + len(marker)
    decoder = json.JSONDecoder()
    data, _ = decoder.raw_decode(html[start:])
    return data


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--cookies", default=r"C:\Users\Admin\Downloads\cookies.txt")
    parser.add_argument("--history-pages", type=int, default=80)
    parser.add_argument("--home-pages", type=int, default=12)
    parser.add_argument("--home-target", type=int, default=120)
    parser.add_argument("--delay", type=float, default=0.35)
    args = parser.parse_args()
    PRIVATE.mkdir(parents=True, exist_ok=True)
    OUT.mkdir(parents=True, exist_ok=True)

    session, raw_cookies = load_cookies(Path(args.cookies))
    home_html = session.get("https://www.youtube.com/", headers={"User-Agent": UA, "Accept-Language": "ru-RU,ru;q=0.9,en;q=0.7"}, timeout=45).text
    cfg = extract_cfg(home_html)
    client = Client(session, raw_cookies, cfg)
    fetched_at = datetime.now().astimezone().isoformat(timespec="seconds")
    print("authenticated: yes, client", client.client_version, flush=True)

    # --- home recommendations ---
    home_data = extract_initial_data(home_html)
    gzip_json("home-page-001", home_data)
    home_regular: list[dict] = []
    home_shorts: list[dict] = []
    seen_ids: set[str] = set()
    seen_shorts: set[str] = set()
    token = recommendation_next_token(home_data)
    used_tokens: set[str] = set()
    pages = 0
    while pages < args.home_pages:
        if pages == 0:
            data = home_data
        else:
            if not token or token in used_tokens:
                break
            used_tokens.add(token)
            data = client.post_continuation(token, "https://www.youtube.com/")
        pages += 1
        if pages > 1:
            gzip_json(f"home-page-{pages:03d}", data)
        regular, shorts = parse_recommendation_page(data)
        added = 0
        for item in regular:
            if item["video_id"] in seen_ids:
                continue
            seen_ids.add(item["video_id"])
            item["feed_position"] = len(home_regular) + 1
            home_regular.append(item)
            added += 1
        for item in shorts:
            if item["video_id"] in seen_shorts:
                continue
            seen_shorts.add(item["video_id"])
            item["shelf_position"] = len(home_shorts) + 1
            home_shorts.append(item)
        next_token = recommendation_next_token(data)
        print(f"home page {pages}: regular+{added} total {len(home_regular)}, shorts total {len(home_shorts)}, next={bool(next_token)}", flush=True)
        token = next_token
        if len(home_regular) >= args.home_target:
            break
        time.sleep(args.delay)
    home_pages_fetched = pages
    # Keep the number of Shorts only from pages actually included.
    # (home_shorts is already deduped; if target stopped mid-page it is fine.)

    # --- full watch history ---
    history_data = extract_initial_data(client.get_html("https://www.youtube.com/feed/history", "https://www.youtube.com/"))
    history_pages_raw: list[dict] = []
    history_events: list[dict] = []
    seen_video: set[str] = set()
    token = history_next_token(history_data)
    used_tokens = set()
    pages = 0
    while pages < args.history_pages:
        if pages == 0:
            data = history_data
        else:
            if not token or token in used_tokens:
                break
            used_tokens.add(token)
            data = client.post_continuation(token, "https://www.youtube.com/feed/history")
            time.sleep(args.delay)
        pages += 1
        gzip_json(f"history-page-{pages:03d}", data)
        records = parse_history_page(data)
        for record in records:
            record["event_index"] = len(history_events) + 1
            history_events.append(record)
            seen_video.add(record["video_id"])
        labels = Counter(r["watched_date_label"] for r in records)
        print(f"history page {pages}: events={len(records)} total_events={len(history_events)} unique={len(seen_video)} dates={dict(labels)} next={bool(history_next_token(data))}", flush=True)
        token = history_next_token(data)
        if not token:
            break

    # --- subscriptions ---
    channels_data = extract_initial_data(client.get_html("https://www.youtube.com/feed/channels", "https://www.youtube.com/"))
    gzip_json("channels", channels_data)
    subscriptions = parse_subscriptions(channels_data)

    write_json(OUT / "history-events.json", {"fetched_at": fetched_at, "total_events": len(history_events), "entries": history_events})
    write_json(OUT / "recommendations.json", {"fetched_at": fetched_at, "pages_fetched": home_pages_fetched, "regular": home_regular, "shorts": home_shorts})
    write_json(OUT / "subscriptions.json", {"fetched_at": fetched_at, "total": len(subscriptions), "channels": subscriptions})
    print(json.dumps({"fetched_at": fetched_at, "history_events": len(history_events), "history_unique": len(seen_video), "history_pages": pages, "home_pages": home_pages_fetched, "home_regular": len(home_regular), "home_shorts": len(home_shorts), "subscriptions": len(subscriptions)}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
