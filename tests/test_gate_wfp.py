"""闸门的 WFP 层。

纯函数部分随时能跑。真实过滤器的测试只在管理员权限并设了 GATE_LIVE=1 时跑，
对象是复制出来的 curl（gatetest-curl.exe），不是 Claude；结束时删掉它加的全部过滤器。
"""
from __future__ import annotations

import ipaddress
import os
import shutil
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "gate"))
import wfp  # noqa: E402

FAKE = ipaddress.ip_network("198.18.0.0/16")


def test_description_round_trip():
    text = wfp.describe("block", r"\device\harddiskvolume3\x\claude.exe", r"C:\x\claude.exe")
    assert wfp.parse_description(text) == ("block", r"\device\harddiskvolume3\x\claude.exe", r"C:\x\claude.exe")
    assert wfp.parse_description("something else") is None
    assert wfp.parse_description(None) is None


def test_block_key_is_stable_per_layer_and_ignores_case():
    app = r"\device\harddiskvolume3\x\claude.exe"
    assert wfp.block_key("v4", app) == wfp.block_key("v4", app.upper())
    assert wfp.block_key("v4", app) != wfp.block_key("v6", app)


def test_permits_cover_loopback_on_both_layers_and_fake_ip():
    assert wfp.permit_networks(FAKE) == [
        ("loopback", "v4", ipaddress.ip_network("127.0.0.0/8")),
        ("loopback", "v6", ipaddress.ip_network("::1/128")),
        ("fake-ip", "v4", FAKE),
    ]


def test_guid_round_trip():
    assert wfp.GUID.of(wfp.SUBLAYER_KEY).uuid() == wfp.SUBLAYER_KEY


@pytest.mark.skipif(sys.platform != "win32", reason="Windows only")
def test_app_id_of_missing_file_is_none(tmp_path):
    assert wfp.app_id(str(tmp_path / "missing.exe")) is None
    assert wfp.app_id(sys.executable).endswith("python.exe")


# ---------------------------------------------------------------- 真实过滤器

LIVE = sys.platform == "win32" and os.environ.get("GATE_LIVE") == "1" and wfp.is_admin()


@pytest.fixture()
def local_server():
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a: Any) -> None:
            pass

        def do_GET(self) -> None:  # noqa: N802
            self.send_response(200)
            self.send_header("Content-Length", "2")
            self.end_headers()
            self.wfile.write(b"ok")

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server.server_port
    server.shutdown()
    server.server_close()


def curl(exe: Path, url: str) -> int:
    """返回 curl 的退出码：0 成功，7 连接被拒（过滤器生效时立刻返回）。"""
    return subprocess.run([str(exe), "-s", "-o", os.devnull, "--max-time", "5", "--noproxy", "*", url],
                          capture_output=True).returncode


@pytest.mark.skipif(not LIVE, reason="需要管理员权限并设 GATE_LIVE=1")
def test_live_block_permit_and_fail_closed(tmp_path, local_server):
    exe = tmp_path / "gatetest-curl.exe"
    shutil.copy(Path(os.environ["SystemRoot"]) / "System32" / "curl.exe", exe)
    loopback, outside = f"http://127.0.0.1:{local_server}/", "https://1.1.1.1/cdn-cgi/trace"
    assert curl(exe, loopback) == 0
    with wfp.Engine() as engine:
        engine.ensure_base()
        app = engine.add_block(str(exe))
        assert app and app.endswith("gatetest-curl.exe")
        try:
            time.sleep(0.3)
            assert curl(exe, loopback) == 7, "阻止过滤器应当连本机也拦"
            with wfp.Engine(dynamic=True) as session:
                ids = session.add_permits(str(exe), FAKE)
                assert len(ids) == 3
                time.sleep(0.3)
                assert curl(exe, loopback) == 0, "放行过滤器在时本机能连"
                assert curl(exe, outside) == 7, "外网照样被拦"
                kinds = sorted(o.kind for o in engine.list_ours() if o.app == app)
                assert kinds == ["block", "block", "fake-ip", "loopback", "loopback"]
            time.sleep(0.3)
            assert curl(exe, loopback) == 7, "动态会话结束后放行自动消失"
        finally:
            engine.remove_app(app)
            if not engine.list_ours():
                engine.delete_all()
    time.sleep(0.3)
    assert curl(exe, loopback) == 0
