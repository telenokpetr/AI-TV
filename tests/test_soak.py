import importlib.util
import json
import sys
import threading
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest


@pytest.fixture
def soak(monkeypatch):
    # fcntl is needed only by the NAS entry point, not the probe under test.
    if sys.platform == "win32":
        monkeypatch.setitem(sys.modules, "fcntl", SimpleNamespace())
    spec = importlib.util.spec_from_file_location("soak_test", Path(__file__).parents[1] / "scripts/soak_test.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize("width,expected", [(1920, True), (0, False)])
def test_probe_bounds_decode_load_and_requires_video_dimensions(soak, monkeypatch, tmp_path, width, expected):
    monitor = soak.Monitor.__new__(soak.Monitor)
    monitor.root = tmp_path
    (tmp_path / "data" / "soak").mkdir(parents=True)
    response = Mock()
    response.read1.return_value = b""
    opener = Mock()
    opener.open.return_value.__enter__ = Mock(return_value=response)
    opener.open.return_value.__exit__ = Mock(return_value=None)
    monitor.opener = lambda: opener
    command = Mock(return_value=json.dumps({"streams": [
        {"codec_type": "video", "width": width, "height": 1080, "nb_read_frames": "50"},
        {"codec_type": "audio", "nb_read_frames": "100"}]}).encode())
    monkeypatch.setattr(soak, "command", command)
    _, result = monitor.probe(("my", "http://nas/stream"))
    assert result["ok"] is expected
    args = command.call_args.args[0]
    assert args[args.index("-threads") + 1] == "1"
    assert args[args.index("-read_intervals") + 1] == "%+4"
    assert args[args.index("timeout") + 3] == "20"
    assert "-i" not in args and "input" not in command.call_args.kwargs
    assert args[-1].startswith("/data/soak/.decode-")
    assert not list((tmp_path / "data" / "soak").glob("*.ts"))


def test_probe_distinguishes_decoder_timeout_from_capture_failure(soak, monkeypatch, tmp_path):
    monitor = soak.Monitor.__new__(soak.Monitor)
    monitor.root = tmp_path
    (tmp_path / "data" / "soak").mkdir(parents=True)
    response = Mock()
    response.read1.return_value = b""
    opener = Mock()
    opener.open.return_value.__enter__ = Mock(return_value=response)
    opener.open.return_value.__exit__ = Mock(return_value=None)
    monitor.opener = lambda: opener
    monkeypatch.setattr(soak, "command", Mock(side_effect=soak.subprocess.TimeoutExpired("ffprobe", 25)))
    assert monitor.probe(("my", "http://nas/stream"))[1]["phase"] == "decode"
    assert not list((tmp_path / "data" / "soak").glob("*.ts"))
    opener.open.side_effect = TimeoutError()
    assert monitor.probe(("my", "http://nas/stream"))[1]["phase"] == "capture"


def test_only_one_diagnostic_probe_runs_at_a_time(soak):
    monitor = soak.Monitor.__new__(soak.Monitor)
    monitor.bad = dict.fromkeys(("my", "kids", "relax"), 0)
    monitor.base = "http://nas"
    response = Mock()
    response.read.return_value = b"#EXTINF:-1,My\nhttp://nas/my\n#EXTINF:-1,Kids\nhttp://nas/kids\n#EXTINF:-1,Relax\nhttp://nas/relax\n"
    opener = Mock()
    opener.open.return_value.__enter__ = Mock(return_value=response)
    opener.open.return_value.__exit__ = Mock(return_value=None)
    monitor.opener = lambda: opener
    active = maximum = 0
    lock = threading.Lock()

    def probe(pair):
        nonlocal active, maximum
        with lock:
            active += 1
            maximum = max(maximum, active)
        threading.Event().wait(.02)
        with lock:
            active -= 1
        return pair[0], {"ok": True}

    monitor.probe = probe
    result = monitor.decode()
    assert set(result) == {"my", "kids", "relax"}
    assert maximum == 1


def test_diagnostic_errors_do_not_count_towards_channel_restarts(soak):
    monitor = soak.Monitor.__new__(soak.Monitor)
    monitor.decode_bad = {"my": 0}
    monitor.confirmed_decode_bad = {"my": 0}
    for _ in range(4):
        monitor.observe_decoding({"my": {"ok": False, "error": "CalledProcessError"}})
    assert monitor.decode_bad["my"] == 4
    assert monitor.confirmed_decode_bad["my"] == 0
    for _ in range(3):
        monitor.observe_decoding({"my": {"ok": False, "streams": []}})
    assert monitor.confirmed_decode_bad["my"] == 3
    monitor.observe_decoding({"my": {"ok": True, "streams": []}})
    assert monitor.decode_bad["my"] == monitor.confirmed_decode_bad["my"] == 0


def test_failed_decoder_retains_one_bounded_sample_for_diagnosis(soak, monkeypatch, tmp_path):
    monitor = soak.Monitor.__new__(soak.Monitor)
    monitor.root = tmp_path
    monitor.directory = tmp_path / "data" / "soak" / "run"
    monitor.directory.mkdir(parents=True)
    response = Mock()
    response.read1.side_effect = [b"existing TS sample", b""]
    opener = Mock()
    opener.open.return_value.__enter__ = Mock(return_value=response)
    opener.open.return_value.__exit__ = Mock(return_value=None)
    monitor.opener = lambda: opener
    monkeypatch.setattr(soak, "command", Mock(side_effect=soak.subprocess.CalledProcessError(137, "ffprobe")))
    _, result = monitor.probe(("my", "http://nas/stream"))
    retained = Path(result["sample"])
    assert retained.read_bytes() == b"existing TS sample"
    assert json.loads(retained.with_suffix(".json").read_text())["returncode"] == 137
    response.read1.side_effect = [b"another sample", b""]
    monitor.probe(("my", "http://nas/stream"))
    assert retained.read_bytes() == b"existing TS sample"
    assert len(list(retained.parent.glob("*.ts"))) == 1
    assert not list((tmp_path / "data" / "soak").glob(".decode-*.ts"))
