"""闸门：连 Clash Verge（mihomo 内核）的控制接口，只读 /configs、/rules、/proxies。

Windows 上 Clash Verge 用命名管道。clash-verge.yaml 里 external-controller-pipe 写的管道名
和实际的对不上（实测写的是 sidecar-release，实际是 production），所以按前缀在 \\\\.\\pipe\\ 下找。
"""
from __future__ import annotations

import ipaddress
import json
import os
import re
import socket
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping

APP_DIR = "io.github.clash-verge-rev.clash-verge-rev"
PIPE_ROOT = "\\\\.\\pipe\\"
PIPE_PREFIX = "verge-mihomo"
DEFAULT_FAKE_IP = ipaddress.ip_network("198.18.0.0/16")
TIMEOUT = 3
MAX_BYTES = 32_000_000


class ClashError(Exception):
    """控制接口连不上或回应不对。"""


@dataclass(frozen=True)
class Controller:
    pipe: str | None
    tcp: tuple[str, int] | None
    secret: str | None


def runtime_path(env: Mapping[str, str] = os.environ) -> Path:
    return Path(env.get("APPDATA", "")) / APP_DIR / "clash-verge.yaml"


def _top_value(runtime: str, key: str) -> str | None:
    match = re.search(rf"^{re.escape(key)}:[ \t]*(.*?)[ \t]*$", runtime, re.M)
    if not match:
        return None
    value = match.group(1)
    if value[:1] in "'\"" and value[-1:] == value[:1]:
        return value[1:-1]
    return value.split(" #", 1)[0].strip()


def list_pipes() -> list[str]:
    try:
        return os.listdir(PIPE_ROOT)
    except OSError:
        return []


def _pick_pipe(runtime: str, pipes: list[str]) -> str | None:
    configured = (_top_value(runtime, "external-controller-pipe") or "").rsplit("\\", 1)[-1]
    if configured and configured in pipes:
        return PIPE_ROOT + configured
    ours = sorted(p for p in pipes if p.startswith(PIPE_PREFIX))
    return PIPE_ROOT + ours[0] if ours else None


def _tcp_address(runtime: str) -> tuple[str, int] | None:
    value = _top_value(runtime, "external-controller") or ""
    host, _, port = value.rpartition(":")
    if not port.isdigit():
        return None
    host = host.strip("[]")
    return ("127.0.0.1" if host in ("", "0.0.0.0", "::") else host), int(port)


def find_controller(runtime: str, pipes: list[str]) -> Controller:
    return Controller(_pick_pipe(runtime, pipes), _tcp_address(runtime), _top_value(runtime, "secret") or None)


def fake_ip_net(runtime: str) -> ipaddress.IPv4Network:
    """Clash 的 fake-ip 段（开 TUN 时 Claude 连的是这些假地址）。"""
    match = re.search(r"^\s+fake-ip-range:\s*['\"]?([0-9./]+)", runtime, re.M)
    try:
        net = ipaddress.ip_network(match.group(1), strict=False) if match else DEFAULT_FAKE_IP
    except ValueError:
        return DEFAULT_FAKE_IP
    return net if isinstance(net, ipaddress.IPv4Network) else DEFAULT_FAKE_IP


def proxy_url(configs: Mapping[str, Any]) -> str | None:
    port = configs.get("mixed-port") or configs.get("port")
    return f"http://127.0.0.1:{port}" if isinstance(port, int) and port > 0 else None


# ---------------------------------------------------------------- HTTP

def _split(data: bytes) -> tuple[bytes, bytes]:
    if b"\r\n\r\n" not in data:
        raise ClashError("控制接口返回的数据不完整")
    head, body = data.split(b"\r\n\r\n", 1)
    return head, body


def _content_length(head: bytes) -> int | None:
    match = re.search(rb"^content-length:\s*(\d+)", head, re.I | re.M)
    return int(match.group(1)) if match else None


def _chunked(head: bytes) -> bool:
    return re.search(rb"^transfer-encoding:\s*chunked", head, re.I | re.M) is not None


def response_complete(data: bytes) -> bool:
    if b"\r\n\r\n" not in data:
        return False
    head, body = data.split(b"\r\n\r\n", 1)
    length = _content_length(head)
    if length is not None:
        return len(body) >= length
    return _chunked(head) and body.endswith(b"0\r\n\r\n")


def _dechunk(body: bytes) -> bytes:
    out, rest = bytearray(), body
    while rest:
        size, _, rest = rest.partition(b"\r\n")
        count = int(size.split(b";")[0] or b"0", 16)
        if count == 0:
            break
        out += rest[:count]
        rest = rest[count + 2:]
    return bytes(out)


def parse_response(data: bytes) -> Any:
    head, body = _split(data)
    status = head.split(b"\r\n", 1)[0].split()
    if len(status) < 2 or status[1] != b"200":
        raise ClashError(f"控制接口返回 {b' '.join(status[1:]).decode('latin-1') or '（空）'}")
    if _chunked(head):
        body = _dechunk(body)
    else:
        length = _content_length(head)
        body = body[:length] if length is not None else body
    try:
        return json.loads(body)
    except ValueError as exc:
        raise ClashError(f"控制接口返回的数据不是 JSON：{exc}") from exc


def _request(path: str, secret: str | None) -> bytes:
    auth = f"Authorization: Bearer {secret}\r\n" if secret else ""
    return f"GET {path} HTTP/1.1\r\nHost: 127.0.0.1\r\n{auth}Connection: close\r\n\r\n".encode()


def _read_all(read: Any) -> bytes:
    data = b""
    while len(data) < MAX_BYTES:
        chunk = read(65536)
        if not chunk:
            break
        data += chunk
        if response_complete(data):
            break
    return data


def _via_pipe(pipe: str, request: bytes) -> bytes:
    with open(pipe, "r+b", buffering=0) as handle:
        handle.write(request)
        return _read_all(handle.read)


def _via_tcp(address: tuple[str, int], request: bytes) -> bytes:
    with socket.create_connection(address, timeout=TIMEOUT) as sock:
        sock.sendall(request)
        return _read_all(sock.recv)


def get(ctrl: Controller, path: str) -> Any:
    """GET 控制接口；管道读写没有超时，调用方要放在有时限的线程里。"""
    request = _request(path, ctrl.secret)
    try:
        if ctrl.pipe:
            return parse_response(_via_pipe(ctrl.pipe, request))
        if ctrl.tcp:
            return parse_response(_via_tcp(ctrl.tcp, request))
    except OSError as exc:
        raise ClashError(f"无法连接 Clash 控制接口：{exc}") from exc
    raise ClashError("未找到 Clash 控制接口，Clash 可能未运行")


def snapshot(ctrl: Controller) -> tuple[dict, list, dict]:
    """当前的设置、规则、代理组。"""
    configs = get(ctrl, "/configs")
    rules = get(ctrl, "/rules").get("rules") or []
    proxies = get(ctrl, "/proxies").get("proxies") or {}
    if not isinstance(configs, dict) or not isinstance(rules, list) or not isinstance(proxies, dict):
        raise ClashError("控制接口返回的数据格式有误")
    return configs, rules, proxies


def current_controller(env: Mapping[str, str] = os.environ) -> tuple[Controller, str]:
    """按 Clash 实际加载的配置找控制接口；同时返回配置原文（读 fake-ip 段用）。"""
    try:
        runtime = runtime_path(env).read_text(encoding="utf-8")
    except OSError as exc:
        raise ClashError(f"无法读取 Clash Verge 运行配置：{exc}") from exc
    return find_controller(runtime, list_pipes()), runtime
