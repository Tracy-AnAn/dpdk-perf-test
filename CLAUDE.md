# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## 仓库约定

@.claude/CLAUDE.local.md

### 分支命名

- `develop`：日常开发基线
- `feature/xxx`：功能开发（从 develop 拉出）
- `hotfix/xxxx`：紧急修复（从 develop/feature/release 分支拉出）
- `release/xxx`：发布准备（从 develop 拉出，合回 develop 与 master）

## 常用命令

```bash
# 全部测试（纯标准库，python3 即可，无需 conda）
python3 -m unittest discover -s tests
# 单个测试
python3 -m unittest tests.test_runner.TestTesterSideCase -v
# 单个方法
python3 -m unittest tests.test_report.TestPanels.test_drop_panel_groups_four_counters

# 真实台架运行（需要 paramiko/pyyaml，用 conda 环境）
/home/shenyt/anaconda3/envs/dpdk_perf/bin/python main.py --run            # 全部 case
/home/shenyt/anaconda3/envs/dpdk_perf/bin/python main.py --run 4 6        # 数字是 caseN 简写
/home/shenyt/anaconda3/envs/dpdk_perf/bin/python main.py --list           # 不依赖 paramiko
python3 report_html.py result/<时间戳目录> [更多目录...]                   # 多目录合并，后者优先
```

`--run` 结束后自动在运行目录生成 `report.html`。运行期间不要碰台架（有外部 SSH 会话干扰测试的先例；pkill 台架进程必须只能发生在 run_case 的清理路径里）。

## 架构（big picture）

驱动链路：`main.py`（CLI）→ `cases/__init__.py` 注册表（`CaseSpec`：fwd_mode/tx_side/ports）+ `config/cases/caseN.yaml`（`CaseConfig`：arg_groups/duration/sizes）→ `common/runner.py::run_case`（每个 arg_group 独立启动一次 testpmd，逐包长采样）→ `common/parser.py`（控制台输出解析）→ `common/results.py`（result.json/summary.md/日志）→ `report_html.py`（独立 HTML 报告，仅标准库）。

两台机器、两种控制面：
- **DUT（testpmd）**：`common/ssh.py::ShellChannel` + `CliSession(mode="shell")`，提示符同步。`send()` 的完成判定是**行首裸提示符**（`^testpmd> $`）——命令回显行本身含提示符，忙 DUT 上真输出会晚于静默窗到达，按"任意位置出现提示符"判定会截断输出（真实事故：xstats 全空）。提示符后的异步驱动消息靠 0.5s 静默窗吸收。
- **仪表（pktgen）**：两种控制通道，由 `tester.pktgen_lua_port` 分派（非空 = socket+Lua）。
  - **CLI 盲发（缺省）**：`CliSession(mode="blind")`，经 `exec_channel`（exec+pty，**中间不能隔登录 shell，否则输入被吞**）直管 pty。就绪门 = `Pktgen:/>` 出现；命令盲发（0.2s 延迟不解析回执）；唯一回读是每包长采样末的 `redisplay` 帧（`cmd_read`），由 `common/pktgen_screen.py` 按光标定位解析主屏（列→端口映射取自行 2 的 `<id>:` 标签；计数带千分位逗号）。**不发** `set <port> tx_cycles 0`：实测 cycles 0 直接杀流量、且带 cycles 0 的 stop→start 重启会把 TX 打塌。
  - **socket+Lua（`common/lua_client.py::PktgenLuaClient`）**：TCP 直连 pktgen 的 Lua REPL（`-g 0.0.0.0:<port>`）。**Lua 配置 API 本身是好的**（oracle 链实证：socket `pktgen.set(0,'size',128)` → `portInfo().info.pkt_size` 64→128 → `pktgen.start` → 19.2Mpps 128B 级流量）。曾误诊"Lua 配置静默失效"：排查脚本把 CLI 语法（`set 0 size 128`）喂给了 Lua 解析器（非法 Lua→语法错误→不执行），而旧 io.write 哨兵按回显自匹配、从不读真实回包，错误文本无人看见。**真正的机制**：配置写都落盘，但 tx mempool 只在**停止态 start** 时重播种（SETUP_TRANSMIT_PKTS 唯一置位点；发包中 start 是 no-op，发包中 enable_range 直接拒绝）——原 socket 设计每包长从不停 start，帧冻结在首个种子（64B 默认）；"118% 线速"是 pacer 按 `pktgen_wire_size`（永远读 SINGLE 模板、无开销字节）算出的乐观节拍叠在冻结帧上。所以**无论哪个通道，包长切换必须 stop → 配置 → start**；当前框架**配置与计数全走 socket Lua**（`cmd` 按哨兵等待真实完成、能带回错误文本；pty 盲发是无 Lua 口台架的退化路径，命令序列一一对应）。计数用 `portStats(p,"port")` 累计值；`"rate"` 表每秒重置差分恒 0。协议三事实：**输入行有回显**；**print() 可达 socket**；**io.write() 不可达**（写 Lua 默认 io.output）——哨兵曾是 io.write 自匹配回显，counter 全 null。哨兵 `print("__PKTGEN" .. "_LUA_DONE__")`（拼接防回显自匹配），计数 `print("RESULT=" .. tostring(expr))`。屏刷线程与 print 共享 fd1 且光标转义无换行，回包会粘行：哨兵按字节 token 全流匹配、RESULT= 全文正则解析，**绝不做行首匹配**。`cmd` 有墙钟上限；`ShellChannel.send` 的 deadline 不被持续到达的字节豁免。pty 会话负责拉起/收尾进程（pktgen 无 tty 会退出、每组 pkill 后重启）。

## 跨文件的硬约定（改动前必读）

- **端口注入**：case yaml 的 `eal_args` 禁止携带 `-a/-w`（运行前校验拒绝并点名 case 与组号）；端口由 `dut.pcie_addrs` 自动注入——单口 case 取 `dut.single_port`（pcie_addrs 下标），双口按列表顺序。
- **包长口径**：`packet_sizes` 是线上 L2 帧长（含 4B CRC）；txonly 用例发 `set txpkts <size-4>`，最小 46B；线速% = pps×(size+20)×8/25e9，收发各自计算（`rx_line_rate_pct`/`tx_line_rate_pct`）。
- **采样**：每包长先 30s 稳定期（5 次 show，存 `settle_samples`）再 10 次正式采样；速率 = 首末计数差 ÷ 真实时间差，双向同时算（txonly 取 tx 为线速方向）。**tester 侧每包长 stop → 配置 → start**：tx mempool 只在停止态 start 重播种（发包中 start 是 no-op），重启本身安全——此前实测的"stop/start 打塌 TX 到 ~1%"是 `set cycles 0` 的残留伤害（不带 cycles 0 的重启满速）；`set cycles 0` 单独即可杀流量，与 `screen off` 一样禁发。
- **xstats 键名按网卡代际不同**：xq210a 是 `rx_pkts.nic`，xq2107 是 `rx_pkt.nic`。分母解析一律走 `common/results.py::rx_pkts_nic()`（键名序列 fallback），不要直接 `.get("rx_pkts.nic")`。
- **`DROP_COUNTERS`（results.py）是单一事实源**：runner 的 summary 行、summary.md 计数列、HTML 图例/面板/表格全部由它驱动，增删计数器只改这一处 + 相应测试。占收包比（分母 `rx_pkts.nic`）只在 HTML 报告；`tx_host_drops` 是发方向计数，只有计数列没有比例列。
- **旧 result.json 兼容**：无 rx/tx 拆分键的行在 HTML 显示 `-`（不显示伪造 0）；旧 `line_rate_pct` 归入按 case id 推断的加载方向列（case2/case5 = txonly）。
- **HTML 多 arg_group**：每组一个面板，标题带 testpmd_args（如 `--rxq=1 --txq=1`）；数据表加"变体"列；方向标注（收方向/发方向/收发）只挂吞吐面板，不挂丢包面板。

## 配置与凭据

- `config/global*.yaml` 含真实凭据，**已 gitignore，严禁提交**；多台架用副本（如 `global-210a.yaml`）+ `--config` 切换。git 历史已做过一次凭据清除（filter-branch），不要让密码再次进入历史。
- `arg_groups` 是变体列表：每组独立完整启动 testpmd、跑全部包长；组间自动 quit + pkill 清场。

## 结果产物

`result/<YYYYmmdd-HHMMSS>/<caseN>/`：`result.json`（含 `tester` 字段 = 仪表自报速率）、`summary.md`（收发速率 + 4 个丢包计数，无比例列）、`stats_samples.log`、`session_dut.log`/`session_tester.log`；运行级 `environment.txt`（一次性 testpmd 会话抓所有口 `show port info` + `sudo -n lspci -s <addr> -vvv`，无 NOPASSWD 时回退免 sudo）与 `report.html`。

## 测试写法

`run_case` 接受可注入的 `clock`/`sleep`，测试全部走假时钟与假会话：`FakeChan`（支持 `(delay, bytes)` 分阶段到达，建模忙 DUT 的迟到输出）、`FakeCliSession`（罐头输出 + 命令流断言，`TESTER_FRAME` 为 pktgen 主屏帧样例）、`write_case`（test_report 夹具，单/多 arg_group 与 legacy rate 形状可配）。修 bug 先在测试里复现回归（如截断、int/str 键、逗号计数），再改实现。
