"""闸门：找到 Clash 的控制接口、读它的回应。"""
from __future__ import annotations

import ipaddress
import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "gate"))
import clash_api as ca  # noqa: E402

RUNTIME = """\
mixed-port: 7897
secret: 'abc 123'
external-controller: ''
external-controller-pipe: \\\\.\\pipe\\verge-mihomo-sidecar-release-7a7a
dns:
  enable: true
  enhanced-mode: fake-ip
  fake-ip-range: 198.18.0.1/16
"""
PIPES = ["mojo.1", "verge-mihomo-production-7a7a", "other"]


def test_controller_uses_the_pipe_that_really_exists():
    ctrl = ca.find_controller(RUNTIME, PIPES)
    assert ctrl.pipe == r"\\.\pipe\verge-mihomo-production-7a7a"
    assert ctrl.secret == "abc 123" and ctrl.tcp is None


def test_controller_prefers_the_configured_pipe_when_present():
    ctrl = ca.find_controller(RUNTIME, [*PIPES, "verge-mihomo-sidecar-release-7a7a"])
    assert ctrl.pipe == r"\\.\pipe\verge-mihomo-sidecar-release-7a7a"


def test_controller_falls_back_to_tcp():
    runtime = "external-controller: 0.0.0.0:9097\nsecret: s\n"
    ctrl = ca.find_controller(runtime, [])
    assert ctrl.pipe is None and ctrl.tcp == ("127.0.0.1", 9097) and ctrl.secret == "s"


def test_no_controller_at_all():
    assert ca.find_controller("mixed-port: 7897\n", []) == ca.Controller(None, None, None)


def test_fake_ip_net_from_dns_section_or_default():
    assert ca.fake_ip_net(RUNTIME) == ipaddress.ip_network("198.18.0.0/16")
    assert ca.fake_ip_net("dns:\n  fake-ip-range: '28.0.0.1/8'\n") == ipaddress.ip_network("28.0.0.0/8")
    assert ca.fake_ip_net("mixed-port: 1\n") == ipaddress.ip_network("198.18.0.0/16")
    assert ca.fake_ip_net("dns:\n  fake-ip-range: nonsense\n") == ipaddress.ip_network("198.18.0.0/16")


def test_parse_response_content_length_and_chunked():
    body = json.dumps({"mode": "rule"}).encode()
    plain = b"HTTP/1.1 200 OK\r\nContent-Length: %d\r\n\r\n%s" % (len(body), body)
    assert ca.parse_response(plain) == {"mode": "rule"}
    chunked = (b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n"
               + b"%x\r\n%s\r\n" % (5, body[:5]) + b"%x\r\n%s\r\n" % (len(body) - 5, body[5:]) + b"0\r\n\r\n")
    assert ca.parse_response(chunked) == {"mode": "rule"}


def test_parse_response_rejects_errors_and_garbage():
    with pytest.raises(ca.ClashError, match="401"):
        ca.parse_response(b"HTTP/1.1 401 Unauthorized\r\nContent-Length: 0\r\n\r\n")
    with pytest.raises(ca.ClashError):
        ca.parse_response(b"no headers here")
    with pytest.raises(ca.ClashError):
        ca.parse_response(b"HTTP/1.1 200 OK\r\nContent-Length: 3\r\n\r\n{x}")


def test_response_complete_detection():
    assert not ca.response_complete(b"HTTP/1.1 200 OK\r\nContent-Length: 10\r\n\r\n12345")
    assert ca.response_complete(b"HTTP/1.1 200 OK\r\nContent-Length: 5\r\n\r\n12345")
    assert not ca.response_complete(b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n5\r\nabcde\r\n")
    assert ca.response_complete(b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n5\r\nabcde\r\n0\r\n\r\n")


@pytest.fixture()
def controller():
    seen: dict[str, Any] = {}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a: Any) -> None:
            pass

        def do_GET(self) -> None:  # noqa: N802
            seen["auth"] = self.headers.get("Authorization")
            data = {"/configs": {"mode": "rule", "mixed-port": 7897},
                    "/rules": {"rules": [{"type": "Match", "payload": "", "proxy": "P"}]},
                    "/proxies": {"proxies": {"P": {"type": "Vless"}}}}[self.path]
            body = json.dumps(data).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield ca.Controller(None, ("127.0.0.1", server.server_port), "tok"), seen
    server.shutdown()
    server.server_close()


def test_snapshot_over_tcp_sends_the_secret(controller):
    ctrl, seen = controller
    configs, rules, proxies = ca.snapshot(ctrl)
    assert configs["mode"] == "rule" and rules[0]["type"] == "Match" and proxies["P"]["type"] == "Vless"
    assert seen["auth"] == "Bearer tok"


def test_get_without_controller_raises():
    with pytest.raises(ca.ClashError, match="控制接口"):
        ca.get(ca.Controller(None, None, None), "/configs")


def test_proxy_url_from_configs():
    assert ca.proxy_url({"mixed-port": 7897, "port": 0}) == "http://127.0.0.1:7897"
    assert ca.proxy_url({"mixed-port": 0, "port": 7890}) == "http://127.0.0.1:7890"
    assert ca.proxy_url({}) is None
