# 网络闸门：设计（2026-12-02）

可选的 Windows 加固。Claude 程序只能经 Clash 联网，Clash 一旦不安全（直连模式、选了 DIRECT、出口在中国等），Claude 立刻断网，安全了再自动恢复。不改 Claude，也不改 Clash。

## 要防的情况

1. 绕过 Clash：系统代理被清掉、Clash 没开、`HTTPS_PROXY` 丢了、程序自己不认代理（QUIC/UDP、WebRTC、浏览器内置的安全 DNS）。这时 Claude 会用真实 IP 直连。
2. Clash 自己直连：Clash 被切到直连模式，或者 Claude 用的那个组选成了 DIRECT。Claude 连的还是本机端口，是 Clash 替它直连出去的。
3. 出口不对：节点换到了中国大陆、香港、澳门或其他受限地区。

只靠规则做不到：防火墙管不了第 2 种，Clash 管不了第 1 种。

## 实测结论（决定了做法）

- Windows 防火墙规则**拦不住**到 127.0.0.1 的连接，明确写 `remoteip=127.0.0.1` 也拦不住。"只许连本机"那一半它能做，"断网"做不了。
- WFP（防火墙底下的 Windows 过滤平台）自己加的过滤器**能拦**本机连接：给复制出来的 curl 加阻止过滤器后，到 127.0.0.1 的连接立刻被拒；删掉后恢复。
- WFP 按程序的真实路径匹配。商店版应用目录被挪到 D 盘时，`C:\Program Files\WindowsApps\…` 和 `D:\WindowsApps\…` 两种写法算出的是同一个程序标识，和内核看到的进程路径一致。
- Claude 的路径随版本变：桌面端是商店版（`Claude_<版本>_x64__pzs8sxrjxfjjc\app\claude.exe`），桌面端自带的 Claude Code 在 `%APPDATA%\Claude\claude-code\<版本>\<哈希>\claude.exe`，同一天就能变两次。命令行版原生安装在 `~\.local\bin\claude.exe`，路径固定。

## 做法

全部用 WFP，放在闸门自己的提供者（provider）和子层（sublayer）里，卸载时整体删除。每个 Claude 程序路径、IPv4 和 IPv6 两层各有：

| 过滤器 | 存在方式 | 权重 | 作用 |
|---|---|---|---|
| 阻止 | 持久（重启还在） | 低 | 这个程序的所有出站连接一律拒绝 |
| 放行本机 | 动态（属于后台程序的会话） | 高 | 只放行本机地址 |
| 放行假 IP 段 | 动态 | 高 | 只放行 Clash 的 fake-ip 段（默认 198.18.0.0/16，从配置读），给 TUN 用 |

同一子层里权重高的先匹配。两条放行规则存在时，Claude 只能连本机和假 IP 段，也就是只能经 Clash；它们不存在时，Claude 一个连接也建不起来。

放行规则是动态的：后台程序退出、崩溃、被结束时，Windows 自动删掉它们。所以后台程序出任何问题，结果都是 Claude 断网，不会是 Claude 直连。

## 后台程序

登录时由计划任务启动，以当前用户身份、最高权限运行（安装时点一次 UAC）。失败后每分钟重启一次。

每 0.5 秒：
- 读 Clash 控制接口（Clash Verge 的命名管道；`clash-verge.yaml` 里写的管道名不对，按 `verge-mihomo*` 在 `\\.\pipe\` 下找，找不到再试 `external-controller` 的 TCP 地址）。
- 判断是否安全，条件全部满足才算安全：
  1. 接口能连上。
  2. 模式是规则或全局（直连模式不安全）。
  3. 规则模式下，Clash 实际加载的规则里有 `PROCESS-NAME,claude.exe,<组>`，前面只有 REJECT 类的规则、针对别的进程的规则和局域网地址规则；全局模式下起点是 GLOBAL。前面有任何直连的域名规则都算不安全：Claude 会访问哪些域名事先不知道（还有 Cloudflare 人机验证这类第三方），而 Clash 替 Claude 发出的直连在 Windows 网络层上是 Clash 自己的连接，分不出是替谁发的，只能在规则顺序上提前排除。规则模式下 Clash 关闭了进程识别（`find-process-mode: off`）也算不安全。会自己切换的组（url-test、fallback）只要有一个成员会直连就算不安全。
  4. 从起点顺着各组当前选中的项往下找（`/proxies` 的 `now`；负载均衡和链式组检查全部成员），最后是真节点或 REJECT。遇到 DIRECT、COMPATIBLE、PASS、找不到的名字、环路，都不安全。
  5. 出口国家不在受限名单（`findings.RESTRICTED`：CN、HK、MO、RU、BY、IR、KP、SY、CU）。
- 列出正在运行的 `claude.exe` 的真实路径。新出现的路径马上补上阻止过滤器（不安全时只加阻止，安全时再加放行）。

出口国家：经代理端口请求中立服务（`1.1.1.1/cdn-cgi/trace`，取 `loc`），在三种时候查：启动时、上面第 4 条走到的节点变了时、之后每 5 分钟。查不到时算不安全，15 秒后重试。第一次查到之前保持断网，所以开机后 Claude 会断网几秒。

每 60 秒重新扫一遍安装位置：桌面端安装目录（`Get-AppxPackage`，较慢，所以只在这时调用）、`%APPDATA%\Claude\claude-code\*\*\claude.exe`、`~\.local\bin\claude.exe`、PATH 上的 `claude.exe`。已经不存在的路径删掉对应的过滤器。

状态变化时：增删放行过滤器，弹一条 Windows 通知说明原因（"Claude 网络已阻断：Clash 处于直连模式"、"Claude 网络已恢复"），把状态写进 `%ProgramData%\claude-antiban-gate\state.json`（当前结论、原因、覆盖的路径、最近一次检查和出口查询的时间）。

## 命令

`python scripts/gate/gate.py <命令>`：

- `install`：没有管理员权限时自己申请（UAC）。把闸门的脚本（`scripts/gate/*.py`、`netchecks.py`、`findings.py`）复制到 `C:\Program Files\claude-antiban-gate\`，普通程序改不了要以最高权限运行的代码。建提供者、子层和阻止过滤器，注册并启动计划任务，等到第一次状态写出来后打印结果。
- `status`：不需要管理员。读 `state.json` 和计划任务，打印：是否安装、后台程序是否在跑（`state.json` 超过 10 秒没更新算没在跑）、当前安全与否和原因、覆盖了哪些 Claude 路径。
- `pause`：申请 UAC，停任务并禁用它（登录和每 5 分钟都不再拉起），删光过滤器，`state.json` 记为暂停。用于用户确定网络没问题、闸门却一直断网的时候；重启后仍是暂停，`status` 会显示。
- `resume`：同 `install`，只是不重新复制文件；重新注册的计划任务是启用的。
- `uninstall`：申请 UAC，停任务、删任务、删子层里的所有过滤器、子层和提供者、删安装目录和状态目录。卸载后 Claude 恢复原样。
- `pause` 和 `uninstall` 删过滤器之前先拿到后台程序的互斥体：`schtasks /End` 返回时旧进程可能还没退出，还可能再加一条阻止过滤器。后台程序启动时同样会等上一个退出（最多 20 秒），不会看到互斥体还在就直接退出。
- `run`：后台程序本身，由计划任务调用。
- `tray`：托盘图标。以普通权限运行（管理员身份运行时，资源管理器发来的点击会被 UIPI 挡掉，所以拒绝运行），每秒读一次 `state.json`，不碰过滤器。图标是盾牌加白色符号（`tray_icon.py`，标准库超采样画出来，颜色和符号都能区分，色弱也看得出）：绿 ✓ = 放行，黄 ⋯ = 正在确认出口国家，红 ✕ = 断网，红 ! = 后台程序没在运行，灰 ‖ = 已暂停；悬停显示原因；左键弹出状态面板（`tray_flyout.py`，自己画的窗口：MessageBox 会按图标类型固定播放系统提示音且关不掉。面板跟着点击位置出现，任务栏在底部时在图标上方、菜单栏在顶部时在下方；圆角、阴影，跟随系统深浅色；受管程序显示名称而不是路径，GDI 画不出的国旗表情去掉；右上角 ✕、Esc 或失去焦点时关闭）；右键暂停/恢复（开一个窗口跑 `gate.py pause|resume`）、打开日志。`install` 把它写进 HKCU 的 Run 键，并在 UAC 那一步结束后由原来的普通权限进程重新打开；`uninstall` 删掉 Run 键并发 `WM_CLOSE` 关掉它；安装目录没了它也自己退出。只允许一个实例。

## 不管的东西

- agent 运行的程序（curl、git、pip、npm、python 等）不在闸门里，国内下载照常按 Clash 规则直连。
- Claude 包里的其他程序（SSH 远程、GitHub 工具、Chrome 连接器、Cowork 服务）不在闸门里。它们连的是用户自己的服务器、GitHub 或本机程序，不连 Anthropic。
- 只支持 Windows 和 Clash Verge（mihomo 内核）。macOS、Linux、v2rayN 不支持。
- Claude Code 必须是原生安装（`claude.exe`）。用 npm 装的跑在 `node.exe` 里，没法单独管住；`status` 会提示。

## 已知限制

- 从安全变成不安全的那一刻，最多有 0.5 秒的空档。
- Claude 更新到新路径后，新进程最多有 0.5 秒不在闸门里。
- Claude 连局域网地址会被拦（比如局域网里的 MCP 服务器）。
- Cowork 虚拟机：日志显示它连 Anthropic 时由桌面端 `claude.exe` 代理，所以在闸门里。虚拟机里其他放行域名的流量走 Windows 的网络地址转换，不在闸门里。还没实测过。
- 以最高权限运行的后台程序用的是用户目录里的 Python，能改那个目录的程序理论上可以借它提权。Windows 本身不把 UAC 当作安全边界，这里也一样；脚本本身放在 Program Files 里。
- 后台程序如果不在了，Claude 会一直断网，直到它重新起来或者运行 `uninstall`。没走卸载就删掉闸门文件时，阻止过滤器还在；`status` 和 README 都写明恢复办法。

## 测试

- 能计算的部分写单元测试：Clash 状态判断（用假的接口数据）、路径发现、过滤器方案（每个路径应有哪些过滤器）、后台程序的状态转换（用假的 WFP 和假时钟）、计划任务 XML、安装方案。
- WFP 本身用真机验证，对象是复制出来的 `gatetest-curl.exe`，不是 Claude：放行时本机能连、外网被拒；不安全时本机也被拒；结束后台程序后本机立刻被拒；卸载后全部恢复。测试在 `tests/test_gate_wfp.py`，要管理员权限并设 `GATE_LIVE=1` 才跑。
- 2026-12-02 在一台 Windows 11 + Clash Verge 的电脑上装过一遍：找到并拦住 5 个 Claude 程序路径；后台程序判定安全后，每个程序各有 2 条阻止过滤器、3 条放行过滤器（本机 IPv4、本机 IPv6、fake-ip 段）；用 `schtasks /End` 结束后台程序，放行过滤器随即消失、阻止过滤器留着；再 `schtasks /Run`，约 1.5 秒后重新判定安全、放行恢复。后台程序常驻内存约 37 MB。
- 2026-12-03 在同一台电脑上照桌面快捷方式的命令原样跑了 `pause` 和 `resume`：暂停约 1.4 秒，过滤器从 20 条变成 0 条，后台程序退出，`status` 显示"已暂停"；恢复后约 2.6 秒重新判定安全，过滤器回到 20 条，计划任务在运行。商店版桌面端会以 `C:\Program Files\WindowsApps\…` 和 `D:\WindowsApps\…` 两种写法各被找到一次，算同一个程序，安装提示按程序计数。
- 不用 `claude` 命令行、也不访问 claude.ai 做测试。
