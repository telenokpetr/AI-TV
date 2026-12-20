import socket
from datetime import datetime, timezone
from xml.etree.ElementTree import Element, SubElement, tostring

from iptv_manager.domain import Program

CHANNEL_NAMES = {"my": "My", "kids": "Kids", "relax": "Relax"}


def xmltv_time(value: datetime) -> str:
    return value.astimezone(timezone.utc).strftime("%Y%m%d%H%M%S +0000")


def render_xmltv(programs: list[Program]) -> bytes:
    root = Element("tv", {"generator-info-name": "local-iptv-manager"})
    channel_ids = list(dict.fromkeys(program.channel for program in programs))
    for channel_id in channel_ids:
        channel = SubElement(root, "channel", {"id": channel_id})
        SubElement(channel, "display-name").text = CHANNEL_NAMES[channel_id]

    for program in programs:
        for entry in program.entries:
            start = program.start_at.timestamp() + entry.offset
            start_at = datetime.fromtimestamp(start, timezone.utc)
            stop_at = datetime.fromtimestamp(start + entry.duration, timezone.utc)
            item = SubElement(
                root,
                "programme",
                {
                    "channel": program.channel,
                    "start": xmltv_time(start_at),
                    "stop": xmltv_time(stop_at),
                },
            )
            SubElement(item, "title").text = entry.title
    return tostring(root, encoding="utf-8", xml_declaration=True)


def publish_xmltv(socket_path: str, payload: bytes):
    client = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        client.settimeout(10)
        client.connect(socket_path)
        client.sendall(payload)
        client.shutdown(socket.SHUT_WR)
    finally:
        client.close()
