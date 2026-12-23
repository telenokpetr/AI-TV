"""Preview the same ranked YouTube feed used by nightly preparation."""
import json
from dataclasses import asdict

from iptv_manager.config import Settings
from iptv_manager.sources import YtDlpGateway


def main():
    settings = Settings()
    gateway = YtDlpGateway(settings.data_dir / "cache", settings.cookie_file)
    videos = gateway.recommendations()
    print(json.dumps([asdict(video) for video in videos], ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
