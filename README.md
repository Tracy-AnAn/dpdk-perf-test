# dpdk_perf_test

针对 2x25GE 网卡在 dpdk-testpmd 下的性能自动化测试框架。
仪表（tester）运行 pktgen 发包，通过 SSH 远程控制 DUT 与仪表完成测试。

## 拓扑假设

- 仪表：2x25GE 网卡，运行 pktgen
- DUT：2x25GE 网卡，运行 dpdk-testpmd
- 仪表 1 口与 DUT 1 口对接，仪表 2 口与 DUT 2 口对接（**仪表端口 i <-> DUT 端口 i**）
- DUT 端口编号即 `global.yaml` 中 `pcie_addrs` 列表的下标（0、1）
- 单口用例使用 `global.yaml` 中 `dut.single_port` 指定的端口，仪表使用对应端口发包
- case 的 `eal_args` 不写 `-a`；框架按 case 端口数自动注入：单口用 `single_port`，双口按 `pcie_addrs` 顺序

## 环境与安装

- Python 3.8+
- 依赖：paramiko（SSH）、pyyaml

```bash
pip install -r requirements.txt
```

离线运行单元测试（不发起任何网络连接）：

```bash
python3 -m unittest discover -s tests -v
```

## 运行

在项目根目录下执行：

```bash
# 列出全部支持的 case 及描述
python3 main.py --list

# 运行全部 case
python3 main.py --run

# 运行指定 case（数字是 caseN 的简写）
python3 main.py --run 1 3

# 指定全局配置与结果输出目录
python3 main.py --run --config config/global.yaml --result ./results
```

任一 case 失败即停止（fail fast），退出码 1；全部成功退出码 0。

## 全局配置 config/global.yaml

| 字段 | 说明 | 默认 |
| --- | --- | --- |
| dut.ip / dut.username | DUT 的 SSH 地址与账号 | 必填 |
| dut.password | SSH 密码；留空表示使用密钥认证 | 空 |
| dut.testpmd_path | dpdk-testpmd 可执行程序路径；留空表示直接用 `dpdk-testpmd`（依赖 PATH） | 空 |
| dut.pcie_addrs | 被测网卡 PCIe 地址列表，必须恰好 2 个，顺序即端口编号；case 的 eal_args 不写 `-a`，框架自动注入 | 必填 |
| dut.single_port | 单口用例（case1/2/3）使用的端口，为 pcie_addrs 的下标 | 0 |
| tester.ip / tester.username | 仪表服务器的 SSH 地址与账号 | 必填 |
| tester.password | SSH 密码；留空表示使用密钥认证 | 空 |
| tester.pktgen_cmd | pktgen 完整启动命令，例如 `./pktgen -l 1-3 -n 4 -- -P -m '[1:2].0, [2:3].1'` | 必填 |
| tester.pktgen_lua_port | 可选；设置即启用 socket+Lua（TCP REPL）控制通道：pktgen 仍经 exec+pty 启动，但命令与计数读取走 TCP+Lua（不再盲发 CLI / 抓屏）。要求 `pktgen_cmd` 含 `-g 0.0.0.0:<port>`（同一端口号），且 pktgen 以 `-Denable_lua=true` 构建 | 空 |

## case 配置 config/cases/caseN.yaml

| 字段 | 说明 |
| --- | --- |
| description | case 描述（`--list` 显示） |
| arg_groups | 启动参数组，1..N 组；多组时遍历每组都测一遍 |
| arg_groups[].eal_args | EAL 参数，如 `-l 0-16 --main-lcore 16`；**不要写 `-a`**，端口由框架按 dut.pcie_addrs 自动注入 |
| arg_groups[].testpmd_args | testpmd 应用参数，如 `-i --txd=4096 --rxd=4096` |
| arg_groups[].testpmd_cmds | 可选；testpmd 启动后、设置 fwd 模式前执行的交互命令列表 |
| duration_sec | 每个包长的持续发包时间（秒），> 0 |
| packet_sizes | 测试包长数组，**线上 L2 帧长（含 4 字节 CRC）** |

包长约定：`packet_sizes` 是线上传输的 L2 帧长（含 4B CRC）。txonly 用例
（case2/case5）发包时执行 `set txpkts <size-4>`，即 testpmd 载荷长度
不含 CRC；最小包长必须 >= 46（42B 头部 + 4B CRC），否则运行前校验报错。

发包约定：框架在每次开始发包前都会先向 pktgen 发送 `stp`，因此
`pktgen_cmd` 的启动方式不受限制（pktgen 的 `-f <脚本>` 即使在启动时
自动开始发包，也不会影响统计基线）。

稳定期约定：每个包长开始正式采样前有 **30 秒稳定期**（引擎爬坡到
稳态），期间执行 5 次 `show port stats all` 仅作观察，不计入速率
计算；稳定期后按 `duration_sec` 正式采样 10 次，速率取自正式采样。
每个包长总耗时约 30 秒 + `duration_sec`。稳定期数据保存在
result.json 的 `settle_samples`，可用于查看爬坡过程。

## 内置 case

| id | 描述 | fwd 模式 | 发包侧 | 端口数 |
| --- | --- | --- | --- | --- |
| case1 | 单口rxonly性能测试 | rxonly | 仪表 | 1 |
| case2 | 单口txonly性能测试 | txonly | DUT | 1 |
| case3 | 单口io性能测试 | io | 仪表 | 1 |
| case4 | 双口rxonly性能测试 | rxonly | 仪表 | 2 |
| case5 | 双口txonly性能测试 | txonly | DUT | 2 |
| case6 | 双口io性能测试 | io | 仪表 | 2 |

## 结果文件

结果根目录默认 `./result`，可用 `--result` 指定。每次运行在根目录下生成
一个时间戳目录（年月日时分秒），同一次运行的所有 case 并列在其下：

```
result/
└── 20261223-184549/        本次运行的时间戳
    ├── environment.txt     环境信息，每次运行一份（与 case 无关）
    ├── report.html         运行结束自动生成的 HTML 图表报告
    ├── case1/              每个 case 一个目录
    │   ├── result.json
    │   ├── summary.md
    │   ├── stats_samples.log
    │   ├── tester_screen.log   仪表 pktgen 屏幕快照（每个包长一帧）
    │   ├── session_dut.log
    │   └── session_tester.log
    └── case2/
```

| 文件 | 内容 |
| --- | --- |
| environment.txt | 环境信息，每次运行采集一份：所有配置端口的 `show port info`（驱动/版本）+ 每个网口地址的 `sudo lspci -s <addr> -vvv` 详细 PCI 信息 |
| report.html | 全部 case 的吞吐曲线与丢包计数图、数据表（含占收包比）；运行结束自动生成，也可手动 `python3 report_html.py <run目录>` |
| result.json | 完整结果：每组的每个包长 10 次采样计数、由首末计数差算出的收发 pps/Mbit/s、testpmd 自报 pps、仪表 pktgen 自报速率（tester 字段，单口/双口 io/rxonly 用例；CLI 抓屏模式字段为 rx/tx pps + pkts/mbits，socket+Lua 模式为 tx/rx pps + opackets/ipackets，报告只消费 tx_pps）、fwd stats 与 xstats 解析结果 |
| summary.md | 汇总表：每组 x 每包长 x 每端口的收/发速率（rx_pps、tx_pps、Mbit/s）、线速百分比，以及 4 个丢包计数（dma_missed / rmac_full / rmac_half / tx_host_drop）；占收包比只在 HTML 报告中 |
| stats_samples.log | 10 次采样的 `show port stats all` 原始输出 |
| tester_screen.log | 每个包长采样结束后 `redisplay` 抓取的 pktgen 主屏帧（原始 ANSI 流；仅 CLI 抓屏模式生成）；解析出的各口 tx pps 进 result.json 与 HTML 报告的"仪表 tx_pps"列 |
| session_dut.log / session_tester.log | DUT / 仪表交互会话完整记录 |

速率计算（收发两个方向各自计算、各自显示）：

- pps = (末次计数 - 首次计数) / 采样时间差；rx 用 rx_packets/rx_bytes，
  tx 用 tx_packets/tx_bytes；计数非单调或时间差为 0 时记 0.0
- Mbit/s = (末次字节数 - 首次字节数) x 8 / 采样时间差
- 线速百分比（summary.md，rx/tx 各一列）：`wire_bps / 25e9 x 100`，其中
  `wire_bps = pps x (包长 + 20) x 8`，20B = 前导码/SFD(8B) + 帧间隙(12B)；
  **25 Gbit/s 为 25GE 线速基准**

## 代码结构

```
main.py            CLI 入口（--list 不依赖 paramiko）
common/ssh.py      SshClient + ShellChannel（仅传输层）
common/cli_session.py  交互式 CLI 应用（testpmd/pktgen）会话
common/lua_client.py   pktgen socket+Lua（TCP REPL）控制客户端
common/config.py   配置加载与校验
common/ports.py    从 eal 参数解析使用的端口
common/parser.py   testpmd 输出解析
common/results.py  结果文件写出
common/runner.py   用例编排
common/registry.py case 注册表（不依赖 ssh）
cases/caseN.py     case 声明
tests/             离线单元测试
```
