"""闸门后台程序的组装部分：超时、状态文件、通知命令、出口查询、读 Clash。"""
from __future__ import annotations

import ipaddress
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "gate"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import clash_api as ca  # noqa: E402
import netchecks as nc  # noqa: E402
import service as sv  # noqa: E402


def test_with_timeout_returns_raises_and_times_out():
    assert sv.with_timeout(lambda: 42, 1) == 42
    with pytest.raises(ValueError):
        sv.with_timeout(lambda: (_ for _ in ()).throw(ValueError("boom")), 1)
    with pytest.raises(TimeoutError, match="没有回应"):
        sv.with_timeout(lambda: time.sleep(2), 0.1)


def test_state_file_round_trip(tmp_path):
    path = tmp_path / "gate" / "state.json"
    sv.write_state({"safe": True, "reasons": ["中文"]}, path)
    assert sv.read_state(path) == {"safe": True, "reasons": ["中文"]}
    assert not path.with_suffix(".tmp").exists()
    path.write_text("[1]", encoding="utf-8")
    assert sv.read_state(path) is None
    assert sv.read_state(tmp_path / "missing.json") is None


def test_toast_passes_text_through_environment():
    args, env = sv.toast_command("Claude 已断网", "Clash 是 '直连' 模式")
    assert env["GATE_TITLE"] == "Claude 已断网" and env["GATE_BODY"] == "Clash 是 '直连' 模式"
    assert "直连" not in " ".join(args) and "$env:GATE_BODY" in args[-1]


def test_exit_country_prefers_cloudflare(monkeypatch):
    monkeypatch.setattr(nc, "cloudflare_colo", lambda proxy: {"loc": "us"})
    assert sv.exit_country("http://127.0.0.1:7897") == "US"


def test_exit_country_falls_back_to_ipinfo(monkeypatch):
    monkeypatch.setattr(nc, "cloudflare_colo", lambda proxy: {"error": "x"})
    monkeypatch.setitem(nc.GEO_SOURCES, "ipinfo.io", lambda proxy: {"country": "jp"})
    assert sv.exit_country("p") == "JP"
    monkeypatch.setitem(nc.GEO_SOURCES, "ipinfo.io", lambda proxy: (_ for _ in ()).throw(OSError("down")))
    assert sv.exit_country("p") is None


def test_clash_reader_finds_controller_once_and_again_after_errors(monkeypatch):
    found = []
    ctrl = ca.Controller("pipe", None, "s")

    def current_controller():
        found.append(1)
        return ctrl, "dns:\n  fake-ip-range: 28.0.0.1/8\n"

    data = {"configs": {"mode": "rule", "mixed-port": 7897},
            "rules": [{"type": "ProcessName", "payload": "claude.exe", "proxy": "N"}],
            "proxies": {"N": {"type": "Vless"}}}
    calls = {"n": 0}

    def snapshot(c):
        calls["n"] += 1
        if calls["n"] == 2:
            raise ca.ClashError("pipe gone")
        return data["configs"], data["rules"], data["proxies"]

    monkeypatch.setattr(ca, "current_controller", current_controller)
    monkeypatch.setattr(ca, "snapshot", snapshot)
    reader = sv.ClashReader()
    verdict, proxy = reader()
    assert verdict.safe and proxy == "http://127.0.0.1:7897"
    assert reader.fake == ipaddress.ip_network("28.0.0.0/8")
    with pytest.raises(ca.ClashError):
        reader()
    reader()
    assert len(found) == 2
