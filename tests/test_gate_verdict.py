"""闸门：根据 Clash 控制接口的数据判断 Claude 会不会被直连出去。"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "gate"))
import verdict as vd  # noqa: E402

NODE = "🇺🇸 美国 主线"
PROXIES = {
    "DIRECT": {"type": "Direct"},
    "REJECT": {"type": "Reject"},
    "COMPATIBLE": {"type": "Compatible"},
    "GLOBAL": {"type": "Selector", "now": "DIRECT", "all": ["DIRECT", NODE]},
    NODE: {"type": "Vless"},
    "备用": {"type": "Vless"},
    "♻️ 自动选择": {"type": "URLTest", "now": NODE, "all": [NODE, "备用"]},
    "🚀 节点选择": {"type": "Selector", "now": NODE, "all": ["♻️ 自动选择", "DIRECT", NODE]},
    "🐟 漏网之鱼": {"type": "Selector", "now": "🚀 节点选择", "all": ["🚀 节点选择", "🎯 全球直连"]},
    "🎯 全球直连": {"type": "Selector", "now": "DIRECT", "all": ["DIRECT", "🚀 节点选择"]},
    "均衡": {"type": "LoadBalance", "all": [NODE, "备用"]},
}


def rule(kind: str, payload: str, proxy: str, index: int = 0) -> dict:
    return {"index": index, "type": kind, "payload": payload, "proxy": proxy}


CLAUDE = rule("ProcessName", "claude.exe", "🐟 漏网之鱼", 5)
RULES = [
    rule("AND", "((Network,udp) && (DstPort,443))", "REJECT", 0),
    rule("ProcessName", "chrome.exe", "🐟 漏网之鱼", 1),
    CLAUDE,
    rule("GeoSite", "cn", "🎯 全球直连", 6),
    rule("Match", "", "🐟 漏网之鱼", 7),
]


def proxies(**changes: dict) -> dict:
    return {**PROXIES, **changes}


# ---------------------------------------------------------------- resolve

def test_selector_chain_ends_on_node():
    route = vd.resolve("🐟 漏网之鱼", PROXIES)
    assert route.ok and route.nodes == (NODE,)
    assert route.chain == ("🐟 漏网之鱼", "🚀 节点选择", NODE)


def test_selector_on_direct_leaks():
    route = vd.resolve("🐟 漏网之鱼", proxies(**{"🚀 节点选择": {"type": "Selector", "now": "DIRECT"}}))
    assert not route.ok and "直连" in route.reason


def test_compatible_and_pass_leak():
    assert not vd.resolve("COMPATIBLE", PROXIES).ok
    assert not vd.resolve("P", {"P": {"type": "Pass"}}).ok


def test_reject_does_not_leak_but_has_no_node():
    route = vd.resolve("REJECT", PROXIES)
    assert route.ok and route.nodes == ()


def test_url_test_follows_now():
    assert vd.resolve("♻️ 自动选择", PROXIES).nodes == (NODE,)


def test_load_balance_needs_every_member_safe():
    assert vd.resolve("均衡", PROXIES).nodes == (NODE, "备用")
    bad = proxies(均衡={"type": "LoadBalance", "all": [NODE, "DIRECT"]})
    assert not vd.resolve("均衡", bad).ok


def test_missing_name_and_cycle_are_unsafe():
    assert "不存在" in vd.resolve("没有这个组", PROXIES).reason
    loop = {"A": {"type": "Selector", "now": "B"}, "B": {"type": "Selector", "now": "A"}}
    assert "循环引用" in vd.resolve("A", loop).reason


def test_selector_without_choice_is_unsafe():
    assert not vd.resolve("S", {"S": {"type": "Selector", "now": ""}}).ok


# ---------------------------------------------------------------- evaluate

def test_rule_mode_with_claude_rule_on_node_is_safe():
    result = vd.evaluate({"mode": "rule"}, RULES, PROXIES)
    assert result.safe and result.nodes == (NODE,) and result.start == "🐟 漏网之鱼"


def test_direct_mode_is_unsafe():
    result = vd.evaluate({"mode": "direct"}, RULES, PROXIES)
    assert not result.safe and "直连模式" in result.reasons[0]


def test_global_mode_starts_from_global():
    assert not vd.evaluate({"mode": "global"}, RULES, PROXIES).safe
    fixed = proxies(GLOBAL={"type": "Selector", "now": NODE})
    assert vd.evaluate({"mode": "Global"}, RULES, fixed).safe


def test_missing_claude_rule_is_unsafe():
    result = vd.evaluate({"mode": "rule"}, [r for r in RULES if r is not CLAUDE], PROXIES)
    assert not result.safe and "claude.exe" in result.reasons[0]


def test_claude_rule_matches_case_insensitively():
    rules = [rule("ProcessName", "Claude.exe", "🐟 漏网之鱼")]
    assert vd.evaluate({"mode": "rule"}, rules, PROXIES).safe


def test_claude_rule_pointing_to_direct_group_is_unsafe():
    rules = [rule("ProcessName", "claude.exe", "🎯 全球直连")]
    assert not vd.evaluate({"mode": "rule"}, rules, PROXIES).safe


def test_all_reject_route_is_unsafe_because_claude_cannot_work():
    rules = [rule("ProcessName", "claude.exe", "REJECT")]
    result = vd.evaluate({"mode": "rule"}, rules, PROXIES)
    assert not result.safe and "REJECT" in result.reasons[0]


# ---------------------------------------------------------------- 排在 Claude 进程规则前面的规则

def evaluate_with_first(first: dict) -> vd.Verdict:
    return vd.evaluate({"mode": "rule"}, [first, CLAUDE], PROXIES)


def test_any_domain_direct_before_claude_rule_is_unsafe():
    # Claude 会访问哪些域名闸门不知道（比如 Cloudflare 的人机验证），只要排在前面就可能被截走
    result = evaluate_with_first(rule("Domain", "147-139-168-101.sslip.io", "DIRECT", 0))
    assert not result.safe and "第 0 条" in result.reasons[0]
    assert not evaluate_with_first(rule("DomainSuffix", "cloudflare.com", "DIRECT")).safe


def test_lan_geoip_direct_before_claude_rule_is_fine():
    assert evaluate_with_first(rule("GeoIP", "LAN", "DIRECT")).safe


def test_anthropic_domain_direct_before_claude_rule_is_unsafe():
    result = evaluate_with_first(rule("DomainSuffix", "anthropic.com", "DIRECT", 3))
    assert not result.safe and "anthropic.com" in result.reasons[0] and "第 3 条" in result.reasons[0]
    assert not evaluate_with_first(rule("DomainKeyword", "claude", "DIRECT")).safe


def test_other_process_and_rule_is_fine():
    payload = "((ProcessName,language_server.exe) && (Domain,play.googleapis.com))"
    assert evaluate_with_first(rule("AND", payload, "DIRECT")).safe
    assert evaluate_with_first(rule("ProcessName", "wechat.exe", "DIRECT")).safe
    assert evaluate_with_first(rule("ProcessPath", r"C:\x\wechat.exe", "DIRECT")).safe


def test_and_rule_that_names_claude_is_unsafe():
    payload = "((ProcessName,claude.exe) && (Network,udp))"
    assert not evaluate_with_first(rule("AND", payload, "DIRECT")).safe


def test_private_ip_direct_is_fine_public_is_not():
    assert evaluate_with_first(rule("IPCIDR", "192.168.0.0/16", "DIRECT")).safe
    assert not evaluate_with_first(rule("IPCIDR", "160.79.104.0/23", "DIRECT")).safe


def test_broad_direct_rules_before_claude_rule_are_unsafe():
    for kind, payload in (("GeoSite", "cn"), ("GeoIP", "CN"), ("RuleSet", "direct"), ("Match", "")):
        assert not evaluate_with_first(rule(kind, payload, "🎯 全球直连")).safe, kind


def test_any_rule_pointing_to_a_node_or_reject_is_fine():
    assert evaluate_with_first(rule("GeoSite", "google", "🚀 节点选择")).safe
    assert evaluate_with_first(rule("GeoIP", "CN", "REJECT")).safe


def test_disabled_rules_are_ignored():
    disabled = {**rule("GeoSite", "cn", "DIRECT"), "extra": {"disabled": True}}
    assert evaluate_with_first(disabled).safe


# ---------------------------------------------------------------- 会自己切换的分组、进程识别

def test_url_test_group_with_a_direct_member_is_unsafe_even_while_on_a_node():
    # url-test 会自己切到延迟最低的成员，DIRECT 的延迟通常最低
    p = proxies(**{"♻️ 自动选择": {"type": "URLTest", "now": NODE, "all": [NODE, "DIRECT"]},
                   "🚀 节点选择": {"type": "Selector", "now": "♻️ 自动选择", "all": ["♻️ 自动选择", NODE]}})
    route = vd.resolve("🐟 漏网之鱼", p)
    assert not route.ok and "自动切换" in route.reason and "「DIRECT」" in route.reason


def test_auto_switching_group_off_the_selected_path_does_not_matter():
    p = proxies(**{"♻️ 自动选择": {"type": "URLTest", "now": NODE, "all": [NODE, "DIRECT"]}})
    assert vd.resolve("🐟 漏网之鱼", p).ok  # 「🚀 节点选择」直接选了节点，没走自动选择


def test_fallback_group_with_a_member_that_goes_direct_is_unsafe():
    p = proxies(**{"兜底": {"type": "Fallback", "now": NODE, "all": [NODE, "🎯 全球直连"]}})
    assert not vd.resolve("兜底", p).ok


def test_auto_switching_group_of_nodes_and_reject_is_fine():
    p = proxies(**{"♻️ 自动选择": {"type": "URLTest", "now": NODE, "all": [NODE, "备用", "REJECT"]}})
    assert vd.resolve("♻️ 自动选择", p).ok


def test_manual_selector_that_merely_offers_direct_is_fine_until_it_is_chosen():
    assert vd.resolve("🚀 节点选择", PROXIES).ok  # 选项里有 DIRECT，但当前选的是节点


def test_process_rules_never_match_when_clash_does_not_look_up_processes():
    result = vd.evaluate({"mode": "rule", "find-process-mode": "off"}, RULES, PROXIES)
    assert not result.safe and "find-process-mode" in result.reasons[0]


def test_process_lookup_strict_or_always_is_fine():
    for value in ("strict", "always", None):
        assert vd.evaluate({"mode": "rule", "find-process-mode": value}, RULES, PROXIES).safe


def test_global_mode_does_not_need_process_lookup():
    p = proxies(GLOBAL={"type": "Selector", "now": NODE, "all": ["DIRECT", NODE]})
    assert vd.evaluate({"mode": "global", "find-process-mode": "off"}, RULES, p).safe
