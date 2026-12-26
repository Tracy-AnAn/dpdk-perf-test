"""Rebuild caseN/result.json from stats_samples.log after an aborted run.

run_case writes result.json incrementally per packet size, but a run
killed before the first size completes leaves only stats_samples.log.
This tool parses that log (DUT show blocks + paired tester counter
lines) back into the result.json shape report_html.py consumes.

Usage: python3 tools/recover_result.py <run_dir> [--force]
Processes every case*/stats_samples.log under run_dir that has no
result.json yet (or all with --force). fwd/xstats data is not present
in the log, so those fields are left empty and the report shows their
columns as absent.
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from common.parser import parse_port_stats
from common.runner import _lua_tester_rates, _rates

MARKER_RE = re.compile(
    r"^# (?P<kind>settle )?case=(?P<case>\S+) group=(?P<group>\d+)/\d+ "
    r"size=(?P<size>\d+)(?: settle=| sample=)(?P<idx>\d+/\d+) t=(?P<t>[-\d.]+)")
TESTER_RE = re.compile(
    r"^# tester (?P<body>.*)$")


def _parse_tester(body: str):
    """'# tester p0 o=5000 i=600' -> tester dict, None without pairs."""
    pairs = re.findall(r"p(\S+) o=(\S+) i=(\S+)", body)
    if not pairs:
        return None
    ports = {}
    for pid, op, ip in pairs:
        ports[pid] = {"opackets": int(op) if op.isdigit() else None,
                      "ipackets": int(ip) if ip.isdigit() else None}
    return {"ports": ports}


def recover_case(case_dir: Path) -> bool:
    log_file = case_dir / "stats_samples.log"
    out_file = case_dir / "result.json"
    if out_file.is_file():
        print("  %s: result.json already present, skip" % case_dir.name)
        return False
    if not log_file.is_file():
        return False

    groups: dict = {}
    current = None
    for raw in log_file.read_text(encoding="utf-8", errors="replace").splitlines():
        m = MARKER_RE.match(raw)
        if m:
            key = (int(m.group("group")), int(m.group("size")))
            current = groups.setdefault(key, {
                "case": m.group("case"), "group": key[0], "size": key[1],
                "settle": [], "samples": []})
            entry = {"t": float(m.group("t")), "ports": {}}
            current["settle" if m.group("kind") else "samples"].append(entry)
            continue
        if current is None:
            continue
        tm = TESTER_RE.match(raw)
        if tm:
            current[-1]["tester"] = _parse_tester(tm.group("body"))
            continue
        stats = parse_port_stats(raw + "\n")
        if stats:
            current[-1]["ports"].update({
                str(p): v for p, v in stats.items()})

    cases = sorted({g["case"] for g in groups.values()})
    case_id = cases[0] if cases else case_dir.name
    sizes = []
    for (gidx, size) in sorted(groups):
        g = groups[(gidx, size)]
        ports = sorted({int(p) for s in (g["settle"] + g["samples"])
                        for p in s["ports"]}, key=int)
        if len(g["samples"]) < 2 or not ports:
            print("  %s: size %d has <2 samples, skipped"
                  % (case_dir.name, size))
            continue
        tester = None
        if all(s.get("tester") for s in g["samples"]):
            tester = _lua_tester_rates(g["samples"][0], g["samples"][-1],
                                       ports)
        sizes.append({
            "size": size,
            "settle_samples": g["settle"],
            "samples": g["samples"],
            "rate": _rates(g["samples"], ports, size),
            "reported_pps": {},
            "tester": tester,
            "fwd_stats": {},
            "xstats": {},
        })
    if not sizes:
        return False
    payload = {
        "case": case_id,
        "description": "(从 stats_samples.log 恢复的中断数据)",
        "groups": [{"eal_args": "", "testpmd_args": "", "ports": [],
                    "sizes": sizes}],
    }
    with open(out_file, "w", encoding="utf-8") as fh:
        import json
        json.dump(payload, fh, indent=2, ensure_ascii=False)
    print("  %s: recovered %d sizes -> result.json"
          % (case_dir.name, len(sizes)))
    return True


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(
        description="rebuild result.json from stats_samples.log")
    ap.add_argument("run_dir")
    ap.add_argument("--force", action="store_true",
                    help="overwrite an existing result.json")
    args = ap.parse_args(argv)
    run_dir = Path(args.run_dir)
    did = False
    for case_dir in sorted(run_dir.glob("case*")):
        if not args.force and (case_dir / "result.json").is_file():
            print("  %s: result.json exists, skip" % case_dir.name)
            continue
        if (case_dir / "stats_samples.log").is_file():
            if recover_case(case_dir):
                did = True
    return 0 if did or True else 1


if __name__ == "__main__":
    main(sys.argv[1:])
