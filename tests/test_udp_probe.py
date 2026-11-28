"""UDP exit probe (STUN, directly and through a SOCKS5 proxy) and the UDP finding."""
from __future__ import annotations

import socket
import struct
import sys
import threading
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import findings as fd  # noqa: E402
import netchecks as nc  # noqa: E402

MAPPED = "203.0.113.9"
EXIT, REAL = "198.51.100.7", "100.20.30.40"


def stun_response(tid: bytes, ip: str = MAPPED, xor: bool = True) -> bytes:
    raw = socket.inet_aton(ip)
    if xor:
        raw = bytes(b ^ m for b, m in zip(raw, struct.pack("!I", nc.STUN_MAGIC)))
    attr = struct.pack("!HH", 0x0020 if xor else 0x0001, 8) + b"\x00\x01" + struct.pack("!H", 5000) + raw
    software = struct.pack("!HH", 0x8022, 3) + b"abc\x00"  # 带填充的无关属性
    body = software + attr
    return struct.pack("!HHI", 0x0101, len(body), nc.STUN_MAGIC) + tid + body


# ---------------------------------------------------------------- parsing

def test_parse_stun_reads_xor_and_plain_mapped_address() -> None:
    request, tid = nc.stun_request()
    assert len(request) == 20 and request[:2] == b"\x00\x01"
    assert nc.parse_stun(stun_response(tid), tid) == MAPPED
    assert nc.parse_stun(stun_response(tid, xor=False), tid) == MAPPED


def test_parse_stun_rejects_other_transactions_and_junk() -> None:
    _, tid = nc.stun_request()
    assert nc.parse_stun(stun_response(b"x" * 12), tid) is None
    assert nc.parse_stun(b"short", tid) is None


def test_socks_unwrap_strips_every_address_type() -> None:
    payload = b"stun"
    v4 = b"\x00\x00\x00\x01" + socket.inet_aton("1.2.3.4") + b"\x00\x35" + payload
    name = b"\x00\x00\x00\x03\x05a.com\x00\x35" + payload
    v6 = b"\x00\x00\x00\x04" + bytes(16) + b"\x00\x35" + payload
    assert nc._socks_unwrap(v4) == nc._socks_unwrap(name) == nc._socks_unwrap(v6) == payload
    assert nc._socks_unwrap(b"\x00\x00\x01\x01" + bytes(10)) == b""  # 分片的不认


# ---------------------------------------------------------------- live probes against local fakes

class FakeStun:
    """A STUN server on 127.0.0.1 that always answers MAPPED."""

    def __init__(self) -> None:
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind(("127.0.0.1", 0))
        self.port = self.sock.getsockname()[1]
        threading.Thread(target=self.serve, daemon=True).start()

    def serve(self) -> None:
        while True:
            try:
                data, addr = self.sock.recvfrom(2048)
            except OSError:
                return
            self.sock.sendto(stun_response(data[8:20]), addr)


class FakeSocks:
    """A SOCKS5 server whose UDP relay answers STUN itself (as if the node relayed it)."""

    def __init__(self, relay_answers: bool = True) -> None:
        self.tcp = socket.socket()
        self.tcp.bind(("127.0.0.1", 0))
        self.tcp.listen()
        self.port = self.tcp.getsockname()[1]
        self.udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.udp.bind(("127.0.0.1", 0))
        self.targets: list[bytes] = []
        self.relay_answers = relay_answers
        threading.Thread(target=self.serve_tcp, daemon=True).start()
        threading.Thread(target=self.serve_udp, daemon=True).start()

    def serve_tcp(self) -> None:
        while True:
            try:
                conn, _ = self.tcp.accept()
            except OSError:
                return
            conn.recv(3)
            conn.sendall(b"\x05\x00")
            conn.recv(10)
            conn.sendall(b"\x05\x00\x00\x01" + socket.inet_aton("0.0.0.0") + struct.pack("!H", self.udp.getsockname()[1]))

    def serve_udp(self) -> None:
        while True:
            try:
                data, addr = self.udp.recvfrom(2048)
            except OSError:
                return
            size = data[4]
            self.targets.append(data[5:5 + size])
            if self.relay_answers:
                stun = nc._socks_unwrap(data)
                self.udp.sendto(data[:7 + size] + stun_response(stun[8:20]), addr)


@pytest.fixture
def fast_stun(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(nc, "STUN_WAIT", 0.3)


def test_stun_direct_against_a_local_server(monkeypatch: pytest.MonkeyPatch, fast_stun: None) -> None:
    server = FakeStun()
    monkeypatch.setattr(nc, "STUN_SERVERS", (("127.0.0.1", server.port),))
    assert nc.stun_direct() == {"ip": MAPPED, "server": "127.0.0.1"}


def test_stun_via_proxy_sends_the_host_name_through_socks5(monkeypatch: pytest.MonkeyPatch, fast_stun: None) -> None:
    socks = FakeSocks()
    monkeypatch.setattr(nc, "STUN_SERVERS", (("stun.example.org", 3478),))
    assert nc.stun_via_proxy(f"http://127.0.0.1:{socks.port}") == {"ip": MAPPED, "server": "stun.example.org"}
    assert socks.targets == [b"stun.example.org"]  # 域名交给代理去解析


def test_stun_via_proxy_reports_silence_as_an_error(monkeypatch: pytest.MonkeyPatch, fast_stun: None) -> None:
    socks = FakeSocks(relay_answers=False)
    monkeypatch.setattr(nc, "STUN_SERVERS", (("stun.example.org", 3478),))
    result = nc.stun_via_proxy(f"http://127.0.0.1:{socks.port}")
    assert "没有回应" in result["error"]


def test_stun_via_proxy_without_a_proxy() -> None:
    assert "error" in nc.stun_via_proxy(None)
    assert "error" in nc.stun_via_proxy("http://127.0.0.1")


def test_stun_hosts_are_not_claude() -> None:
    assert not any(h.endswith(f) for h, _ in nc.STUN_SERVERS for f in nc.FORBIDDEN_HOSTS)


# ---------------------------------------------------------------- finding

def report(udp: dict, exit_ip: str | None = EXIT, loc: str = "US") -> dict:
    trace = {"ip": exit_ip, "loc": loc} if exit_ip else None
    return {"udp": udp, "browser": {"neutralTrace": trace, "claudeTrace": trace},
            "consensus": {"country": loc}, "paths": {}}


def test_udp_through_the_node_is_ok() -> None:
    assert fd.eval_udp(report({"proxy": {"ip": EXIT}}), EXIT, tun=False)["level"] == "ok"
    assert fd.eval_udp(report({"direct": {"ip": EXIT}}), EXIT, tun=True)["level"] == "ok"


def test_udp_going_direct_is_bad_even_without_tun() -> None:
    item = fd.eval_udp(report({"proxy": {"ip": REAL}, "direct": {"ip": REAL}}), EXIT, tun=False)
    assert item["level"] == "bad" and fd.ALONE in item["summary"] and "虚拟网卡" in item["summary"]
    assert REAL not in item["summary"]  # 真实 IP 打码
    assert fd.eval_udp(report({"direct": {"ip": REAL}}), EXIT, tun=True)["level"] == "bad"


def test_udp_unknown_cases_are_info() -> None:
    assert fd.eval_udp(report({"proxy": {"error": "x"}}), EXIT, tun=False)["level"] == "info"
    assert fd.eval_udp(report({"direct": {"error": "x"}}), EXIT, tun=True)["level"] == "info"
    assert fd.eval_udp(report({}), EXIT, tun=False)["level"] == "info"
    assert fd.eval_udp(report({"proxy": {"ip": REAL}}, exit_ip=None), None, tun=False)["level"] == "info"
    assert fd.eval_udp(report({"proxy": {"ip": REAL}}, loc="CN"), EXIT, tun=False)["level"] == "info"
