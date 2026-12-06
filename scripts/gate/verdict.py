"""闸门：Clash 现在会不会把 Claude 的连接直连出去。

输入是 mihomo 控制接口 /configs、/rules、/proxies 的原样数据，纯计算，不联网。
起点：规则模式下是 Claude 进程规则指向的组，全局模式下是 GLOBAL，直连模式直接算不安全。
然后顺着各组当前选中的项（now）往下找，最后必须落在真节点上。会自己切换的组（url-test、fallback）
还要看全部成员：有一个会直连就算不安全。规则模式下 Clash 关了进程识别，进程规则不生效，也算不安全。
"""
from __future__ import annotations

import ipaddress
import re
from dataclasses import dataclass
from typing import Any, Mapping, Sequence

CLAUDE_PROCESS = "claude.exe"
LEAK_TYPES = {"direct", "compatible", "pass", "passrule"}
BLOCK_TYPES = {"reject", "rejectdrop"}
FOLLOW_TYPES = {"selector", "urltest", "fallback"}
AUTO_TYPES = {"urltest", "fallback"}  # 不用人操作，自己就会换选中项
EVERY_TYPES = {"loadbalance", "relay"}  # 这两种会用到全部成员
DOMAIN_TYPES = {"domain", "domainsuffix", "domainkeyword", "domainregex", "domainwildcard"}
IP_TYPES = {"ipcidr", "ipcidr6"}
PROCESS_TYPES = {"processname", "processpath"}
ANTHROPIC_WORDS = ("claude", "anthropic")
MAX_DEPTH = 20
PROCESS_IN_PAYLOAD = re.compile(r"\(process(?:name|path),([^)]+)\)")


@dataclass(frozen=True)
class Route:
    ok: bool                      # 不会直连
    chain: tuple[str, ...]
    nodes: tuple[str, ...] = ()   # 最后落到的真节点；REJECT 不算节点
    reason: str | None = None


@dataclass(frozen=True)
class Verdict:
    safe: bool
    reasons: tuple[str, ...] = ()
    nodes: tuple[str, ...] = ()
    start: str | None = None


def _shown(chain: Sequence[str]) -> str:
    return " → ".join(chain)


def _resolve_members(name: str, members: Sequence[str], proxies: Mapping[str, Any],
                     chain: tuple[str, ...]) -> Route:
    if not members:
        return Route(False, chain, reason=f"代理组「{name}」中没有可用节点")
    nodes: list[str] = []
    for member in members:
        route = resolve(member, proxies, chain)
        if not route.ok:
            return route
        nodes.extend(route.nodes)
    return Route(True, chain, tuple(dict.fromkeys(nodes)))


def _auto_member_leak(name: str, members: Sequence[str], proxies: Mapping[str, Any],
                      chain: tuple[str, ...]) -> Route | None:
    """url-test、fallback 会自己切换：成员里只要有一个会直连，就可能在没人操作时切过去。"""
    for member in members:
        route = resolve(member, proxies, chain)
        if route.ok:
            continue
        last = proxies.get(route.chain[-1])
        if isinstance(last, Mapping) and str(last.get("type") or "").lower() in LEAK_TYPES:
            return Route(False, route.chain,
                         reason=f"自动切换的代理组「{name}」包含会直连的成员「{member}」，可能自动切换为直连")
        return route
    return None


def resolve(name: str, proxies: Mapping[str, Any], seen: tuple[str, ...] = ()) -> Route:
    """从 name 顺着各组当前选中的项往下找，直到真节点、拒绝或直连。"""
    chain = (*seen, name)
    if name in seen or len(chain) > MAX_DEPTH:
        return Route(False, chain, reason=f"代理组存在循环引用：{_shown(chain)}")
    item = proxies.get(name)
    if not isinstance(item, Mapping):
        return Route(False, chain, reason=f"Clash 中不存在「{name}」")
    kind = str(item.get("type") or "").lower()
    if kind in LEAK_TYPES:
        return Route(False, chain, reason=f"{_shown(chain)}：最终为直连（DIRECT）")
    if kind in BLOCK_TYPES:
        return Route(True, chain)
    if kind in FOLLOW_TYPES:
        if kind in AUTO_TYPES:
            leak = _auto_member_leak(name, [str(m) for m in item.get("all") or []], proxies, chain)
            if leak:
                return leak
        now = item.get("now")
        if not now:
            return Route(False, chain, reason=f"代理组「{name}」未选择任何节点")
        return resolve(str(now), proxies, chain)
    if kind in EVERY_TYPES:
        return _resolve_members(name, [str(m) for m in item.get("all") or []], proxies, chain)
    return Route(True, chain, (name,))


def _payload_names_claude(payload: str) -> bool:
    """逻辑规则里的进程条件：只要有一个不是 Claude，这条规则就不可能命中 Claude。"""
    names = [n.strip().replace("\\", "/").rsplit("/", 1)[-1] for n in PROCESS_IN_PAYLOAD.findall(payload)]
    return not names or all(n == CLAUDE_PROCESS for n in names)


def _private_network(payload: str) -> bool:
    try:
        net = ipaddress.ip_network(payload.split(",")[0].strip(), strict=False)
    except ValueError:
        return False
    return net.is_private or net.is_loopback or net.is_link_local


def _cannot_catch_claude(kind: str, payload: str) -> bool:
    """这条直连规则不可能把 Claude 连 Anthropic 的流量直连出去。"""
    if kind in DOMAIN_TYPES:
        return not any(word in payload for word in ANTHROPIC_WORDS)
    if kind in IP_TYPES:
        return _private_network(payload)
    if kind in PROCESS_TYPES:
        return payload.replace("\\", "/").rsplit("/", 1)[-1] != CLAUDE_PROCESS
    if kind == "and":
        return not _payload_names_claude(payload)
    return False


def _risky(rule: Mapping[str, Any], position: int, proxies: Mapping[str, Any]) -> str | None:
    """排在 Claude 进程规则前面的规则，可能让 Claude 直连时返回原因。"""
    target = str(rule.get("proxy") or "")
    if resolve(target, proxies).ok:
        return None
    kind, payload = str(rule.get("type") or "").lower(), str(rule.get("payload") or "").lower()
    if _cannot_catch_claude(kind, payload):
        return None
    index = rule.get("index", position)
    return (f"第 {index} 条规则（{rule.get('type')},{rule.get('payload')} → {target}）位于 Claude 进程规则之前，"
            "可能导致 Claude 的连接直连")


def _is_claude_rule(rule: Mapping[str, Any]) -> bool:
    return (str(rule.get("type") or "").lower() == "processname"
            and str(rule.get("payload") or "").strip().lower() == CLAUDE_PROCESS)


def start_group(mode: str, rules: Sequence[Mapping[str, Any]],
                proxies: Mapping[str, Any]) -> tuple[str | None, tuple[str, ...]]:
    """Claude 的流量从哪个组开始找；有问题时返回 (None 或组名, 原因)。"""
    mode = mode.lower()
    if mode == "direct":
        return None, ("Clash 处于直连模式",)
    if mode == "global":
        return "GLOBAL", ()
    if mode != "rule":
        return None, (f"无法识别的 Clash 模式：{mode or '（空）'}",)
    problems: list[str] = []
    for position, rule in enumerate(rules):
        if (rule.get("extra") or {}).get("disabled"):
            continue
        if _is_claude_rule(rule):
            return str(rule.get("proxy") or ""), tuple(problems)
        risk = _risky(rule, position, proxies)
        if risk:
            problems.append(risk)
    return None, ("Clash 规则中缺少 PROCESS-NAME,claude.exe，请先运行 scripts/setup/clash_verge.py apply",)


def evaluate(configs: Mapping[str, Any], rules: Sequence[Mapping[str, Any]],
             proxies: Mapping[str, Any]) -> Verdict:
    """不看出口国家时，Claude 的连接是否只会经节点出去。"""
    mode = str(configs.get("mode") or "").lower()
    if mode == "rule" and str(configs.get("find-process-mode") or "").lower() == "off":
        return Verdict(False, ("Clash 已关闭进程识别（find-process-mode: off），PROCESS-NAME 规则不会生效，"
                               "Claude 的连接会落到后面的规则",))
    start, problems = start_group(mode, rules, proxies)
    if problems or not start:
        return Verdict(False, problems, start=start)
    route = resolve(start, proxies)
    if not route.ok:
        return Verdict(False, (route.reason or "判断不了",), start=start)
    if not route.nodes:
        return Verdict(False, (f"{_shown(route.chain)}：最终为 REJECT，Claude 的连接会被拒绝",), start=start)
    return Verdict(True, (), route.nodes, start)
