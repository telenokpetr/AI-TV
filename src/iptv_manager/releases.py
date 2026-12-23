"""Film and TV topic discovery from RuTracker's public Atom feeds."""
import re
import json
from html.parser import HTMLParser
from http.cookiejar import MozillaCookieJar
from datetime import datetime, timedelta, timezone
from xml.etree import ElementTree

import httpx

FORUMS = {22: "Фильм", 312: "Фильм", 313: "Фильм", 9: "Сериал",
          189: "Сериал", 2366: "Сериал", 24: "ТВ-шоу", 939: "ТВ-шоу",
          2139: "Здоровье"}
RUSSIAN_FICTION = {22, 312, 9}
RELAX_SHOWS = re.compile(r"женск|здоров|жить здорово|о самом главном|доктор мясников|модный приговор|давай поженимся|красот|кулинар", re.I)


def suitable_for_relax(forum, title):
    if forum in RUSSIAN_FICTION:
        return bool(re.search(r"мелодрам", title, re.I))
    return forum in {24, 939, 2139} and bool(RELAX_SHOWS.search(title))

ATOM = "{http://www.w3.org/2005/Atom}"


def parse_feed(payload: bytes, kind: str, now: datetime):
    root = ElementTree.fromstring(payload)
    if root.tag != ATOM + "feed":
        raise ValueError("Ожидалась лента Atom")
    for entry in root.findall(ATOM + "entry"):
        date = entry.findtext(ATOM + "published") or entry.findtext(ATOM + "updated")
        title = entry.findtext(ATOM + "title")
        if not title or not date:
            continue
        try:
            published = datetime.fromisoformat(date.replace("Z", "+00:00"))
        except ValueError:
            continue
        if not published.tzinfo or not now - timedelta(days=7) <= published <= now:
            continue
        for link in entry.findall(ATOM + "link"):
            match = re.fullmatch(r"https?://(?:www\.)?rutracker\.org/forum/viewtopic\.php\?t=(\d+)", link.get("href", ""))
            if match:
                yield int(match[1]), title, kind, published.astimezone(timezone.utc).isoformat()
                break


def check_rutracker_account(cookie_file):
    jar = MozillaCookieJar(str(cookie_file))
    jar.load(ignore_discard=True)
    domains = {cookie.domain.lstrip(".") for cookie in jar}
    domains &= {"rutracker.net", "rutracker.org", "rutracker.cc"}
    if not domains:
        return {"authenticated": False}
    host = sorted(domains)[0]

    class AccountMarker(HTMLParser):
        authenticated = False

        def handle_starttag(self, tag, attrs):
            if any(name == "onclick" and "logout" in (value or "").lower() for name, value in attrs):
                self.authenticated = True

    with httpx.Client(cookies=jar, timeout=20, follow_redirects=True, max_redirects=3) as client:
        response = client.get("https://" + host + "/forum/index.php")
        response.raise_for_status()
        marker = AccountMarker()
        marker.feed(response.text)
    return {"authenticated": marker.authenticated, "host": host}


def refresh_releases(repo, cookie_file=None):
    now = datetime.now(timezone.utc)
    errors = []
    account = None
    if cookie_file and cookie_file.is_file():
        try:
            account = check_rutracker_account(cookie_file)
        except (OSError, ValueError, httpx.HTTPError):
            account = {"authenticated": False}
        status = cookie_file.with_name("rutracker-status.json")
        temporary = status.with_suffix(".tmp")
        temporary.write_text(json.dumps(account))
        temporary.replace(status)
    with httpx.Client(timeout=12) as client:
        for forum, kind in FORUMS.items():
            try:
                response = client.get(f"https://feed.rutracker.cc/atom/f/{forum}.atom")
                response.raise_for_status()
                rows = list(parse_feed(response.content, kind, now))
            except (httpx.HTTPError, ElementTree.ParseError, ValueError) as error:
                errors.append(f"{forum}: {error}")
                continue
            with repo.connect() as db:
                db.executemany("""INSERT INTO release_topics VALUES (?,?,?,?)
                    ON CONFLICT(id) DO UPDATE SET title=excluded.title, published=excluded.published""", rows)
                db.executemany("DELETE FROM relax_topics WHERE topic=?", [(row[0],) for row in rows])
                db.executemany("INSERT OR IGNORE INTO relax_topics VALUES (?)",
                               [(row[0],) for row in rows if suitable_for_relax(forum, row[1])])
    with repo.connect() as db:
        db.execute("""DELETE FROM release_topics WHERE published < ?
                      AND NOT EXISTS (SELECT 1 FROM release_picks WHERE topic=release_topics.id)""",
                   ((now - timedelta(days=7)).isoformat(),))
    if errors:
        repo.record_event(None, "source_error", "RuTracker: " + "; ".join(errors))
    return {"failed_feeds": len(errors), "feeds": len(FORUMS), "account": account}
