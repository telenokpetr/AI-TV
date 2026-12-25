"""Observe an installed NAS deployment for 24 hours, including real TVH decoding."""
import argparse
import fcntl
import json
import shutil
from pathlib import Path
import subprocess
import tempfile
import time
import urllib.parse
import urllib.request
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

ZONE = ZoneInfo("Europe/Saratov")
CONTROLLER = "local-iptv-manager-controller-1"
SNAPSHOT = '''
import os,json,time,sqlite3,httpx
from pathlib import Path
from datetime import datetime
from zoneinfo import ZoneInfo
from iptv_manager.repository import Repository
from iptv_manager.scheduling import locate_cyclic
now=datetime.now(ZoneInfo("Europe/Saratov"))
with httpx.Client(base_url="http://127.0.0.1:8000",auth=(os.environ["IPTV_ADMIN_USER"],os.environ["IPTV_ADMIN_PASSWORD"]),timeout=10) as c:
    response=c.get("/api/status");response.raise_for_status();status=response.json()
repo=Repository(Path("/data/db/manager.db"))
result={"channels":status,"programs":{},"preparation":[]}
uptime=float(Path("/proc/uptime").read_text().split()[0])
for key,state in status.items():
    program=repo.latest_program(key,now)
    if not program:continue
    entry,elapsed=locate_cyclic(program,now)
    p={"start":program.start_at.isoformat(),"item_id":entry.item_id,"expected_path":str(entry.path),
       "entry_elapsed":round(elapsed,2),"remaining":round(entry.duration-elapsed,2)}
    pid=state["pid"]
    try:
        args=Path(f"/proc/{pid}/cmdline").read_bytes().decode().split("\\0")
        age=uptime-float(Path(f"/proc/{pid}/stat").read_text().rsplit(")",1)[1].split()[19])/os.sysconf("SC_CLK_TCK")
        p["actual_path"]=args[args.index("-i")+1]
        p["position_error"]=round(float(args[args.index("-ss")+1])+age-entry.source_offset-elapsed,2)
        p["matches"]=p["actual_path"]==str(entry.path) and abs(p["position_error"])<15
    except (OSError,ValueError,IndexError):p["matches"]=False
    result["programs"][key]=p
with repo.connect() as db:
    result["preparation"]=[dict(r) for r in db.execute("select created_at,channel,kind,message from events where kind in ('prepare_success','prepare_error') order by id desc limit 24")]
try:result["importer"]=json.loads(Path("/data/torrent-import-status.json").read_text())
except (OSError,ValueError):result["importer"]={"error":"status unavailable"}
print(json.dumps(result))
'''


def command(args, **kwargs):
    return subprocess.run(args, capture_output=True, timeout=kwargs.pop("timeout", 40),
                          check=True, **kwargs).stdout


def save(path, value):
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2))
    temporary.replace(path)


class Monitor:
    def __init__(self, root, duration, resume=False):
        self.root = root
        self.started = datetime.now(ZONE)
        self.end = self.started + timedelta(hours=duration)
        self.directory = root / "data" / "soak" / self.started.strftime("%Y%m%d-%H%M%S")
        self.summary = {"start_at": self.started.isoformat(), "end_at": self.end.isoformat(),
                        "state": "running", "samples": 0, "issues": 0, "repairs": [],
                        "directory": str(self.directory)}
        if resume:
            active = json.loads((root / "data" / "soak" / "active.json").read_text())
            self.directory = Path(active["directory"])
            self.summary = json.loads((self.directory / "summary.json").read_text())
            self.started = datetime.fromisoformat(self.summary["start_at"])
            self.end = datetime.fromisoformat(self.summary["end_at"])
        self.directory.mkdir(parents=True, exist_ok=True)
        self.bad = {key: 0 for key in ("my", "kids", "relax")}
        self.decode_bad = self.bad.copy()
        self.confirmed_decode_bad = self.bad.copy()
        self.last_repair = {key: 0.0 for key in self.bad}
        self.previous_errors = {key: None for key in self.bad}
        self.previous_stalls = {key: 0 for key in self.bad}
        if resume:
            for repair in self.summary["repairs"]:
                age = (datetime.now(ZONE) - datetime.fromisoformat(repair["at"])).total_seconds()
                self.last_repair[repair["channel"]] = time.monotonic() - max(0, age)
            for line in (self.directory / "samples.jsonl").read_text().splitlines():
                self.observe_incidents(json.loads(line))
        self.settings = {}
        for line in (root / ".env").read_text().splitlines():
            if "=" in line:
                key, value = line.split("=", 1)
                if key in {"LAN_IP", "VIEWER_USER", "VIEWER_PASSWORD"}:
                    self.settings[key] = value.strip().strip('"').strip("'")
        self.base = "http://" + self.settings["LAN_IP"] + ":9981"

    def observe_incidents(self, sample):
        for key, state in sample.get("channels", {}).items():
            error = state.get("last_error")
            count = state.get("stall_restarts", 0)
            new_error = error and error != self.previous_errors[key]
            new_stall = count > self.previous_stalls[key]
            if new_error or new_stall:
                incident = {"at": sample["at"], "channel": key,
                            "error": error, "stall_restarts": count}
                incidents = self.summary.setdefault("incidents", [])
                if incident not in incidents:
                    incidents.append(incident)
                    self.summary["issues"] += 1
            self.previous_errors[key] = error
            self.previous_stalls[key] = count

    def opener(self):
        manager = urllib.request.HTTPPasswordMgrWithDefaultRealm()
        manager.add_password(None, self.base, self.settings["VIEWER_USER"],
                             self.settings["VIEWER_PASSWORD"])
        return urllib.request.build_opener(urllib.request.HTTPDigestAuthHandler(manager),
                                          urllib.request.HTTPBasicAuthHandler(manager))

    def probe(self, pair):
        key, url = pair
        probe_started = time.monotonic()
        phase = "capture"
        temporary = None
        try:
            with self.opener().open(url, timeout=12) as response:
                started = time.monotonic()
                data = bytearray()
                while time.monotonic() - started < 5 and len(data) < 12_000_000:
                    chunk = response.read1(65536)
                    if not chunk:
                        break
                    data.extend(chunk)
            phase = "decode"
            # A bounded decoder may exit before docker exec has consumed stdin.
            # Share a temporary file instead, and bound the decoder independently
            # of the Docker client so a client timeout cannot leave it running.
            with tempfile.NamedTemporaryFile(dir=self.root / "data" / "soak", prefix=".decode-",
                                             suffix=".ts", delete=False) as stream:
                temporary = Path(stream.name)
                stream.write(data)
            temporary.chmod(0o644)
            source = "/data/soak/" + temporary.name
            raw = command(["docker", "exec", CONTROLLER, "timeout", "-s", "KILL", "20", "ffprobe", "-v", "quiet",
                           "-threads", "1", "-f", "mpegts", "-read_intervals", "%+4", "-count_frames", "-show_entries",
                           "stream=codec_type,width,height,nb_read_frames", "-of", "json", source], timeout=25)
            streams = json.loads(raw).get("streams", [])
            ok = all(any(s.get("codec_type") == track and
                         int(s.get("nb_read_frames", "0")) > 0 and
                         (track != "video" or s.get("width", 0) > 0 and s.get("height", 0) > 0)
                         for s in streams)
                     for track in ("video", "audio"))
            return key, {"ok": ok, "streams": streams, "bytes": len(data)}
        except Exception as error:
            retained = None
            if temporary is not None and isinstance(error, subprocess.CalledProcessError):
                folder = self.directory / "failed-probes"
                folder.mkdir(exist_ok=True)
                retained = folder / (key + ".ts")
                if not retained.exists():
                    shutil.copyfile(temporary, retained)
                    save(retained.with_suffix(".json"), {"at": datetime.now(ZONE).isoformat(),
                         "channel": key, "returncode": error.returncode,
                         "seconds": round(time.monotonic() - probe_started, 2)})
            return key, {"ok": False, "error": type(error).__name__, "phase": phase,
                         "returncode": getattr(error, "returncode", None),
                         "seconds": round(time.monotonic() - probe_started, 2),
                         "sample": str(retained) if retained else None,
                         "detail": (getattr(error, "stderr", None) or b"").decode(errors="replace")[-400:]}
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)

    def decode(self):
        with self.opener().open(self.base + "/playlist", timeout=12) as response:
            lines = response.read(65536).decode().splitlines()
        key = None
        pairs = []
        for line in lines:
            if line.startswith("#EXTINF"):
                key = line.rsplit(",", 1)[-1].strip().lower()
            elif line.startswith("http") and key in self.bad:
                parsed = urllib.parse.urlsplit(line)
                pairs.append((key, self.base + parsed.path + ("?" + parsed.query if parsed.query else "")))
        # Preserve CPU headroom for the three real-time channel decoders.
        result = dict(self.probe(pair) for pair in pairs)
        for key in self.bad:
            result.setdefault(key, {"ok": False, "error": "missing playlist entry"})
        return result

    def restart(self, key):
        script = '''import os,httpx,sys
r=httpx.post("http://127.0.0.1:8000/api/channels/"+sys.argv[1]+"/control",json={"action":"restart"},auth=(os.environ["IPTV_ADMIN_USER"],os.environ["IPTV_ADMIN_PASSWORD"]),timeout=20)
r.raise_for_status()
'''
        command(["docker", "exec", "-i", CONTROLLER, "python", "-c", script, key])
        self.last_repair[key] = time.monotonic()
        self.summary["repairs"].append({"at": datetime.now(ZONE).isoformat(), "channel": key})

    def observe_decoding(self, results):
        for key, result in results.items():
            self.decode_bad[key] = 0 if result["ok"] else self.decode_bad[key] + 1
            # A failed diagnostic process is inconclusive about stream validity.
            # Keep retrying it, but never restart a healthy channel for that alone.
            confirmed = not result["ok"] and "streams" in result and "error" not in result
            self.confirmed_decode_bad[key] = self.confirmed_decode_bad[key] + 1 if confirmed else 0

    def run(self):
        active_path = self.root / "data" / "soak" / "active.json"
        active = json.loads(active_path.read_text()) if active_path.exists() else {}
        save(active_path, {**active, **self.summary})
        last_decode = 0.0
        while datetime.now(ZONE) < self.end:
            now = datetime.now(ZONE)
            sample = {"at": now.isoformat()}
            boundary = now.hour == 6 and now.minute < 12 or now.hour == 5 and now.minute >= 55
            try:
                sample.update(json.loads(command(["docker", "exec", "-i", CONTROLLER,
                                                   "python", "-c", SNAPSHOT])))
                self.observe_incidents(sample)
                boundary = boundary or any(p.get("remaining", 86400) < 90 or
                                           p.get("entry_elapsed", 86400) < 45
                                           for p in sample["programs"].values())
                for key in self.bad:
                    ok = sample["channels"][key]["streaming"] and sample["programs"].get(key, {}).get("matches", False)
                    self.bad[key] = 0 if ok else self.bad[key] + 1
                decode_interval = 30 if any(self.decode_bad.values()) else (60 if boundary else 600)
                if time.monotonic() - last_decode > decode_interval or max(self.bad.values()) >= 3:
                    sample["decoding"] = self.decode()
                    last_decode = time.monotonic()
                    self.observe_decoding(sample["decoding"])
                sample["bad_counts"] = self.bad.copy()
                sample["decode_bad_counts"] = self.decode_bad.copy()
                sample["confirmed_decode_bad_counts"] = self.confirmed_decode_bad.copy()
                for key, failures in self.bad.items():
                    repairs = sum(r["channel"] == key for r in self.summary["repairs"])
                    if max(failures, self.confirmed_decode_bad[key]) >= 3 and repairs < 3 and time.monotonic() - self.last_repair[key] > 1800:
                        self.restart(key)
                        sample.setdefault("restarted", []).append(key)
                        self.bad[key] = 0
                        self.decode_bad[key] = 0
                        self.confirmed_decode_bad[key] = 0
                failed_decode = any(not result["ok"] for result in sample.get("decoding", {}).values())
                if any(sample["bad_counts"].values()) or failed_decode or sample.get("importer", {}).get("error"):
                    self.summary["issues"] += 1
            except Exception as error:
                sample["error"] = type(error).__name__
                self.summary["issues"] += 1
            with (self.directory / "samples.jsonl").open("a") as stream:
                stream.write(json.dumps(sample, ensure_ascii=False) + "\n")
            self.summary["samples"] += 1
            self.summary["last_at"] = sample["at"]
            save(self.directory / "summary.json", self.summary)
            time.sleep(10 if boundary else 60)
        self.summary["state"] = "completed"
        save(self.directory / "summary.json", self.summary)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, default=Path("/Volume1/local-iptv-manager"))
    parser.add_argument("--hours", type=float, default=24)
    parser.add_argument("--resume", action="store_true")
    args = parser.parse_args()
    (args.root / "data" / "soak").mkdir(parents=True, exist_ok=True)
    lock = (args.root / "data" / "soak" / "monitor.lock").open("a")
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    Monitor(args.root, args.hours, args.resume).run()
