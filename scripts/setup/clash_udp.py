"""给节点打开 UDP 转发：写在当前订阅自己的「脚本」增强里。

为什么要：Clash（mihomo）的节点默认不转发 UDP，订阅里没写 `udp: true` 的节点，Clash 会把 UDP 改成直连。
开着虚拟网卡时，所有程序的 UDP 都进 Clash，于是 QUIC、WebRTC、语音通话都会带着真实 IP 出去。
用户随时可能自己打开虚拟网卡，所以不管现在走哪条路线都要打开。

只改当前订阅的脚本文件，而且只在它还是 Clash Verge 自带的空模板、或者就是本 skill 写的时候才改；
用户自己改过的脚本不动，提示用户手动加一行。订阅文件本身不碰（订阅一更新就会被覆盖）。
"""
from __future__ import annotations

import re

MARKER = "claude-antiban: udp"
UDP_SCRIPT = f"""\
// Define main function (script entry)
// {MARKER}
// 给所有节点打开 UDP 转发。节点没写 udp: true 时，Clash 会把 UDP 改成直连，
// 开着虚拟网卡时 QUIC、WebRTC 就会带着真实 IP 出去。

function main(config, profileName) {{
  (config.proxies || []).forEach(function (p) {{
    p.udp = true;
  }});
  var providers = config['proxy-providers'] || {{}};
  Object.keys(providers).forEach(function (name) {{
    var provider = providers[name];
    provider.override = Object.assign({{}}, provider.override, {{ udp: true }});
  }});
  return config;
}}
"""
MANUAL_LINE = "(config.proxies || []).forEach(function (p) { p.udp = true; });"
EMPTY_MAIN = re.compile(r"function\s+main\s*\(\s*config\s*(?:,\s*profileName\s*)?\)\s*\{\s*return\s+config\s*;?\s*\}")
COMMENTS = re.compile(r"/\*.*?\*/|//[^\n]*", re.S)
UDP_TRUE = re.compile(r"(?:^|[\s{,])udp:\s*true\b")
TOP_KEY = re.compile(r"^[A-Za-z0-9_-]+:")


def is_template(text: str) -> bool:
    """Clash Verge 新建订阅时自带的脚本：只有一个原样返回 config 的 main。"""
    return bool(EMPTY_MAIN.fullmatch(COMMENTS.sub("", text).strip()))


def has_udp_script(text: str | None) -> bool:
    return bool(text) and MARKER in text


def plan_script(text: str | None) -> tuple[str | None, str | None]:
    """(要写入的新内容, 说明)。不用改或不能改时新内容是 None。"""
    if has_udp_script(text):
        return None, "节点的 UDP 转发脚本已经写好"
    if not text or not text.strip() or is_template(text):
        return UDP_SCRIPT, None
    return None, ("当前订阅的脚本被改过，没动：请让用户在 Clash「订阅」页右键这个订阅 →「编辑脚本」，"
                  f"在 return config 前加一行 {MANUAL_LINE}")


def _proxy_entries(runtime: str) -> list[str]:
    """顶层 proxies 列表里的每个节点（原文）。"""
    lines = runtime.splitlines()
    start = next((i for i, line in enumerate(lines) if re.match(r"^proxies:\s*$", line)), None)
    if start is None:
        return []
    block = []
    for line in lines[start + 1:]:
        if TOP_KEY.match(line):
            break
        block.append(line)
    first = next((re.match(r"^(\s*)-\s", line).group(1) for line in block if re.match(r"^\s*-\s", line)), None)
    if first is None:
        return []
    entries: list[str] = []
    for line in block:
        if re.match(rf"^{re.escape(first)}-\s", line):
            entries.append(line)
        elif entries:
            entries[-1] += "\n" + line
    return entries


def runtime_udp(runtime: str) -> tuple[int, int] | None:
    """Clash 实际加载的节点里，打开了 UDP 的有几个、一共几个；没有内联节点（比如全在 proxy-providers 里）返回 None。"""
    entries = _proxy_entries(runtime)
    if not entries:
        return None
    return sum(1 for entry in entries if UDP_TRUE.search(entry)), len(entries)
