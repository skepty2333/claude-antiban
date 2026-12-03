"""网络闸门（可选的 Windows 加固）：Claude 程序只能经 Clash 联网，Clash 一不安全就断网。

用法：python scripts/gate/gate.py install | status | uninstall
  install    申请管理员权限，装到 C:\\Program Files\\claude-antiban-gate，登录时自动启动后台程序
  status     看闸门现在的状态（不需要管理员）
  uninstall  申请管理员权限，删掉全部过滤器、计划任务和文件，Claude 恢复原样
  run        后台程序本身，由计划任务调用
设计见 docs/gate-design.md。
"""
from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from xml.sax.saxutils import escape

HERE = Path(__file__).resolve().parent
if not (HERE / "netchecks.py").exists() and (HERE.parent / "netchecks.py").exists():
    sys.path.insert(0, str(HERE.parent))  # 在仓库里运行：共用 scripts/ 下的模块
sys.path.insert(0, str(HERE))

import claude_paths as cp  # noqa: E402

INSTALL_DIR = Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "claude-antiban-gate"
STATE_DIR = Path(os.environ.get("ProgramData", r"C:\ProgramData")) / "claude-antiban-gate"
STATE_FILE = STATE_DIR / "state.json"
TASK_NAME = "claude-antiban-gate"
GATE_MODULES = ("verdict.py", "clash_api.py", "claude_paths.py", "wfp.py", "watcher.py", "service.py", "gate.py")
SHARED_MODULES = ("netchecks.py", "findings.py")
STALE_AFTER = 10
START_WAIT = 30
POWERSHELL = cp.POWERSHELL
# UAC 被取消时 Start-Process 报错；不接住的话 PowerShell 打出一段红字、退出码却是 0
ELEVATE_SCRIPT = ("try { $p = Start-Process -FilePath $env:GATE_PY -ArgumentList $env:GATE_ARGS -Verb RunAs "
                  "-Wait -PassThru -WindowStyle Hidden -ErrorAction Stop } catch { exit 1223 }; exit $p.ExitCode")


def current_user() -> str:
    return f"{os.environ.get('USERDOMAIN', '')}\\{os.environ.get('USERNAME', '')}"


def task_xml(user: str, pythonw: str, script: Path) -> str:
    """计划任务：登录时启动；每 5 分钟检查一次，没在跑就重新拉起来；以最高权限运行。"""
    user, command = escape(user), escape(pythonw)
    arguments = escape(f'-I "{script}" run')
    return f"""<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo><Description>claude-antiban 网络闸门：Clash 不安全时让 Claude 断网</Description></RegistrationInfo>
  <Triggers>
    <LogonTrigger><Enabled>true</Enabled><UserId>{user}</UserId></LogonTrigger>
    <TimeTrigger>
      <Repetition><Interval>PT5M</Interval><StopAtDurationEnd>false</StopAtDurationEnd></Repetition>
      <StartBoundary>2026-01-01T00:00:00</StartBoundary><Enabled>true</Enabled>
    </TimeTrigger>
  </Triggers>
  <Principals>
    <Principal id="Author"><UserId>{user}</UserId><LogonType>InteractiveToken</LogonType>
      <RunLevel>HighestAvailable</RunLevel></Principal>
  </Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <ExecutionTimeLimit>PT0S</ExecutionTimeLimit>
    <StartWhenAvailable>true</StartWhenAvailable>
    <Enabled>true</Enabled>
  </Settings>
  <Actions Context="Author">
    <Exec><Command>{command}</Command><Arguments>{arguments}</Arguments>
      <WorkingDirectory>{escape(str(script.parent))}</WorkingDirectory></Exec>
  </Actions>
</Task>
"""


def copy_plan(gate_dir: Path) -> list[tuple[Path, str]]:
    """要复制进安装目录的文件：(源文件, 目标文件名)。"""
    plan = [(gate_dir / name, name) for name in GATE_MODULES]
    for name in SHARED_MODULES:
        source = gate_dir / name if (gate_dir / name).exists() else gate_dir.parent / name
        plan.append((source, name))
    return plan


def _age(state: dict, now: float) -> float | None:
    updated = state.get("updated")
    return now - updated if isinstance(updated, (int, float)) else None


def status_lines(state: dict | None, installed: bool, now: float, npm: str | None) -> list[str]:
    if not installed:
        lines = ["网络闸门：没装。这是可选的 Windows 加固，见 README 的「网络闸门」一节。"]
    else:
        age = _age(state or {}, now)
        if state is None or age is None or age > STALE_AFTER or state.get("stopped"):
            lines = ["网络闸门：已安装，但后台程序没在运行，Claude 现在一直断网。",
                     "  重新运行 install 修复，或运行 uninstall 卸掉闸门。"]
        elif state.get("safe"):
            nodes = "、".join(state.get("nodes") or []) or "未知"
            lines = [f"网络闸门：在运行。现在安全，Claude 只能经 Clash 联网（节点：{nodes}，"
                     f"出口：{state.get('exit_country') or '未知'}）。"]
        else:
            reasons = "；".join(state.get("reasons") or []) or "原因未知"
            lines = [f"网络闸门：在运行。Claude 现在断网：{reasons}"]
        paths = (state or {}).get("paths") or []
        if paths:
            lines.append("管住的 Claude 程序：")
            lines += [f"  {p}" for p in paths]
    if npm:
        lines.append(f"注意：`claude` 是 npm 装的（{npm}），它跑在 node.exe 里，闸门管不住。改用官方原生安装。")
    return lines


# ---------------------------------------------------------------- 需要管理员权限的部分

def _run(args: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run(args, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60)


def _relaunch_elevated(command: str) -> int:
    """用 UAC 以管理员身份重新跑一遍本命令，输出写到临时文件再打印出来。"""
    output = Path(tempfile.gettempdir()) / f"claude-antiban-gate-{command}-{os.getpid()}.txt"
    arguments = f'-I "{Path(__file__).resolve()}" {command} --output "{output}" --user "{current_user()}"'
    env = {**os.environ, "GATE_PY": sys.executable, "GATE_ARGS": arguments}
    result = subprocess.run([POWERSHELL, "-NoProfile", "-Command", ELEVATE_SCRIPT], env=env)
    if output.exists():
        print(output.read_text(encoding="utf-8"), end="")
        output.unlink()
    elif result.returncode:
        print("没拿到管理员权限（UAC 被取消了？），什么都没改。")
    return result.returncode


def _current_paths() -> set[str]:
    return cp.installed_paths(os.environ, cp.appx_location(), shutil.which) | cp.running_images()


def _stop_task() -> None:
    _run(["schtasks", "/End", "/TN", TASK_NAME])


def install() -> int:
    import wfp

    _stop_task()
    INSTALL_DIR.mkdir(parents=True, exist_ok=True)
    for source, name in copy_plan(HERE):
        shutil.copy2(source, INSTALL_DIR / name)
    print(f"已复制到 {INSTALL_DIR}")
    with wfp.Engine() as engine:  # 先把 Claude 全部拦上，后台程序确认安全后才放行
        engine.ensure_base()
        covered = [path for path in sorted(_current_paths()) if engine.add_block(path)]
    print(f"已给 {len(covered)} 个 Claude 程序加上阻止过滤器")
    pythonw = str(Path(sys.executable).with_name("pythonw.exe"))
    xml = Path(tempfile.gettempdir()) / f"{TASK_NAME}.xml"
    xml.write_text(task_xml(current_user(), pythonw, INSTALL_DIR / "gate.py"), encoding="utf-16")
    created = _run(["schtasks", "/Create", "/TN", TASK_NAME, "/XML", str(xml), "/F"])
    xml.unlink(missing_ok=True)
    if created.returncode:
        print(f"计划任务没建成：{created.stderr.strip() or created.stdout.strip()}")
        return 1
    started = time.time()
    _run(["schtasks", "/Run", "/TN", TASK_NAME])
    return _wait_first_state(started)


def settled(state: dict | None, started: float) -> bool:
    """后台程序启动后写出了第一个确定的结论（不是"正在确认出口国家"）。"""
    from watcher import PENDING

    updated = (state or {}).get("updated")
    if not isinstance(updated, (int, float)) or updated < started:
        return False
    reasons = state.get("reasons") or []
    return bool(state.get("safe")) or not (reasons and str(reasons[0]).startswith(PENDING))


def _wait_first_state(started: float) -> int:
    import service

    for _ in range(START_WAIT * 2):
        if settled(service.read_state(STATE_FILE), started):
            break
        time.sleep(0.5)
    print("\n".join(status_lines(service.read_state(STATE_FILE), True, time.time(), cp.npm_claude(shutil.which))))
    return 0


def uninstall() -> int:
    import wfp

    _stop_task()
    _run(["schtasks", "/Delete", "/TN", TASK_NAME, "/F"])
    time.sleep(1)
    with wfp.Engine() as engine:
        engine.delete_all()
    for folder in (INSTALL_DIR, STATE_DIR):
        shutil.rmtree(folder, ignore_errors=True)
    print("网络闸门已卸载：过滤器、计划任务和文件都删了，Claude 恢复原样。")
    return 0


def status() -> int:
    import service

    installed = INSTALL_DIR.is_dir() or _run(["schtasks", "/Query", "/TN", TASK_NAME]).returncode == 0
    print("\n".join(status_lines(service.read_state(STATE_FILE), installed, time.time(), cp.npm_claude(shutil.which))))
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="claude-antiban 网络闸门（Windows）")
    parser.add_argument("command", choices=("install", "status", "uninstall", "run"))
    parser.add_argument("--output", help=argparse.SUPPRESS)
    parser.add_argument("--user", help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    if sys.platform != "win32":
        print("网络闸门只支持 Windows。")
        return 2
    if args.output:
        sys.stdout = open(args.output, "w", encoding="utf-8")  # noqa: SIM115 - 进程结束时关闭
    elif sys.stdout is not None:  # 计划任务用 pythonw 启动，没有控制台，stdout 是 None
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if args.command == "status":
        return status()
    if args.command == "run":
        import service

        return service.main()
    import wfp

    if not wfp.is_admin():
        return _relaunch_elevated(args.command)
    if args.user and args.user.lower() != current_user().lower():
        print(f"弹出的管理员窗口用的是另一个账户（{current_user()}），闸门要装在 {args.user} 上。"
              "请用管理员账户登录 Windows 后再装。")
        return 2
    return install() if args.command == "install" else uninstall()


if __name__ == "__main__":
    sys.exit(main())
