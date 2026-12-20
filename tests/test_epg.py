import socket
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from xml.etree import ElementTree

import pytest

from iptv_manager.domain import Program, ScheduleEntry
from iptv_manager.epg import publish_xmltv, render_xmltv


START = datetime(2026, 12, 20, 6, tzinfo=timezone.utc)


def program(channel="my", title="A&B <Film>"):
    return Program(
        channel,
        START,
        (ScheduleEntry("a", title, Path("/a.mkv"), 0, 60),),
    )


def test_xmltv_contains_channels_before_programmes_and_escapes_text():
    root = ElementTree.fromstring(render_xmltv([program(), program("kids", "Дети")]))

    assert [child.tag for child in root] == ["channel", "channel", "programme", "programme"]
    assert [channel.attrib["id"] for channel in root.findall("channel")] == ["my", "kids"]
    assert root.find("programme/title").text == "A&B <Film>"
    assert root.find("programme").attrib == {
        "channel": "my",
        "start": "20261220060000 +0000",
        "stop": "20261220060100 +0000",
    }


def test_xmltv_converts_offsets_to_utc():
    local_start = datetime(2026, 12, 20, 9, tzinfo=timezone(timedelta(hours=3)))
    value = Program(
        "relax",
        local_start,
        (ScheduleEntry("a", "Тишина", Path("/a.mkv"), 30, 60),),
    )

    root = ElementTree.fromstring(render_xmltv([value]))

    assert root.find("programme").attrib["start"] == "20261220060030 +0000"
    assert root.find("programme").attrib["stop"] == "20261220060130 +0000"


@pytest.mark.skipif(not hasattr(socket, "AF_UNIX"), reason="Unix sockets are unavailable")
def test_publish_xmltv_sends_payload_to_socket(tmp_path):
    path = tmp_path / "xmltv.sock"
    received = []
    server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    server.bind(str(path))
    server.listen(1)

    def accept():
        connection, _ = server.accept()
        with connection:
            while chunk := connection.recv(1024):
                received.append(chunk)

    thread = threading.Thread(target=accept)
    thread.start()
    try:
        publish_xmltv(str(path), b"<tv>payload</tv>")
        thread.join(timeout=2)
        assert b"".join(received) == b"<tv>payload</tv>"
    finally:
        server.close()
        thread.join(timeout=2)
