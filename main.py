#!/usr/bin/env python3
"""CLI entry point.

--list works without paramiko installed: only config-level modules are
imported eagerly; common.runner / common.ssh are imported inside the run
path.
"""
from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

from cases import register_all
from common.config import ConfigError, load_case, load_global
from common.registry import all_cases, get_case

CASES_DIR = Path("config/cases")


def _case_yaml(case_id: str) -> Path:
    return CASES_DIR / ("%s.yaml" % case_id)


def _load_case_cfg(case_id: str):
    path = _case_yaml(case_id)
    if not path.is_file():
        raise ConfigError("missing case config file: %s" % path)
    return load_case(str(path))


def cmd_list() -> int:
    for case_id in all_cases():
        try:
            description = _load_case_cfg(case_id).description
        except ConfigError as exc:
            description = "<config error: %s>" % exc
        print("%s: %s" % (case_id, description))
    return 0


def _generate_report(run_dir: Path) -> None:
    """Auto-render report.html for the run directory, best effort.

    Runs after the case loop (and even when a case failed midway, since
    result.json is written incrementally per arg group). A generation
    failure is a warning, never a failed run.
    """
    if not run_dir.is_dir():
        return
    try:
        from report_html import main as report_main
        out = run_dir / "report.html"
        if report_main([str(run_dir), "-o", str(out)]) == 0:
            print("report: %s" % out)
    except Exception as exc:
        print("WARN: html report generation failed: %s" % exc,
              file=sys.stderr)


def cmd_run(ids, result_root: str, config_path: str) -> int:
    valid = all_cases()
    pairs = [(i, "case" + i if i.isdigit() else i) for i in ids]
    unknown = [orig for orig, exp in pairs if exp not in valid]
    if unknown:
        print("ERROR: unknown case id(s): %s (valid ids: %s)"
              % (", ".join(unknown), ", ".join(valid)))
        return 1
    expanded = [exp for _, exp in pairs]
    selected = valid if not expanded else [i for i in valid if i in expanded]

    try:
        gcfg = load_global(config_path)
    except ConfigError as exc:
        print("ERROR: %s" % exc)
        return 1

    try:
        from common.runner import collect_environment, run_case
        from common.ssh import SshClient, SshError
    except ImportError as exc:
        print("ERROR: missing dependency: %s "
              "(run: pip install -r requirements.txt)" % exc)
        return 1

    dut = SshClient(gcfg.dut.ip, gcfg.dut.username, gcfg.dut.password)
    tester = SshClient(gcfg.tester.ip, gcfg.tester.username,
                       gcfg.tester.password)
    # one timestamped directory per invocation; cases live beside each other
    run_dir = Path(result_root) / time.strftime("%Y%m%d-%H%M%S")
    statuses = []
    exit_code = 0
    try:
        try:
            print("connecting to DUT %s@%s ..." % (gcfg.dut.username,
                                                   gcfg.dut.ip))
            dut.connect()
        except SshError as exc:
            print("ERROR: cannot connect to DUT: %s" % exc)
            return 1
        try:
            print("connecting to tester %s@%s ..." % (gcfg.tester.username,
                                                      gcfg.tester.ip))
            tester.connect()
        except SshError as exc:
            print("ERROR: cannot connect to tester: %s" % exc)
            return 1

        run_dir.mkdir(parents=True, exist_ok=True)
        env_path = run_dir / "environment.txt"
        print("[env] collecting environment info -> %s" % env_path)
        collect_environment(gcfg, dut, env_path)
        for case_id in selected:
            spec = get_case(case_id)
            try:
                cfg = _load_case_cfg(case_id)
                out_dir = run_dir / case_id
                out_dir.mkdir(parents=True, exist_ok=True)
                run_case(spec, cfg, gcfg, dut, tester, out_dir)
            except Exception as exc:
                print("ERROR: case %s failed: %s" % (case_id, exc),
                      file=sys.stderr)
                statuses.append((case_id, "FAILED: %s" % exc))
                exit_code = 1
                break
            statuses.append((case_id, "OK"))
            print("[%s] PASSED, results in %s" % (case_id, out_dir))
    except KeyboardInterrupt:
        print("")
        print("==== 已中断 (Ctrl+C)：已完成尺寸的数据已落盘 ====")
        exit_code = 130
    finally:
        dut.close()
        tester.close()
        _generate_report(run_dir)

    print("")
    print("==== run summary ====")
    print("results: %s" % run_dir.resolve())
    for case_id, status in statuses:
        print("  %s: %s" % (case_id, status))
    if not statuses:
        print("  (no case ran)")
    return exit_code


def main(argv=None) -> int:
    register_all()
    parser = argparse.ArgumentParser(
        description="dpdk-testpmd NIC performance test framework")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--list", action="store_true",
                       help="list all supported cases")
    group.add_argument("--run", nargs="*", metavar="ID",
                       help="run cases by id (no id = all cases)")
    parser.add_argument("--result", default="result", metavar="PATH",
                        help="result output root (default: ./result); "
                             "results go to <root>/<timestamp>/<case>/")
    parser.add_argument("--config", default="config/global.yaml",
                        metavar="PATH", help="global config file path")
    args = parser.parse_args(argv)

    if args.list:
        return cmd_list()
    if args.run is None:
        parser.print_help()
        return 2
    return cmd_run(args.run, args.result, args.config)


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    sys.exit(main())
