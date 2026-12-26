from __future__ import annotations

import contextlib
import io
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from common.config import ArgGroup, CaseConfig, DutConfig, GlobalConfig, \
    TesterConfig
from common.registry import CaseSpec
from common.runner import SAMPLE_COUNT, SETTLE_SAMPLES, collect_environment, run_case

# Canned DPDK-format outputs the fake DUT returns.
FWD_TEXT = """
  ---------------------- Forward statistics for port 0 ----------------------
  RX-packets: 1250000      RX-dropped: 0           RX-total: 1250000
  TX-packets: 1249990      TX-dropped: 10          TX-total: 1250000
  ----------------------------------------------------------------------------
"""

XSTATS_TEXT = """
###### NIC extended statistics for port 0 ######
rx_good_packets: 1250000
tx_good_packets: 1249990
rx_missed_errors: 3
rx_pkts.nic: 2000000
rx_dma_missed_pkt: 100
pwc_rmac_full_drop: 200
pwc_rmac_half_drop: 0
tx_host_drops: 400
"""

INFO_TEXT = """
Device name: 0000:02:00.0
Ethernet address: AA:BB:CC:DD:EE:01
Driver name: xq210a_ibp
Firmware-version: 1.2.3
"""

LSPCI_TEXT = """
00:00.0 Host bridge: Intel Corporation
02:00.0 Ethernet controller: Device 1da7:2100 (rev 01)
02:00.1 Ethernet controller: Device 1da7:2100 (rev 01)
"""

# one pktgen Main Page redraw for two ports, as parse_main_page expects
TESTER_FRAME = (
    "\x1b[2J"
    "\x1b[2;22H   0:P------\x1b[2;46H   1:P------"
    "\x1b[4;22H            37201000\x1b[5;22H            37202500"
    "\x1b[6;22H             17856/17856"
    "\x1b[7;22H          3300000000\x1b[8;22H          3400000000"
    "\x1b[4;46H            37202000\x1b[5;46H            37201500"
    "\x1b[6;46H             17855/17855"
    "\x1b[7;46H          3300000000\x1b[8;46H          3400000000"
)


class FakeSsh(object):
    """exec-only ssh stub: records commands, returns canned lspci output."""

    def __init__(self):
        self.execs = []

    def exec(self, cmd, timeout=30.0):
        self.execs.append(cmd)
        return LSPCI_TEXT

PKTGEN_CMD = "./pktgen -l 1-3 -n 4 -- -P -m '[1:2].0, [2:3].1'"


def _stats_block(port, n, stats_mode):
    """One port-stats block matching the counters a real run reports.

    stats_mode "rx" (tester-side cases): rx counters grow per sample, tx
    stays at zero. "tx" (txonly cases): the mirror image.
    """
    if stats_mode == "tx":
        rx_pkts, rx_bytes, tx_pkts, tx_bytes = 0, 0, 1000 * n, 640 * n
        rx_pps, tx_pps = 0, 100
    else:
        rx_pkts, rx_bytes, tx_pkts, tx_bytes = 1000 * n, 640 * n, 0, 0
        rx_pps, tx_pps = 100, 0
    return (
        "###### NIC statistics for port %d ######\n"
        "RX-packets: %d          RX-missed: 0           RX-bytes:  %d\n"
        "RX-errors: 0            RX-nombuf: 0           TX-packets: %d\n"
        "TX-errors: 0            TX-bytes:  %d\n"
        "###### Throughput (since last show) ######\n"
        "Rx-pps:      %d\n"
        "Rx-bps:      512000\n"
        "Tx-pps:      %d\n"
        "Tx-bps:      0\n"
        % (port, rx_pkts, rx_bytes, tx_pkts, tx_bytes, rx_pps, tx_pps))


class FakeCliSession(object):
    """In-memory CliSession standing in for the SSH-launched consoles.

    `show port stats all` returns counters that grow linearly with the call
    index, so first-vs-last deltas are deterministic under a fake clock.
    """

    instances = []
    stats_ports = [0]
    stats_mode = "rx"

    def __init__(self, ssh, launch_cmd, prompt, mode="shell"):
        self.launch_cmd = launch_cmd
        self.prompt = prompt
        self.mode = mode
        self.commands = []
        self._stats_calls = 0
        FakeCliSession.instances.append(self)

    def start(self):
        return self

    def cmd(self, line):
        self.commands.append(line)
        if self.prompt == "testpmd> ":
            if line.startswith("show port info "):
                return INFO_TEXT
            if line == "show port stats all":
                self._stats_calls += 1
                return "".join(_stats_block(p, self._stats_calls,
                                            FakeCliSession.stats_mode)
                               for p in FakeCliSession.stats_ports)
            if line == "show fwd stats all":
                return FWD_TEXT
            if line == "show port xstats all":
                return XSTATS_TEXT
        return ""

    def cmd_read(self, line, delay=1.0):
        self.commands.append(line)
        return TESTER_FRAME

    def quit(self, line="quit"):
        self.commands.append(line)

    def transcript(self):
        return "transcript of %s session\n" % self.prompt


class FakeLuaClient(object):
    """In-memory PktgenLuaClient: records the Lua command stream (reads
    recorded as "=<expr>") and returns counter values from per-expression
    queues the test primes, so first-vs-last deltas are deterministic
    under the fake clock. Reads also snapshot the harness clock's tick
    counter via tick_ref, letting tests compute each read window's dt
    without hard-coding unrelated clock calls.
    """

    instances = []
    values = {}      # expr -> [values popped in order]
    tick_ref = lambda: 0  # noqa: E731

    def __init__(self, host, port, timeout=10.0):
        self.host = host
        self.port = port
        self.commands = []
        self.reads = []  # (tick, expr, value)
        FakeLuaClient.instances.append(self)

    def start(self):
        return self

    def cmd(self, line, timeout=None):
        self.commands.append(line)
        return ""

    def read_int(self, expr):
        self.commands.append("=" + expr)
        value = FakeLuaClient.values[expr].pop(0)
        self.reads.append((FakeLuaClient.tick_ref(), expr, value))
        return value

    def quit(self):
        self.commands.append("pktgen.quit()")

    def transcript(self):
        return "lua session %s:%s\n" % (self.host, self.port)


class RunCaseHarness(unittest.TestCase):

    def setUp(self):
        FakeCliSession.instances = []
        FakeCliSession.stats_ports = [0]
        FakeCliSession.stats_mode = "rx"
        patcher = mock.patch("common.runner.CliSession", FakeCliSession)
        patcher.start()
        self.addCleanup(patcher.stop)
        redirect = contextlib.redirect_stdout(io.StringIO())
        redirect.__enter__()
        self.addCleanup(redirect.__exit__, None, None, None)
        self.gcfg = GlobalConfig(
            dut=DutConfig(ip="dut-ip", username="root",
                          pcie_addrs=["0000:05:00.0", "0000:06:00.0"],
                          single_port=0),
            tester=TesterConfig(ip="tester-ip", username="root",
                                pktgen_cmd=PKTGEN_CMD))
        self.dut_ssh = FakeSsh()
        self.tester_ssh = object()
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.out_dir = Path(self._tmp.name)

    def make_cfg(self, eal="-l 2-3 -n 4", sizes=(64,),
                 cmds=(), duration=100, nargs=1):
        return CaseConfig(
            description="fake case",
            arg_groups=[ArgGroup(eal_args=eal, testpmd_args="-i",
                                 testpmd_cmds=list(cmds))
                        for _ in range(nargs)],
            duration_sec=float(duration), packet_sizes=list(sizes))

    def make_clock(self, step=10.0):
        state = {"k": 0}

        def clock():
            value = 100.0 + step * state["k"]
            state["k"] += 1
            return value
        return clock

    def run_case(self, spec, cfg):
        return run_case(spec, cfg, self.gcfg, self.dut_ssh, self.tester_ssh,
                        self.out_dir, clock=self.make_clock(),
                        sleep=lambda _s: None)

    @property
    def dut_sessions(self):
        return [f for f in FakeCliSession.instances
                if f.prompt == "testpmd> "]

    @property
    def pktgen_sessions(self):
        return [f for f in FakeCliSession.instances
                if f.prompt == "Pktgen:/>"]


class TestTesterSideCase(RunCaseHarness):

    def setUp(self):
        super(TestTesterSideCase, self).setUp()
        self.spec = CaseSpec(id="case1", fwd_mode="rxonly", tx_side="tester",
                             ports=1)
        self.result = self.run_case(self.spec, self.make_cfg())

    def test_two_sessions_created(self):
        self.assertEqual(len(self.dut_sessions), 1)
        self.assertEqual(len(self.pktgen_sessions), 1)
        # testpmd is prompt-synced; pktgen is blind (full-screen UI)
        self.assertEqual(self.dut_sessions[0].mode, "shell")
        self.assertEqual(self.pktgen_sessions[0].mode, "blind")

    def test_launch_commands(self):
        self.assertEqual(
            self.dut_sessions[0].launch_cmd,
            "dpdk-testpmd -l 2-3 -n 4 -a 0000:05:00.0 -- -i")
        self.assertEqual(self.pktgen_sessions[0].launch_cmd, PKTGEN_CMD)

    def test_dut_command_stream(self):
        self.assertEqual(self.dut_sessions[0].commands, [
            "set fwd rxonly",
            "start",
            "clear port stats all",
            "clear fwd stats all",
        ] + ["show port stats all"] * 15 + [
            "show fwd stats all",
            "show port xstats all",
            "quit",
        ])

    def test_pktgen_command_stream(self):
        # per size: stop -> enable range -> range fields -> set size ->
        # start; the tx mempool only reseeds on a start from stopped
        self.assertEqual(self.pktgen_sessions[0].commands, [
            "stop 0",
            "enable 0 range",
            "range 0 size start 64",
            "range 0 size min 64",
            "range 0 size max 64",
            "range 0 size increment 0",
            "set 0 size 64",
            "start 0",
            "redisplay",
            "quit",
        ])

    def test_tester_tx_pps_recorded(self):
        # pktgen's own view of the offered load, per tester port
        tester = self.result["groups"][0]["sizes"][0]["tester"]
        self.assertEqual(tester["ports"][0]["tx_pps"], 37202500)
        self.assertEqual(tester["ports"][1]["tx_pps"], 37201500)

    def test_clear_precedes_traffic_start(self):
        pkt = self.pktgen_sessions[0].commands
        dut = self.dut_sessions[0].commands
        self.assertLess(dut.index("clear port stats all"),
                        dut.index("clear fwd stats all"))
        self.assertLess(dut.index("clear fwd stats all"),
                        dut.index("show port stats all"))
        # traffic starts once after the first size config and never
        # stops until teardown
        self.assertGreater(pkt.index("start 0"),
                           pkt.index("enable 0 range"))
        self.assertEqual(pkt.count("start 0"), 1)
        self.assertEqual(pkt.count("stop 0"), 1)
        self.assertEqual(pkt[-2], "redisplay")
        self.assertEqual(pkt[-1], "quit")

    def test_settle_before_official_samples(self):
        dut = self.dut_sessions[0].commands
        first_show = dut.index("show port stats all")
        # 5 settle shows followed by the 10 official samples
        self.assertEqual(dut[first_show:first_show + 5],
                         ["show port stats all"] * 5)
        self.assertEqual(dut[first_show + 5:first_show + 15],
                         ["show port stats all"] * 10)
        size_result = self.result["groups"][0]["sizes"][0]
        self.assertEqual(len(size_result["settle_samples"]), 5)
        self.assertEqual(len(size_result["samples"]), 10)
        # official samples start after the settle window in fake-clock time
        self.assertEqual(size_result["settle_samples"][0]["t"], 100.0)
        self.assertEqual(size_result["samples"][0]["t"], 150.0)
        self.assertEqual(size_result["samples"][9]["t"], 240.0)
        self.assertIn("settle case=case1",
                      (self.out_dir / "stats_samples.log").read_text())

    def test_ten_samples_recorded(self):
        size_result = self.result["groups"][0]["sizes"][0]
        self.assertEqual(len(size_result["samples"]), 10)

    def test_rates_from_counter_deltas(self):
        # rx counters: rx_packets 1000 -> 10000 over 90 s => 100 pps
        #              rx_bytes    640 ->  6400 over 90 s => 0.000512 Mbit/s
        # tx counters stay at 0 for a tester-side case
        rate = self.result["groups"][0]["sizes"][0]["rate"]["0"]
        self.assertAlmostEqual(rate["rx_pps"], 100.0, places=6)
        self.assertAlmostEqual(rate["rx_mbps"], 0.000512, places=9)
        self.assertAlmostEqual(rate["tx_pps"], 0.0, places=9)
        self.assertAlmostEqual(rate["rx_line_rate_pct"],
                               100.0 * (64 + 20) * 8 / 25e9 * 100, places=9)
        self.assertAlmostEqual(rate["tx_line_rate_pct"], 0.0, places=9)

    def test_reported_pps_kept(self):
        reported = self.result["groups"][0]["sizes"][0]["reported_pps"]
        self.assertEqual(reported["0"], 100.0)

    def test_fwd_and_xstats_kept(self):
        size_result = self.result["groups"][0]["sizes"][0]
        self.assertEqual(size_result["fwd_stats"][0]["rx_packets"], 1250000)
        self.assertEqual(size_result["fwd_stats"][0]["tx_dropped"], 10)
        self.assertEqual(size_result["xstats"][0]["rx_good_packets"],
                         1250000)

    def test_result_files_written(self):
        self.assertTrue((self.out_dir / "result.json").is_file())
        self.assertTrue((self.out_dir / "stats_samples.log").is_file())
        self.assertIn("size=64 sample=10/10",
                      (self.out_dir / "stats_samples.log").read_text())
        summary = (self.out_dir / "summary.md").read_text(encoding="utf-8")
        self.assertIn("100.00", summary)
        self.assertIn("| 1 | 64 | 0 |", summary)
        for name in ("session_dut.log", "session_tester.log"):
            self.assertTrue((self.out_dir / name).stat().st_size > 0)


class TestDutSideCase(RunCaseHarness):

    def setUp(self):
        super(TestDutSideCase, self).setUp()
        FakeCliSession.stats_mode = "tx"
        self.spec = CaseSpec(id="case2", fwd_mode="txonly", tx_side="dut",
                             ports=1)
        self.result = self.run_case(self.spec,
                                    self.make_cfg(sizes=(64, 128)))

    def test_rates_use_tx_counters(self):
        # tx counters: 1000 -> 10000 over 90 s => 100 pps; rx stays at 0,
        # so an rx-derived rate would be 0.0 and fail this assertion.
        rate = self.result["groups"][0]["sizes"][0]["rate"]["0"]
        self.assertAlmostEqual(rate["tx_pps"], 100.0, places=6)
        self.assertAlmostEqual(rate["tx_mbps"], 0.000512, places=9)
        self.assertAlmostEqual(rate["rx_pps"], 0.0, places=9)
        self.assertAlmostEqual(rate["tx_line_rate_pct"],
                               100.0 * (64 + 20) * 8 / 25e9 * 100, places=9)
        self.assertAlmostEqual(rate["rx_line_rate_pct"], 0.0, places=9)
        reported = self.result["groups"][0]["sizes"][0]["reported_pps"]
        self.assertEqual(reported["0"], 100.0)

    def test_no_pktgen_session(self):
        self.assertEqual(len(self.pktgen_sessions), 0)
        self.assertEqual(len(self.dut_sessions), 1)
        # txonly cases have no tester view to record
        for size_result in self.result["groups"][0]["sizes"]:
            self.assertIsNone(size_result["tester"])

    def test_txpkts_and_start_stop_per_size(self):
        cmds = self.dut_sessions[0].commands
        self.assertEqual(cmds[0], "set fwd txonly")
        for size, txpkts in ((64, 60), (128, 124)):
            clear = cmds.index("clear port stats all")
            window = [cmds[i] for i in range(clear, clear + 4)]
            self.assertEqual(window, ["clear port stats all",
                                      "clear fwd stats all",
                                      "set txpkts %d" % txpkts, "start"])
            cmds = cmds[clear + 4:]
            # 5 settle shows then the 10 official samples
            self.assertEqual(cmds[:15], ["show port stats all"] * 15)
            self.assertEqual(cmds[15], "stop")
            cmds = cmds[16:]
            self.assertEqual(cmds[:2], ["show fwd stats all",
                                        "show port xstats all"])
            cmds = cmds[2:]
        self.assertEqual(cmds, ["quit"])

    def test_two_sizes_in_result(self):
        self.assertEqual([s["size"] for s in
                          self.result["groups"][0]["sizes"]], [64, 128])

    def test_summary_rows_carry_drop_counters(self):
        # xstats are keyed by int port; a str lookup here silently zeroes
        # the drop columns (real regression seen on the bench).
        summary = (self.out_dir / "summary.md").read_text(encoding="utf-8")
        # counter values only; the ratios live in the HTML report
        self.assertIn("| 100 | 200 | 0 | 400 |", summary)
        self.assertNotIn("0.0100%", summary)
        self.assertNotIn("0.0200%", summary)


class TestDualPortCase(RunCaseHarness):

    def test_both_pktgen_ports_configured(self):
        FakeCliSession.stats_ports = [0, 1]
        spec = CaseSpec(id="case6", fwd_mode="io", tx_side="tester", ports=2)
        result = self.run_case(spec, self.make_cfg())
        self.assertEqual(self.pktgen_sessions[0].commands, [
            "stop 0",
            "stop 1",
            "enable 0 range",
            "range 0 size start 64",
            "range 0 size min 64",
            "range 0 size max 64",
            "range 0 size increment 0",
            "set 0 size 64",
            "enable 1 range",
            "range 1 size start 64",
            "range 1 size min 64",
            "range 1 size max 64",
            "range 1 size increment 0",
            "set 1 size 64",
            "start 0",
            "start 1",
            "redisplay",
            "quit",
        ])
        self.assertEqual(result["groups"][0]["ports"], [0, 1])
        rate = result["groups"][0]["sizes"][0]["rate"]
        self.assertAlmostEqual(rate["0"]["rx_pps"], 100.0, places=6)
        self.assertAlmostEqual(rate["1"]["rx_pps"], 100.0, places=6)


class TestLuaSocketMode(RunCaseHarness):
    """tester.pktgen_lua_port set: launch stays on the pty session, all
    pktgen control and counter reads go over the TCP Lua REPL."""

    def setUp(self):
        FakeLuaClient.instances = []
        FakeLuaClient.values = {}
        patcher = mock.patch("common.runner.PktgenLuaClient", FakeLuaClient)
        patcher.start()
        self.addCleanup(patcher.stop)
        super(TestLuaSocketMode, self).setUp()
        self.gcfg.tester.pktgen_lua_port = 22022
        self.spec = CaseSpec(id="case1", fwd_mode="rxonly", tx_side="tester",
                             ports=1)

    def make_clock(self, step=10.0):
        state = {"k": 0}
        FakeLuaClient.tick_ref = lambda: state["k"]

        def clock():
            value = 100.0 + step * state["k"]
            state["k"] += 1
            return value
        return clock

    def prime_counters(self, opackets, ipackets):
        FakeLuaClient.values = {
            'pktgen.portStats(0, "port")[0].opackets': list(opackets),
            'pktgen.portStats(0, "port")[0].ipackets': list(ipackets),
        }

    def run_lua_case(self, sizes=(64,)):
        self.result = self.run_case(self.spec, self.make_cfg(sizes=sizes))
        return self.result

    def test_dispatch_creates_lua_client_pty_only_launches(self):
        self.prime_counters([1000] * 15, [200] * 15)
        self.run_lua_case()
        self.assertEqual(len(FakeLuaClient.instances), 1)
        lua = FakeLuaClient.instances[0]
        self.assertEqual((lua.host, lua.port), ("tester-ip", 22022))
        # the pty session carries every config line (the Lua socket
        # drops config commands on the lab build); the socket only reads
        self.assertEqual(len(self.pktgen_sessions), 1)
        self.assertEqual(self.pktgen_sessions[0].mode, "blind")
        self.assertIn("stop 0", self.pktgen_sessions[0].commands)
        self.assertIn("start 0", self.pktgen_sessions[0].commands)
        # no screen frame is scraped in this mode
        self.assertFalse((self.out_dir / "tester_screen.log").exists())
        # both transcripts land in session_tester.log, launch first
        log = (self.out_dir / "session_tester.log").read_text(
            encoding="utf-8")
        self.assertIn("lua session tester-ip:22022", log)
        self.assertLess(log.index("transcript of Pktgen:/>"),
                        log.index("lua session"))

    def test_lua_command_stream(self):
        self.prime_counters([1000] * 15 + [2000] * 15,
                            [200] * 15 + [400] * 15)
        self.run_lua_case(sizes=(64, 128))
        # config goes over the pty CLI: per size stop -> enable range ->
        # range fields -> set size -> start; the tx mempool only reseeds
        # on a start from the stopped state
        pty_expected = []
        for size in (64, 128):
            pty_expected += [
                "stop 0",
                "enable 0 range",
                "range 0 size start %d" % size,
                "range 0 size min %d" % size,
                "range 0 size max %d" % size,
                "range 0 size increment 0",
                "set 0 size %d" % size,
                "start 0",
            ]
        pty_expected.append("quit")
        self.assertEqual(self.pktgen_sessions[0].commands, pty_expected)
        # the socket only carries counter reads (one pair per DUT show)
        lua_expected = []
        for _size in (64, 128):
            for _ in range(SETTLE_SAMPLES + SAMPLE_COUNT):
                lua_expected += [
                    '=pktgen.portStats(0, "port")[0].opackets',
                    '=pktgen.portStats(0, "port")[0].ipackets',
                ]
        lua_expected.append("pktgen.quit()")
        self.assertEqual(FakeLuaClient.instances[0].commands, lua_expected)

    def test_tester_pps_from_sample_window_counter_deltas(self):
        # settle reads (5) then sample reads (10), one pair per DUT show
        self.prime_counters([1000, 1100, 1200, 1300, 1400]
                            + [5000 + 500 * k for k in range(10)],
                            [200, 260, 320, 380, 440]
                            + [600 + 100 * k for k in range(10)])
        self.run_lua_case()
        tester = self.result["groups"][0]["sizes"][0]["tester"]
        entry = tester["ports"]["0"]
        self.assertEqual(set(tester["ports"]), {"0"})
        self.assertEqual(set(entry), {"tx_pps", "rx_pps", "opackets",
                                      "ipackets"})
        # the pps window is the DUT sample window: samples[0] t=150,
        # samples[-1] t=240 (clock step 10.0, settle consumed 5 ticks)
        self.assertEqual(entry["opackets"], 9500)
        self.assertEqual(entry["ipackets"], 1500)
        self.assertAlmostEqual(entry["tx_pps"], (9500 - 5000) / 90.0,
                               places=6)
        self.assertAlmostEqual(entry["rx_pps"], (1500 - 600) / 90.0,
                               places=6)
        # every DUT sample carries its paired tester snapshot
        for sm in self.result["groups"][0]["sizes"][0]["samples"]:
            self.assertIn("tester", sm)
        for sm in self.result["groups"][0]["sizes"][0]["settle_samples"]:
            self.assertIn("tester", sm)
        # and the paired counters are visible in stats_samples.log
        log = (self.out_dir / "stats_samples.log").read_text(
            encoding="utf-8")
        self.assertIn("# tester p0 o=5000 i=600", log)

    def test_each_size_rates_use_their_own_sample_window(self):
        self.prime_counters([1000, 1100, 1200, 1300, 1400]
                            + [1500 + 100 * k for k in range(10)]
                            + [2000, 2050, 2100, 2150, 2200]
                            + [2400 + 100 * k for k in range(1, 11)],
                            [200] * 30)
        self.run_lua_case(sizes=(64, 128))
        testers = [s["tester"] for s in
                   self.result["groups"][0]["sizes"]]
        self.assertEqual([t["ports"]["0"]["opackets"] for t in testers],
                         [2400, 3400])
        # size 128 rates use its own sample window (t 150..240 again),
        # not size 64's; first size-128 sample is 2500, last is 3400
        self.assertAlmostEqual(
            testers[1]["ports"]["0"]["tx_pps"], (3400 - 2500) / 90.0,
            places=6)

    def test_dut_command_stream_unchanged(self):
        # the send() refactor must not disturb the DUT side of the flow
        self.prime_counters([1000] * 15, [200] * 15)
        self.run_lua_case()
        self.assertEqual(self.dut_sessions[0].commands, [
            "set fwd rxonly",
            "start",
            "clear port stats all",
            "clear fwd stats all",
        ] + ["show port stats all"] * 15 + [
            "show fwd stats all",
            "show port xstats all",
            "quit",
        ])


class TestCollectEnvironment(RunCaseHarness):
    """Run-level environment snapshot: once per run, not per case."""

    def test_writes_env_with_port_info_and_detailed_pci(self):
        out = self.out_dir / "environment.txt"
        collect_environment(self.gcfg, self.dut_ssh, out)
        text = out.read_text(encoding="utf-8")
        # show port info first, for every configured port
        self.assertLess(text.index("$ show port info 0"),
                        text.index("$ show port info 1"))
        self.assertIn("Driver name: xq210a_ibp", text)
        # then detailed lspci per configured address
        self.assertIn("$ sudo -n lspci -s 0000:05:00.0 -vvv", text)
        self.assertIn("$ sudo -n lspci -s 0000:06:00.0 -vvv", text)
        self.assertIn("02:00.0 Ethernet controller", text)
        # lspci went through the plain exec channel with sudo + fallback;
        # the session's pkill cleanup runs first (it belongs to quit)
        self.assertEqual(
            self.dut_ssh.execs[1:3],
            ["sudo -n lspci -s 0000:05:00.0 -vvv 2>/dev/null"
             " || lspci -s 0000:05:00.0 -vvv",
             "sudo -n lspci -s 0000:06:00.0 -vvv 2>/dev/null"
             " || lspci -s 0000:06:00.0 -vvv"])
        self.assertIn("pkill", self.dut_ssh.execs[0])
        # dedicated session queried both ports, then quit
        sess = self.dut_sessions[0]
        self.assertIn("show port info 0", sess.commands)
        self.assertIn("show port info 1", sess.commands)
        self.assertEqual(sess.commands[-1], "quit")

    def test_launch_attaches_all_configured_ports(self):
        collect_environment(self.gcfg, self.dut_ssh,
                            self.out_dir / "environment.txt")
        self.assertEqual(
            self.dut_sessions[0].launch_cmd,
            "dpdk-testpmd -a 0000:05:00.0 -a 0000:06:00.0 -- -i")


class TestMultipleArgGroups(RunCaseHarness):

    def test_groups_iterated_and_result_accumulates(self):
        spec = CaseSpec(id="case4", fwd_mode="rxonly", tx_side="tester",
                        ports=1)
        cfg = self.make_cfg(nargs=2)
        cfg.arg_groups[1].testpmd_args = "-i --txd=2048"
        result = self.run_case(spec, cfg)
        self.assertEqual(len(result["groups"]), 2)
        self.assertEqual(len(self.dut_sessions), 2)
        self.assertEqual(len(self.pktgen_sessions), 2)
        self.assertEqual(self.dut_sessions[1].launch_cmd,
                         "dpdk-testpmd -l 2-3 -n 4 -a 0000:05:00.0 "
                         "-- -i --txd=2048")

    def test_single_port_selection_from_global(self):
        # dut.single_port picks which pcie_addrs entry single-port cases get
        spec = CaseSpec(id="case2", fwd_mode="rxonly", tx_side="tester",
                        ports=1)
        self.gcfg.dut.single_port = 1
        self.run_case(spec, self.make_cfg())
        self.assertEqual(self.dut_sessions[0].launch_cmd,
                         "dpdk-testpmd -l 2-3 -n 4 -a 0000:06:00.0 -- -i")

    def test_result_json_accumulates_groups(self):
        spec = CaseSpec(id="case4", fwd_mode="rxonly", tx_side="tester",
                        ports=1)
        cfg = self.make_cfg(nargs=2)
        self.run_case(spec, cfg)
        import json
        saved = json.loads((self.out_dir / "result.json").read_text())
        self.assertEqual(len(saved["groups"]), 2)

    def test_testpmd_cmds_run_before_fwd_mode(self):
        spec = CaseSpec(id="case3", fwd_mode="io", tx_side="tester", ports=1)
        self.run_case(spec, self.make_cfg(cmds=("set nbcores 2",)))
        cmds = self.dut_sessions[0].commands
        self.assertEqual(cmds[0], "set nbcores 2")
        self.assertEqual(cmds[1], "set fwd io")


class TestValidationGate(RunCaseHarness):

    def test_eal_with_port_args_rejected_naming_case_and_group(self):
        # -a belongs to the framework (injected from dut.pcie_addrs);
        # a case yaml that still carries it is rejected up front.
        spec = CaseSpec(id="caseX", fwd_mode="io", tx_side="tester", ports=1)
        with self.assertRaises(ValueError) as ctx:
            self.run_case(spec, self.make_cfg(
                eal="-l 2-3 -n 4 -a 0000:05:00.0"))
        message = str(ctx.exception)
        self.assertIn("caseX", message)
        self.assertIn("group 0", message)
        self.assertIn("-a", message)

    def test_single_port_out_of_range_rejected_before_launch(self):
        spec = CaseSpec(id="caseY", fwd_mode="rxonly", tx_side="tester",
                        ports=1)
        self.gcfg.dut.single_port = 5
        with self.assertRaises(ValueError) as ctx:
            self.run_case(spec, self.make_cfg())
        self.assertIn("single_port", str(ctx.exception))
        self.assertEqual(FakeCliSession.instances, [])

    def test_dual_port_gets_both_addrs_in_order(self):
        spec = CaseSpec(id="caseZ", fwd_mode="io", tx_side="tester", ports=2)
        self.run_case(spec, self.make_cfg())
        self.assertEqual(
            self.dut_sessions[0].launch_cmd,
            "dpdk-testpmd -l 2-3 -n 4 -a 0000:05:00.0 -a 0000:06:00.0 "
            "-- -i")

    def test_tx_size_below_floor_raises_naming_case_and_size(self):
        spec = CaseSpec(id="caseY", fwd_mode="txonly", tx_side="dut", ports=1)
        with self.assertRaises(ValueError) as ctx:
            self.run_case(spec, self.make_cfg(sizes=(64, 40)))
        message = str(ctx.exception)
        self.assertIn("caseY", message)
        self.assertIn("40", message)

    def test_nothing_launched_after_gate_failure(self):
        spec = CaseSpec(id="caseY", fwd_mode="txonly", tx_side="dut", ports=1)
        with self.assertRaises(ValueError):
            self.run_case(spec, self.make_cfg(sizes=(40,)))
        self.assertEqual(FakeCliSession.instances, [])


if __name__ == "__main__":
    unittest.main()
