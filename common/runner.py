"""Case orchestration: drive testpmd on the DUT and pktgen on the tester,
sample counters, compute rates, write result artifacts.

run_case is the single entry point used by main.py and by the tests (which
inject a fake clock/sleep and stub CliSession).
"""
from __future__ import annotations

import datetime
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from common.cli_session import CliSession
from common.config import CaseConfig, GlobalConfig
from common.lua_client import PktgenLuaClient
from common.parser import parse_port_stats, parse_fwd_stats, parse_xstats
from common.pktgen_screen import parse_main_page
from common.ports import eal_with_ports, mentions_ports, select_ports
from common.registry import CaseSpec
from common.results import DROP_COUNTERS, ResultWriter, line_rate_pct

SAMPLE_COUNT = 10
SETTLE_SEC = 30.0     # warm-up window before the official sampling
SETTLE_SAMPLES = 5    # observational shows spread across the settle window
TESTPMD_PROMPT = "testpmd> "
# pktgen 24.10 uses the lib/cli prompt (it draws a stats page and then the
# CLI line); the framework drives it blind against this gate.
PKTGEN_PROMPT = "Pktgen:/>"
# testpmd "set txpkts" lengths exclude the 4B Ethernet CRC, while
# packet_sizes are on-wire frame lengths including it (see README).
CRC_LEN = 4
TX_SIZE_FLOOR = 42 + CRC_LEN  # smallest txonly frame: 42B headers + CRC


def _counter_delta(first: Dict[str, Any], last: Dict[str, Any],
                   key: str) -> Optional[int]:
    if key not in first or key not in last:
        return None
    return last[key] - first[key]


def _snapshot(stats: Dict[int, dict]) -> Dict[str, dict]:
    return {str(port): stats[port] for port in stats}


def _rates(samples: List[Dict[str, Any]], ports: List[int],
           size: int) -> Dict[str, Dict[str, float]]:
    """rx/tx pps+Mbit/s from first-vs-last sample counter deltas.

    Both directions are computed for every port, each with its own line
    rate percent. Divide-by-zero and non-monotonic counters yield 0.0.
    """
    first = samples[0]
    last = samples[-1]
    dt = last["t"] - first["t"]

    def _deltas(fstats: Dict[str, Any], lstats: Dict[str, Any],
                pkt_key: str, byte_key: str) -> tuple:
        pps = mbps = 0.0
        if dt > 0:
            d_pkts = _counter_delta(fstats, lstats, pkt_key)
            if d_pkts is not None and d_pkts >= 0:
                pps = d_pkts / dt
            d_bytes = _counter_delta(fstats, lstats, byte_key)
            if d_bytes is not None and d_bytes >= 0:
                mbps = d_bytes * 8 / dt / 1e6
        return pps, mbps

    rates: Dict[str, Dict[str, float]] = {}
    for port in ports:
        key = str(port)
        fstats = first["ports"].get(key, {})
        lstats = last["ports"].get(key, {})
        rx_pps, rx_mbps = _deltas(fstats, lstats, "rx_packets", "rx_bytes")
        tx_pps, tx_mbps = _deltas(fstats, lstats, "tx_packets", "tx_bytes")
        rates[key] = {
            "rx_pps": rx_pps, "rx_mbps": rx_mbps,
            "tx_pps": tx_pps, "tx_mbps": tx_mbps,
            "rx_line_rate_pct": line_rate_pct(rx_pps, size),
            "tx_line_rate_pct": line_rate_pct(tx_pps, size),
        }
    return rates


def _port_stats_expr(port: int, field: str) -> str:
    """Lua expression for one cumulative pktgen port counter.

    pktgen.portStats(p, "rate")[p].opackets/ipackets are rte_eth_stats
    totals (the "rate" aliases are the same accumulated values).
    """
    return 'pktgen.portStats(%d, "rate")[%d].%s' % (port, port, field)


def _lua_rate(first: Optional[int], last: Optional[int],
              dt: float) -> Optional[float]:
    """pps from a cumulative-counter delta over the read window.

    Unreadable counters yield None (the report shows "-"); a zero window
    or non-monotonic counters yield 0.0, mirroring _rates.
    """
    if first is None or last is None:
        return None
    delta = last - first
    if dt <= 0 or delta < 0:
        return 0.0
    return delta / dt


def _tester_log_line(entry: Dict[str, Any]) -> str:
    """One stats_samples.log line with the paired tester counter snapshot.

    Empty when the entry carries no tester snapshot (CLI blind mode)."""
    tester = entry.get("tester")
    if not tester:
        return ""
    parts = ["p%s o=%s i=%s" % (pid, v.get("opackets"), v.get("ipackets"))
             for pid, v in tester.get("ports", {}).items()]
    return "# tester %s\n" % " | ".join(parts)


def _lua_tester_counters(pktgen_lua: PktgenLuaClient,
                         ports: List[int]) -> Dict[str, Dict[str, int]]:
    """One cumulative-counter snapshot of pktgen's own ports over the REPL."""
    ports_out: Dict[str, Dict[str, int]] = {}
    for port in ports:
        ports_out[str(port)] = {
            "opackets": pktgen_lua.read_int(
                _port_stats_expr(port, "opackets")),
            "ipackets": pktgen_lua.read_int(
                _port_stats_expr(port, "ipackets")),
        }
    return {"ports": ports_out}


def _lua_tester_rates(first: Dict[str, Any], last: Dict[str, Any],
                      ports: List[int]) -> Dict[str, Any]:
    """tester pps from the first-vs-last per-sample counter snapshots.

    The window is the samples list's [t0, tN], exactly the window the
    DUT-side rates use, so tester and DUT numbers stay comparable.

    Field note: the CLI/redisplay path (parse_main_page) fills rx_pps/
    tx_pps/rx_pkts/tx_pkts/rx_mbps/tx_mbps per port, while this path
    fills tx_pps/rx_pps/opackets/ipackets. Downstream (report_html's
    tester column) only reads tx_pps, which both modes provide.
    """
    dt = last["t"] - first["t"]
    ports_out: Dict[str, Any] = {}
    for port in ports:
        key = str(port)
        f = first["tester"]["ports"].get(key, {})
        l = last["tester"]["ports"].get(key, {})
        ports_out[key] = {
            "tx_pps": _lua_rate(f.get("opackets"), l.get("opackets"), dt),
            "rx_pps": _lua_rate(f.get("ipackets"), l.get("ipackets"), dt),
            "opackets": l.get("opackets"),
            "ipackets": l.get("ipackets"),
        }
    return {"ports": ports_out}


def _reported_pps(samples: List[Dict[str, Any]], ports: List[int],
                  tx_side: str) -> Dict[str, Optional[float]]:
    last = samples[-1]["ports"]
    key = "tx_pps_reported" if tx_side == "dut" else "rx_pps_reported"
    out: Dict[str, Optional[float]] = {}
    for port in ports:
        value = last.get(str(port), {}).get(key)
        out[str(port)] = float(value) if value is not None else None
    return out


def collect_environment(gcfg: GlobalConfig, dut_ssh: Any,
                        out_path: Path) -> None:
    """One environment snapshot per run, written to the run directory.

    Version info (`show port info`) needs a testpmd console, so a short
    dedicated session is launched with every configured port attached —
    independent of whichever case runs first. PCI detail comes from
    `lspci -s <addr> -vvv` per configured address via plain exec.
    """
    addrs = gcfg.dut.pcie_addrs
    ports = list(range(len(addrs)))
    parts = ["# environment collected %s"
             % datetime.datetime.now().isoformat(timespec="seconds")]
    testpmd_bin = gcfg.dut.testpmd_path or "dpdk-testpmd"
    launch = " ".join(part for part in
                      (testpmd_bin,
                       " ".join("-a %s" % a for a in addrs),
                       "--", "-i")
                      if part)
    sess = CliSession(dut_ssh, launch, TESTPMD_PROMPT)
    try:
        sess.start()
        for port in ports:
            parts.append("")
            parts.append("$ show port info %d" % port)
            parts.append(sess.cmd("show port info %d" % port).strip())
    finally:
        sess.quit()
        try:
            dut_ssh.exec("sudo -n pkill -x dpdk-testpmd; true", timeout=10)
        except Exception:
            pass
    for addr in addrs:
        parts.append("")
        # -vvv Capabilities need root; fall back to plain lspci (same
        # output minus Capabilities) when no NOPASSWD is configured
        cmd = ("sudo -n lspci -s %s -vvv 2>/dev/null"
               " || lspci -s %s -vvv" % (addr, addr))
        parts.append("$ %s" % cmd)
        parts.append(dut_ssh.exec(cmd, timeout=60).strip())
    Path(out_path).write_text("\n".join(parts) + "\n", encoding="utf-8")


def _validate(spec: CaseSpec, cfg: CaseConfig,
              gcfg: GlobalConfig) -> List[Tuple[str, List[int]]]:
    """Reject configs this case cannot run, before any session is launched.

    Case eal_args must not carry their own -a/-w port args: the ports are
    injected from dut.pcie_addrs (single-port cases take dut.single_port,
    dual-port cases take both in order). Raises ValueError naming the
    case id and the offending arg group or packet size. Returns each arg
    group's (effective eal_args, pcie_addrs indices).
    """
    ports = select_ports(spec.ports, gcfg.dut.pcie_addrs,
                         gcfg.dut.single_port)
    groups: List[Tuple[str, List[int]]] = []
    for idx, group in enumerate(cfg.arg_groups):
        eal = group.eal_args.strip()
        if eal.endswith("--"):
            eal = eal[:-2].rstrip()
        if mentions_ports(eal):
            raise ValueError(
                "case %s arg group %d: eal_args must not contain -a/-w "
                "port args; ports are injected from dut.pcie_addrs"
                % (spec.id, idx))
        groups.append((eal_with_ports(eal, ports, gcfg.dut.pcie_addrs),
                       ports))
    if spec.tx_side == "dut":
        for size in cfg.packet_sizes:
            if size < TX_SIZE_FLOOR:
                raise ValueError(
                    "case %s: packet size %d is below the %d-byte txonly "
                    "floor (42B headers + 4B CRC)" % (spec.id, size,
                                                      TX_SIZE_FLOOR))
    return groups


def run_case(spec: CaseSpec, cfg: CaseConfig, gcfg: GlobalConfig,
             dut_ssh: Any, tester_ssh: Any, out_dir: Path,
             clock: Callable[[], float] = time.monotonic,
             sleep: Callable[[float], None] = time.sleep) -> Dict[str, Any]:
    """Run one case and write artifacts into out_dir. Returns the result dict.

    Raises ValueError from _validate (case eal_args carrying -a/-w, tx
    floor). Transport errors propagate as SshError after session cleanup.
    """
    out_dir = Path(out_dir)
    writer = ResultWriter(out_dir)

    group_ports = _validate(spec, cfg, gcfg)

    result: Dict[str, Any] = {
        "case": spec.id,
        "description": cfg.description,
        "started": datetime.datetime.now().isoformat(),
        "groups": [],
    }
    summary_rows: List[Dict[str, Any]] = []
    dut_transcripts: List[str] = []
    tester_transcripts: List[str] = []
    interval = cfg.duration_sec / SAMPLE_COUNT
    testpmd_bin = gcfg.dut.testpmd_path or "dpdk-testpmd"

    for gi, group in enumerate(cfg.arg_groups):
        # ports and the -a args are injected from dut.pcie_addrs by
        # _validate; group.eal_args never carries them.
        launch_eal, ports = group_ports[gi]
        # EAL's getopt rejects unknown options, so testpmd app args must
        # follow the "--" separator.
        launch = " ".join(part for part in
                          (testpmd_bin, launch_eal, "--", group.testpmd_args)
                          if part)
        print("[%s] group %d/%d: %s" % (spec.id, gi + 1,
                                       len(cfg.arg_groups), launch))
        dut_sess = CliSession(dut_ssh, launch, TESTPMD_PROMPT)
        pktgen_sess = None
        pktgen_lua = None
        if spec.tx_side == "tester":
            # pktgen needs a pty but must own it directly (an interactive
            # shell in between swallows input), and its full-screen CLI has
            # no line prompt protocol, so commands go out blind.
            pktgen_sess = CliSession(tester_ssh, gcfg.tester.pktgen_cmd,
                                     PKTGEN_PROMPT, mode="blind")
            if gcfg.tester.pktgen_lua_port:
                # socket+Lua mode: the pty session above still carries the
                # launch (pktgen aborts without a tty, and the per-group
                # pkill below kills it, so it relaunches every group);
                # commands and counter reads then go over the TCP REPL.
                pktgen_lua = PktgenLuaClient(gcfg.tester.ip,
                                             gcfg.tester.pktgen_lua_port)
        group_result: Dict[str, Any] = {
            "eal_args": group.eal_args,
            "testpmd_args": group.testpmd_args,
            "ports": ports,
            "sizes": [],
        }
        try:
            dut_sess.start()
            for line in group.testpmd_cmds:
                dut_sess.cmd(line)
            dut_sess.cmd("set fwd %s" % spec.fwd_mode)
            if spec.tx_side == "tester":
                # rxonly/io must forward while the tester sends; testpmd
                # starts stopped. txonly cases start/stop per size below.
                dut_sess.cmd("start")
            if pktgen_sess is not None:
                pktgen_sess.start()
                if pktgen_lua is not None:
                    # socket+Lua setup mirrors the lab-verified console
                    # recipe (enable range, nothing else). Do NOT send
                    # pktgen.stop()/set('cycles', 0) here and do NOT send
                    # pktgen.screen("off"): on this txonly fork
                    # screen("off") stops TX traffic entirely, and both
                    # stop and cycles 0 diverge from the recipe the lab
                    # confirmed freeze-free. tx_cycles is derived from
                    # burst x cycles-per-burst at startup; the default
                    # pacing is already line rate.
                    pktgen_lua.start()
                    for port in ports:
                        pktgen_lua.cmd("pktgen.set_range(%d, 'on')" % port)
                else:
                    # defensive: make sure every used port starts stopped
                    for port in ports:
                        pktgen_sess.cmd("stop %d" % port)

            for size in cfg.packet_sizes:
                size_result = _run_one_size(
                    spec, dut_sess, pktgen_sess, pktgen_lua, ports, size,
                    interval, writer, gi, len(cfg.arg_groups), clock, sleep,
                    first_size=not group_result["sizes"])
                group_result["sizes"].append(size_result)
                # incremental flush: a Ctrl+C mid-run keeps every
                # completed size on disk for the report
                writer.write_json(result, "result.json")
                rate = size_result["rate"]
                for port in ports:
                    key = str(port)
                    # xstats is keyed by the raw int port index (parser
                    # output); rate uses the string form.
                    xs = size_result["xstats"].get(port, {})
                    row = {
                        "group": gi + 1, "size": size, "port": port,
                        "rx_pps": rate[key]["rx_pps"],
                        "rx_mbps": rate[key]["rx_mbps"],
                        "tx_pps": rate[key]["tx_pps"],
                        "tx_mbps": rate[key]["tx_mbps"],
                        "rx_line_rate_pct": rate[key]["rx_line_rate_pct"],
                        "tx_line_rate_pct": rate[key]["tx_line_rate_pct"],
                    }
                    for xkey, row_key, _short in DROP_COUNTERS:
                        row[row_key] = xs.get(xkey, 0) or 0
                    summary_rows.append(row)
        finally:
            if pktgen_lua is not None:
                # graceful exit via the REPL (pktgen.quit()); the pty
                # session below only carried the launch in this mode
                pktgen_lua.quit()
                lua_transcript = pktgen_lua.transcript()
            else:
                lua_transcript = None
            if pktgen_sess is not None:
                pktgen_sess.quit()
                tester_transcripts.append(pktgen_sess.transcript())
            if lua_transcript is not None:
                tester_transcripts.append(lua_transcript)
            dut_sess.quit()
            dut_transcripts.append(dut_sess.transcript())
            # Best effort: a quit racing console output can leave the app
            # alive and holding the NIC ports, which blocks every later
            # run. sudo -n reaches root-owned processes when testpmd runs
            # under sudo; "; true" absorbs pkill's exit 1 when nothing
            # matched and sudo's failure when no NOPASSWD is configured.
            for ssh, proc in ((tester_ssh, "pktgen"),
                              (dut_ssh, "dpdk-testpmd")):
                try:
                    ssh.exec("sudo -n pkill -x %s; true" % proc, timeout=10)
                except Exception:
                    pass

        result["groups"].append(group_result)
        writer.write_json(result, "result.json")
        writer.write_text("\n".join(dut_transcripts), "session_dut.log")
        writer.write_text("\n".join(tester_transcripts), "session_tester.log")
        writer.write_summary(spec.id, cfg.description, summary_rows,
                             out_dir / "summary.md")
    return result


def _run_one_size(spec: CaseSpec, dut_sess: Any, pktgen_sess: Any,
                  pktgen_lua: Optional[PktgenLuaClient],
                  ports: List[int], size: int, interval: float,
                  writer: ResultWriter, gi: int,
                  n_groups: int, clock: Callable[[], float],
                  sleep: Callable[[float], None],
                  first_size: bool = False) -> Dict[str, Any]:
    """One (group, packet size) iteration: configure, sample.

    pktgen control lines go to the TCP Lua REPL when pktgen_lua is set,
    otherwise out blind over the pty (identical ordering either way).
    On the txonly fork a stop/start cycle collapses TX to ~1% (measured
    on the lab tester), so sizes switch by live range reconfig while
    traffic keeps running; the first size starts the ports once and
    nothing ever stops them until the group teardown.
    """
    if spec.tx_side == "dut":
        dut_sess.cmd("clear port stats all")
        dut_sess.cmd("clear fwd stats all")
        dut_sess.cmd("set txpkts %d" % (size - CRC_LEN))
        dut_sess.cmd("start")
    else:
        def send(lua_line: str, cli_line: str) -> None:
            if pktgen_lua is not None:
                pktgen_lua.cmd(lua_line)
            else:
                pktgen_sess.cmd(cli_line)

        # (Lua line, CLI line) pairs keep the two modes one-to-one
        for port in ports:
            send("pktgen.range.pkt_size(%d, 'start', %d)" % (port, size),
                 "range %d size start %d" % (port, size))
            send("pktgen.range.pkt_size(%d, 'min', %d)" % (port, size),
                 "range %d size min %d" % (port, size))
            send("pktgen.range.pkt_size(%d, 'max', %d)" % (port, size),
                 "range %d size max %d" % (port, size))
            send("pktgen.range.pkt_size(%d, 'inc', 0)" % port,
                 "range %d size increment 0" % port)
            send("pktgen.set(%d, 'size', %d)" % (port, size),
                 "set %d size %d" % (port, size))
            send("pktgen.set_range(%d, 'on')" % port,
                 "enable %d range" % port)
        dut_sess.cmd("clear port stats all")
        dut_sess.cmd("clear fwd stats all")
        if first_size:
            # one start per port, after the first size is configured;
            # pktgen has no auto-send at launch (measured)
            for port in ports:
                send("pktgen.start(%d)" % port, "start %d" % port)

    def _read_tester_counters(entry: Dict[str, Any]) -> None:
        """Pair one pktgen counter snapshot with a DUT show point.

        Stamp the entry with the snapshot values; the final tester pps is
        first-vs-last of these entries, so the window matches the DUT
        sample window exactly. CLI mode has no REPL and keeps its single
        end-of-window screen snapshot instead.
        """
        if pktgen_lua is not None:
            entry["tester"] = _lua_tester_counters(pktgen_lua, ports)

    # -- settle phase: let the engine reach steady state before the
    # official sampling. The settle shows are observational only and are
    # kept in settle_samples so the ramp-up stays visible.
    settle_samples: List[Dict[str, Any]] = []
    for k in range(SETTLE_SAMPLES):
        print("[%s] group %d/%d size=%d settle %d/%d"
              % (spec.id, gi + 1, n_groups, size, k + 1, SETTLE_SAMPLES))
        t = clock()
        out = dut_sess.cmd("show port stats all")
        stats = parse_port_stats(out)
        entry = {"t": t, "ports": _snapshot(stats)}
        _read_tester_counters(entry)
        settle_samples.append(entry)
        writer.append_text(
            "# settle case=%s group=%d/%d size=%d settle=%d/%d t=%.3f\n%s\n%s"
            % (spec.id, gi + 1, n_groups, size, k + 1, SETTLE_SAMPLES, t,
               out, _tester_log_line(entry)),
            "stats_samples.log")
        if k < SETTLE_SAMPLES - 1:
            sleep(SETTLE_SEC / SETTLE_SAMPLES)

    samples: List[Dict[str, Any]] = []
    for k in range(SAMPLE_COUNT):
        print("[%s] group %d/%d size=%d sample %d/%d"
              % (spec.id, gi + 1, n_groups, size, k + 1, SAMPLE_COUNT))
        t = clock()
        out = dut_sess.cmd("show port stats all")
        stats = parse_port_stats(out)
        entry = {
            "t": t,
            "ports": _snapshot(stats),
        }
        _read_tester_counters(entry)
        samples.append(entry)
        writer.append_text(
            "# case=%s group=%d/%d size=%d sample=%d/%d t=%.3f\n%s\n%s"
            % (spec.id, gi + 1, n_groups, size, k + 1, SAMPLE_COUNT, t, out,
               _tester_log_line(entry)),
            "stats_samples.log")
        if k < SAMPLE_COUNT - 1:
            sleep(interval)

    tester_stats: Optional[Dict[str, Any]] = None
    if spec.tx_side == "dut":
        dut_sess.cmd("stop")
    else:
        if pktgen_lua is not None:
            # tester pps over the same window as the DUT-side rates
            tester_stats = _lua_tester_rates(samples[0], samples[-1], ports)
        else:
            # snapshot the tester's own view while traffic still runs:
            # force one clean repaint and read the painted Main Page
            # (per-port pps/pkts) so the offered load is recorded beside
            # the DUT numbers
            frame = pktgen_sess.cmd_read("redisplay", delay=1.0)
            tester_stats = parse_main_page(frame)
        # no stop here: a stop/start cycle collapses TX on the txonly
        # fork; the ports keep sending until the group teardown

    fwd_stats = parse_fwd_stats(dut_sess.cmd("show fwd stats all"))
    xstats = parse_xstats(dut_sess.cmd("show port xstats all"))
    return {
        "size": size,
        "settle_samples": settle_samples,
        "samples": samples,
        "rate": _rates(samples, ports, size),
        "reported_pps": _reported_pps(samples, ports, spec.tx_side),
        "tester": tester_stats,
        "fwd_stats": fwd_stats,
        "xstats": xstats,
    }
