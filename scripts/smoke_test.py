import argparse
import urllib.request

PACKET_SIZE = 188
SYNC_BYTE = 0x47


def find_mpegts_sync(data: bytes) -> int:
    for offset in range(min(PACKET_SIZE, len(data))):
        positions = range(offset, len(data), PACKET_SIZE)
        if len(positions) >= 2 and all(data[position] == SYNC_BYTE for position in positions):
            return offset
    raise AssertionError("MPEG-TS sync bytes not found")


def check_deployment(base: str, opener=urllib.request.urlopen) -> dict:
    base = base.rstrip("/")
    streams = []
    for channel in ("my", "kids", "relax"):
        with opener(f"{base}/streams/{channel}", timeout=20) as response:
            data = response.read(PACKET_SIZE * 14)
        assert len(data) >= PACKET_SIZE * 2, (channel, len(data))
        offset = find_mpegts_sync(data)
        streams.append(channel)
        print(f"{channel}: MPEG-TS sync OK (offset {offset})")

    with opener(f"{base}/tvheadend/channels.m3u", timeout=5) as response:
        playlist = response.read().decode("utf-8")
    channels = playlist.count("#EXTINF")
    assert channels == 3, f"Expected three M3U channels, got {channels}"
    print("M3U OK: My, Kids, Relax")
    return {"streams": streams, "channels": channels}


def main():
    parser = argparse.ArgumentParser(description="Check three-channel MPEG-TS and M3U output")
    parser.add_argument("--base", default="http://localhost:8080")
    args = parser.parse_args()
    check_deployment(args.base)


if __name__ == "__main__":
    main()
