import httpx

CHANNELS = (("my", "My", 1), ("kids", "Kids", 2), ("relax", "Relax", 3))


def render_input_playlist(base_url: str) -> str:
    lines = ["#EXTM3U"]
    for key, name, number in CHANNELS:
        lines.append(
            f'#EXTINF:-1 tvg-id="{key}" tvg-name="{name}" tvg-chno="{number}",{name}'
        )
        lines.append(f"{base_url.rstrip('/')}/streams/{key}")
    return "\n".join(lines) + "\n"


class TvheadendClient:
    def __init__(self, admin_url: str, stream_url: str):
        self.admin_url = admin_url.rstrip("/")
        self.stream_url = stream_url.rstrip("/")
        self.health_url = f"{self.admin_url}/ping"

    def health(self) -> bool:
        try:
            response = httpx.get(self.health_url, timeout=5)
        except httpx.HTTPError:
            return False
        return response.status_code == 200 and "PONG" in response.text

    def playlist_url(self) -> str:
        return f"{self.stream_url}/playlist"
