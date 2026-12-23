"""Register the AI-TV URL application on a TerraMaster TOS desktop."""
import argparse
import json
import shutil
import subprocess
from urllib.parse import urlparse
from pathlib import Path


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", required=True)
    parser.add_argument("--icon", type=Path, required=True)
    args = parser.parse_args()
    url = urlparse(args.url)
    if url.scheme not in {"http", "https"} or not url.hostname or url.username or url.path not in {"", "/"} or url.query:
        raise SystemExit("A full HTTP origin is required")
    target = Path("/etc/tos/modules/index.json")
    original = target.read_bytes()
    modules = json.loads(original)
    entry = {
        "id":"ai_tv","name":"AI-TV — управление","icon":"/images/ai-tv.png",
        "type":"iframe","resize":True,"role":["root","default"],
        "path":"/ai-tv/","open_path":False,"typesOf":"native",
        "desktopShow":True,"navigationBarShow":True,
        "maxmin": False,
    }
    modules = [item for item in modules if item.get("id") != "ai_tv"] + [entry]
    backup = target.with_name("index.before-ai-tv.json")
    if not backup.exists():
        backup.write_bytes(original)
    icon = Path("/usr/www/images/ai-tv.png")
    shutil.copyfile(args.icon,icon)
    icon.chmod(0o644)
    temporary = target.with_suffix(".tmp")
    temporary.write_text(json.dumps(modules,ensure_ascii=False,indent=2))
    temporary.chmod(target.stat().st_mode & 0o777)
    proxy = Path("/etc/nginx/conf.d/ai-tv.conf")
    old_proxy = proxy.read_bytes() if proxy.exists() else None
    proxy.write_text("""location /ai-tv/ {
    access_log off;
    proxy_pass UPSTREAM/;
    proxy_set_header Host $http_host;
    proxy_set_header X-Forwarded-Prefix /ai-tv;
    proxy_set_header X-Forwarded-Proto $scheme;
    proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
    proxy_read_timeout 14400s;
    proxy_request_buffering off;
}
""".replace("UPSTREAM", args.url.rstrip("/")))
    if subprocess.run(["nginx", "-t"], capture_output=True).returncode:
        if old_proxy is None:
            proxy.unlink()
        else:
            proxy.write_bytes(old_proxy)
        temporary.unlink()
        raise SystemExit("TOS proxy configuration failed validation")
    temporary.replace(target)
    subprocess.run(["nginx", "-s", "reload"], check=True)
    print("AI-TV management desktop window registered")


if __name__ == "__main__":
    main()
