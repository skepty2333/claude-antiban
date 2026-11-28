"""Tests for scripts/setup/clash_udp.py: turning on UDP relay for every node."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "setup"))
import clash_udp as cu  # noqa: E402


def test_template_scripts_are_recognised() -> None:
    assert cu.is_template("// Define main function (script entry)\n\nfunction main(config, profileName) {\n"
                          "  return config;\n}\n")
    assert cu.is_template("function main(config) { return config }")
    assert not cu.is_template("function main(config) { config.rules = []; return config; }")


def test_plan_writes_over_a_template_or_empty_file() -> None:
    assert cu.plan_script(None) == (cu.UDP_SCRIPT, None)
    assert cu.plan_script("") == (cu.UDP_SCRIPT, None)
    assert cu.plan_script("function main(config, profileName) {\n  return config;\n}\n")[0] == cu.UDP_SCRIPT


def test_plan_keeps_our_own_script_and_custom_scripts() -> None:
    assert cu.plan_script(cu.UDP_SCRIPT)[0] is None
    content, note = cu.plan_script("function main(c) { c.mode = 'rule'; return c; }")
    assert content is None and cu.MANUAL_LINE in note


def test_the_script_turns_on_udp_for_nodes_and_providers() -> None:
    assert "p.udp = true" in cu.UDP_SCRIPT and "udp: true" in cu.UDP_SCRIPT and "proxy-providers" in cu.UDP_SCRIPT


def test_runtime_udp_counts_block_and_flow_entries() -> None:
    runtime = ("mode: rule\nproxies:\n- name: A\n  type: vless\n  udp: true\n- name: B\n  type: vless\n"
               "  udp-over-tcp: true\n- {name: C, type: ss, udp: true}\nproxy-groups:\n- name: G\n  udp: true\n")
    assert cu.runtime_udp(runtime) == (2, 3)


def test_runtime_udp_with_indented_entries() -> None:
    assert cu.runtime_udp("proxies:\n  - name: A\n    udp: false\n  - name: B\n    udp: true\nrules: []\n") == (1, 2)


def test_runtime_udp_without_inline_nodes() -> None:
    assert cu.runtime_udp("mode: rule\n") is None
    assert cu.runtime_udp("proxies: []\nrules: []\n") is None
    assert cu.runtime_udp("proxies:\nrules: []\n") is None
