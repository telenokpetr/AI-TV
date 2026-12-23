"""Film and TV topic discovery from RuTracker's public Atom feeds."""
import re
from datetime import datetime, timedelta, timezone
from xml.etree import ElementTree

import httpx

FORUMS = {22: "Фильм", 313: "Фильм", 189: "Сериал", 2366: "Сериал"}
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


def refresh_releases(repo):
    now = datetime.now(timezone.utc)
    errors = []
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
    with repo.connect() as db:
        db.execute("""DELETE FROM release_topics WHERE published < ?
                      AND NOT EXISTS (SELECT 1 FROM release_picks WHERE topic=release_topics.id)""",
                   ((now - timedelta(days=7)).isoformat(),))
    if errors:
        repo.record_event(None, "source_error", "RuTracker: " + "; ".join(errors))
    return {"failed_feeds": len(errors), "feeds": len(FORUMS)}
