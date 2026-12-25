#!/usr/bin/env python3
"""Render one run's results as a self-contained HTML report.

Usage:
    python3 report_html.py result/20261223-184549 [-o report.html]

Reads <run_dir>/caseN/result.json for every case directory and writes a
single-file HTML report (inline SVG charts, no external dependencies):
  1. throughput small multiples - line rate % per case, one line per port
  2. drop-counter small multiples - rx_dma_missed_pkt / pwc_rmac_full_drop /
     pwc_rmac_half_drop per case (grouped bars)
  3. full data tables (throughput + drop counters with per-packet ratios)
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict, List

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common.results import DROP_COUNTERS, RATIO_COUNTERS, rx_pkts_nic  \
    # noqa: E402

CASE_TITLES = {
    "case1": "case1 单口rxonly",
    "case2": "case2 单口txonly",
    "case3": "case3 单口io",
    "case4": "case4 双口rxonly",
    "case5": "case5 双口txonly",
    "case6": "case6 双口io",
}

# reference palette (dataviz skill palette.md, light mode); slots 1-4
# validated for adjacent-pair charts (grouped bars, lines)
SERIES_COLORS = ["#257de0", "#f47230", "#00b894", "#f2a600"]
INK = "#191919"
INK2 = "#666666"
GRID = "#e7e7e7"
BASELINE = "#c2c2c2"
SURFACE = "#ffffff"


def fmt_compact(value: float) -> str:
    value = float(value)
    if value == 0:
        return "0"
    for div, unit in ((1e9, "G"), (1e6, "M"), (1e3, "K")):
        if abs(value) >= div:
            text = "%.1f" % (value / div)
            return text.rstrip("0").rstrip(".") + unit
    if value == int(value):
        return str(int(value))
    return "%.2f" % value


def collect(run_dirs: List[Path]) -> List[Dict[str, Any]]:
    """Read caseN/result.json under every run dir into flat case rows.

    Later dirs win when the same case id appears more than once, so a
    partially-rerun batch can be merged with its original run.
    """
    merged: Dict[str, Dict[str, Any]] = {}
    for run_dir in run_dirs:
        for case_dir in sorted(Path(run_dir).glob("case*")):
            result_file = case_dir / "result.json"
            if not result_file.is_file():
                continue
            with open(result_file, "r", encoding="utf-8") as fh:
                data = json.load(fh)
            case_id = data.get("case", case_dir.name)
            sizes = []
            for gi, group in enumerate(data.get("groups", [])):
                ports = [str(p) for p in group.get("ports", [])]
                for size_entry in group.get("sizes", []):
                    sizes.append({
                        "gidx": gi,
                        "group": group,
                        "size": size_entry["size"],
                        "ports": ports,
                        "rate": size_entry.get("rate", {}),
                        "reported": size_entry.get("reported_pps", {}),
                        "tester": size_entry.get("tester") or {},
                        "xstats": size_entry.get("xstats", {}),
                        "samples": size_entry.get("samples", []),
                    })
            merged[case_id] = {
                "id": case_id,
                "title": CASE_TITLES.get(case_id, case_id),
                "description": data.get("description", ""),
                "sizes": sizes,
            }
    return [merged[k] for k in sorted(merged)]


def group_label(group: Dict[str, Any], gidx: int) -> str:
    """Compact variant label for an arg group: its testpmd_args."""
    args = (group.get("testpmd_args") or "").strip()
    if args.startswith("-i"):
        args = args[2:].strip()
    return args or "组%d" % (gidx + 1)


def case_views(case: Dict[str, Any]) -> List[tuple]:
    """One (title, sizes) view per arg group.

    Single-group cases keep the plain case title (the common shape).
    Multi-group cases label each view with its testpmd_args so variants
    like --rxq=1 vs --rxq=8 get their own panel instead of plotting
    duplicate points onto one size axis.
    """
    by_gidx: Dict[int, List[Dict[str, Any]]] = {}
    order: List[int] = []
    for row in case["sizes"]:
        gidx = row["gidx"]
        if gidx not in by_gidx:
            by_gidx[gidx] = []
            order.append(gidx)
        by_gidx[gidx].append(row)
    if len(order) == 1:
        return [(case["title"], case["sizes"], case["id"])]
    return [("%s · %s" % (case["title"],
                          group_label(by_gidx[g][0]["group"], g)),
             by_gidx[g], case["id"]) for g in order]


def esc(text: Any) -> str:
    return (str(text).replace("&", "&amp;").replace("<", "&lt;")
            .replace(">", "&gt;").replace('"', "&quot;"))


def loaded_direction(sizes: List[Dict[str, Any]],
                     case_id: str = None) -> str:
    """'tx' when tx carries the larger pps across the view, else 'rx'.

    Drives which column keeps a legacy (pre dual-rate) line_rate_pct.
    Legacy rows carry no split rates at all, so when both sides read 0
    the case id hints the direction (case2/case5 are txonly).
    """
    best_rx = best_tx = 0.0
    for row in sizes:
        for rate in row["rate"].values():
            best_rx = max(best_rx, rate.get("rx_pps") or 0.0)
            best_tx = max(best_tx, rate.get("tx_pps") or 0.0)
    if best_rx <= 0 and best_tx <= 0:
        return "tx" if case_id in ("case2", "case5") else "rx"
    return "tx" if best_tx > best_rx else "rx"


def plotted_directions(sizes: List[Dict[str, Any]],
                       case_id: str = None) -> List[str]:
    """Directions the throughput panel draws, by actual traffic.

    rxonly cases get one rx line per port, txonly one tx line, io cases
    both (solid rx, dashed tx). Legacy rows (no split rates) fall back
    to the single direction the case id hints.
    """
    best_rx = best_tx = 0.0
    for row in sizes:
        for rate in row["rate"].values():
            best_rx = max(best_rx, rate.get("rx_pps") or 0.0)
            best_tx = max(best_tx, rate.get("tx_pps") or 0.0)
    if best_rx <= 0 and best_tx <= 0:
        return [loaded_direction(sizes, case_id)]
    dirs = []
    if best_rx > 0:
        dirs.append("rx")
    if best_tx > 0:
        dirs.append("tx")
    return dirs


def line_panel(case: Dict[str, Any], width: int = 360, height: int = 210,
               margin_l: int = 44, margin_b: int = 26) -> str:
    """Throughput small multiple: line rate % per size.

    One line per (plotted direction, port): color = port, rx solid,
    tx dashed. io cases plot both directions.
    """
    plot_w = width - margin_l - 12
    plot_h = height - margin_b - 14
    sizes = case["sizes"]
    if not sizes:
        return ""
    ports = sizes[0]["ports"]
    n = len(sizes)
    directions = plotted_directions(sizes)

    def _pct(rate: Dict[str, Any], direction: str) -> float:
        value = rate.get("%s_line_rate_pct" % direction)
        if value is None:
            # legacy rows carry one direction-aware line_rate_pct, which
            # is exactly what the single plotted direction needs
            value = rate.get("line_rate_pct", 0.0)
        return value

    def x_pos(i: int) -> int:
        if n == 1:
            return margin_l + plot_w // 2
        return margin_l + int(i * plot_w / (n - 1))

    def y_pos(pct: float) -> int:
        return 14 + plot_h - int(plot_h * min(pct, 105.0) / 105.0)

    parts = ['<svg viewBox="0 0 %d %d" width="%d" height="%d" role="img" '
             'aria-label="%s 吞吐">' % (width, height, width, height,
                                       esc(case["title"]))]
    # gridlines at 0/25/50/75/100
    for pct in (0, 25, 50, 75, 100):
        y = y_pos(pct)
        parts.append('<line x1="%d" y1="%d" x2="%d" y2="%d" stroke="%s" '
                     'stroke-width="1"/>'
                     % (margin_l, y, width - 12, y, GRID))
        parts.append('<text x="%d" y="%d" font-size="10" fill="%s" '
                     'text-anchor="end" dominant-baseline="middle">%d</text>'
                     % (margin_l - 4, y, INK2, pct))
    parts.append('<line x1="%d" y1="%d" x2="%d" y2="%d" stroke="%s" '
                 'stroke-width="1"/>'
                 % (margin_l, y_pos(0), width - 12, y_pos(0), BASELINE))
    # x tick labels (a size value every other tick when tight)
    step = 1 if n <= 5 else 2
    for i, row in enumerate(sizes):
        if i % step:
            continue
        parts.append('<text x="%d" y="%d" font-size="10" fill="%s" '
                     'text-anchor="middle">%d</text>'
                     % (x_pos(i), height - 8, INK2, row["size"]))
    # one polyline per (direction, port); color = port, dash = direction
    for direction in directions:
        dash = ' stroke-dasharray="6 4"' if direction == "tx" else ""
        for pi, port in enumerate(ports):
            color = SERIES_COLORS[pi % len(SERIES_COLORS)]
            pts = []
            for i, row in enumerate(sizes):
                rate = row["rate"].get(port, {})
                pts.append((x_pos(i), y_pos(_pct(rate, direction))))
            path = " ".join("%d,%d" % (p[0], p[1]) for p in pts)
            parts.append('<polyline points="%s" fill="none" stroke="%s" '
                         'stroke-width="2" stroke-linejoin="round" '
                         'stroke-linecap="round"%s/>'
                         % (path, color, dash))
            for x, y in pts:
                parts.append('<circle cx="%d" cy="%d" r="4" fill="%s" '
                             'stroke="%s" stroke-width="2"/>'
                             % (x, y, color, SURFACE))
    # crosshair hit bands (one per size, full plot height)
    tip_lines = [" | ".join(
        "P%s %s %.2f%%" % (p, "收" if d == "rx" else "发",
                           _pct(sizes[i]["rate"].get(p, {}), d))
        for d in directions for p in ports) for i in range(n)]
    for i in range(n):
        x0 = margin_l + (0 if n == 1 else int(max(i - 0.5, 0) * plot_w / (n - 1)))
        x1 = (width - 12) if i == n - 1 else (
            margin_l + int(min(i + 0.5, n - 1) * plot_w / (n - 1)))
        parts.append('<rect class="hit" data-tip="%s | %s" '
                     'data-x="%d" x="%d" y="14" width="%d" height="%d" '
                     'fill="transparent" tabindex="0"/>'
                     % (esc("包长 %s" % sizes[i]["size"]), esc(tip_lines[i]),
                        x_pos(i), x0, max(x1 - x0, 24), plot_h))
    parts.append("</svg>")
    return "".join(parts)


def drop_panel(case: Dict[str, Any], width: int = 360, height: int = 210,
               margin_l: int = 52, margin_b: int = 26) -> str:
    """Drop counters small multiple: grouped bars, 3 counters per size."""
    plot_w = width - margin_l - 12
    plot_h = height - margin_b - 14
    sizes = case["sizes"]
    if not sizes:
        return ""
    ports = sizes[0]["ports"]
    totals = []  # per size: {counter: sum over ports}
    for row in sizes:
        entry = {}
        for key, _field, _short in DROP_COUNTERS:
            entry[key] = sum(row["xstats"].get(p, {}).get(key, 0)
                             for p in ports)
        totals.append(entry)
    peak = max((max(e.values()) for e in totals), default=0)

    def y_pos(value: float) -> int:
        if peak <= 0:
            return 14 + plot_h
        return 14 + plot_h - int(plot_h * value / peak)

    parts = ['<svg viewBox="0 0 %d %d" width="%d" height="%d" role="img" '
             'aria-label="%s 丢包计数">' % (width, height, width, height,
                                          esc(case["title"]))]
    if peak <= 0:
        parts.append('<text x="%d" y="%d" font-size="12" fill="%s" '
                     'text-anchor="middle">丢包计数均为 0</text>'
                     % (width // 2, 14 + plot_h // 2, INK2))
        parts.append("</svg>")
        return "".join(parts)
    for frac in (0, 0.5, 1.0):
        y = y_pos(peak * frac)
        label = fmt_compact(peak * frac)
        parts.append('<line x1="%d" y1="%d" x2="%d" y2="%d" stroke="%s" '
                     'stroke-width="1"/>'
                     % (margin_l, y, width - 12, y, GRID))
        parts.append('<text x="%d" y="%d" font-size="10" fill="%s" '
                     'text-anchor="end" dominant-baseline="middle">%s</text>'
                     % (margin_l - 4, y, INK2, label))
    parts.append('<line x1="%d" y1="%d" x2="%d" y2="%d" stroke="%s" '
                 'stroke-width="1"/>'
                 % (margin_l, y_pos(0), width - 12, y_pos(0), BASELINE))
    slot = plot_w / max(len(sizes), 1)
    # one grouped bar set per size; width adapts so 4 bars + 2px gaps fit
    bar_w = max(4, min(16, int((slot - (len(DROP_COUNTERS) - 1) * 2)
                               // len(DROP_COUNTERS))))
    group_w = len(DROP_COUNTERS) * bar_w + (len(DROP_COUNTERS) - 1) * 2
    step = 1 if len(sizes) <= 5 else 2
    for i, row in enumerate(sizes):
        cx = margin_l + int(i * slot + slot / 2)
        if i % step == 0:
            parts.append('<text x="%d" y="%d" font-size="10" fill="%s" '
                         'text-anchor="middle">%d</text>'
                         % (cx, height - 8, INK2, row["size"]))
        for ci, (key, _field, _short) in enumerate(DROP_COUNTERS):
            value = totals[i][key]
            bh = (14 + plot_h) - y_pos(value)
            bx = cx - group_w // 2 + ci * (bar_w + 2)
            if bh <= 0:
                continue
            parts.append('<rect class="bar" data-tip="%s  %s: %s" '
                         'x="%d" y="%d" width="%d" height="%d" fill="%s" '
                         'rx="2" tabindex="0"/>'
                         % (esc("size %d" % row["size"]), esc(key),
                            esc(fmt_compact(value)),
                            bx, y_pos(value), bar_w, bh, SERIES_COLORS[ci]))
    parts.append("</svg>")
    return "".join(parts)


def build_html(cases: List[Dict[str, Any]], run_dir: Path) -> str:
    legend_ports = ('<span class="lg"><span class="key line" '
                    'style="background:%s"></span>port 0</span>'
                    '<span class="lg"><span class="key line" '
                    'style="background:%s"></span>port 1</span>'
                    % (SERIES_COLORS[0], SERIES_COLORS[1]))
    legend_drops = "".join(
        '<span class="lg"><span class="key bar" '
        'style="background:%s"></span>%s</span>'
        % (SERIES_COLORS[i], esc(key))
        for i, (key, _field, _short) in enumerate(DROP_COUNTERS))

    # one panel view per arg group; a case is multi-group when any of its
    # size rows carries a group index beyond the first
    views = [view for c in cases for view in case_views(c)]
    multi = any(len({r["gidx"] for r in c["sizes"]}) > 1 for c in cases)

    def _panel(builder, view, with_direction):
        title, sizes, case_id = view
        if with_direction:
            # direction tag belongs to the throughput panel only
            dirs = plotted_directions(sizes, case_id)
            tag = ("（收发）" if len(dirs) == 2 else
                   "（发方向）" if dirs == ["tx"] else "（收方向）")
            title = title + tag
        return ('<div class="panel"><h3>%s</h3>%s</div>'
                % (esc(title), builder({"title": title, "sizes": sizes})))

    throughput_panels = "".join(_panel(line_panel, v, True) for v in views)
    drop_panels = "".join(_panel(drop_panel, v, False) for v in views)

    def _key_cells(row, case_title):
        cells = "<td>%s</td>" % esc(case_title)
        if multi:
            cells += ("<td>%s</td>"
                      % esc(group_label(row["group"], row["gidx"])))
        return cells

    rows_th = []
    rows_drop = []

    def _rate_cell(rate, key):
        # split rx/tx keys exist in runs since the dual-rate change;
        # older result.json rows render "-" rather than a fake 0
        value = rate.get(key)
        return "<td>%s</td>" % (fmt_compact(value)
                                if value is not None else "-")

    def _pct_cell(rate, key, legacy_value):
        if key in rate:
            return "<td>%.2f%%</td>" % rate[key]
        if legacy_value is not None:
            return "<td>%.2f%%</td>" % legacy_value
        return "<td>-</td>"

    def _tester_tx_cell(row, port):
        # pktgen's own view of what it sent (offered load); recorded for
        # tester-side cases since the dual-rate change
        value = ((row.get("tester") or {}).get("ports", {})
                 .get(str(port), {}).get("tx_pps"))
        return "<td>%s</td>" % (fmt_compact(value)
                                if value is not None else "-")

    for c in cases:
        # a legacy rate dict carries one direction-aware line_rate_pct;
        # keep it in the column matching the direction the case loads
        direction = loaded_direction(c["sizes"], c.get("id"))
        for row in c["sizes"]:
            for port in row["ports"]:
                rate = row["rate"].get(port, {})
                xs = row["xstats"].get(port, {})
                denom = rx_pkts_nic(xs)
                cells_rate = (
                    "%s%s%s%s%s"
                    % (_rate_cell(rate, "rx_pps"),
                       _pct_cell(rate, "rx_line_rate_pct",
                                 rate.get("line_rate_pct")
                                 if direction == "rx" else None),
                       _rate_cell(rate, "tx_pps"),
                       _pct_cell(rate, "tx_line_rate_pct",
                                 rate.get("line_rate_pct")
                                 if direction == "tx" else None),
                       _tester_tx_cell(row, port)))
                rows_th.append(
                    '<tr>%s<td>%d</td><td>%s</td>%s</tr>'
                    % (_key_cells(row, c["title"]), row["size"], esc(port),
                       cells_rate))
                cells_drop = []
                for key, _field, _short in DROP_COUNTERS:
                    value = xs.get(key, 0) or 0
                    if key in RATIO_COUNTERS:
                        ratio = (value / denom * 100.0) if denom else None
                        ratio_text = ("%.4f%%" % ratio) if ratio is not None \
                            else "-"
                        cells_drop.append("<td>%s</td><td>%s</td>"
                                          % (fmt_compact(value), ratio_text))
                    else:
                        # tx-side drops have no ratio vs a receive total
                        cells_drop.append("<td>%s</td>"
                                          % fmt_compact(value))
                rows_drop.append(
                    '<tr>%s<td>%d</td><td>%s</td>%s</tr>'
                    % (_key_cells(row, c["title"]), row["size"], esc(port),
                       "".join(cells_drop)))

    drop_head = "".join(
        "<th>%s</th>%s" % (esc(short),
                           ("<th>%s 占收包比</th>" % esc(short))
                           if key in RATIO_COUNTERS else "")
        for key, _field, short in DROP_COUNTERS)
    html = TEMPLATE
    html = html.replace("/*TITLE*/", "dpdk_perf_test 结果汇总 %s"
                        % esc(run_dir.name))
    # key columns (case / variant / size / port) are left-aligned; the
    # variant column only exists in multi-group reports
    key_cols = 4 if multi else 3
    align_cols = ", ".join("th:nth-child(%d), td:nth-child(%d)" % (i, i)
                           for i in range(1, key_cols + 1))
    html = html.replace("/*ALIGN_COLS*/", align_cols)
    html = html.replace("<!--VARIANT_TH-->",
                        "<th>变体</th>" if multi else "")
    html = html.replace("<!--LEGEND_PORTS-->", legend_ports)
    html = html.replace("<!--LEGEND_DROPS-->", legend_drops)
    html = html.replace("<!--DROP_NAMES-->",
                        esc(" / ".join(key for key, _f, _s in DROP_COUNTERS)))
    html = html.replace("<!--THROUGHPUT-->", throughput_panels)
    html = html.replace("<!--DROPS-->", drop_panels)
    html = html.replace("<!--ROWS_TH-->", "".join(rows_th))
    html = html.replace("<!--ROWS_DROP-->", "".join(rows_drop))
    html = html.replace("<!--DROP_HEAD-->", drop_head)
    return html


def time_stamp() -> str:
    import time
    return time.strftime("%Y-%m-%d %H:%M:%S")


TEMPLATE = """<!DOCTYPE html>
<html lang="zh">
<head>
<meta charset="utf-8">
<title>/*TITLE*/</title>
<style>
:root { color-scheme: light; }
body { margin: 0; background: #f9f9f9; color: #191919;
       font: 14px/1.5 system-ui, -apple-system, "Segoe UI", sans-serif; }
.wrap { max-width: 1220px; margin: 0 auto; padding: 20px 24px 48px; }
h1 { font-size: 20px; margin: 8px 0 2px; }
h2 { font-size: 16px; margin: 28px 0 4px; }
.sub { color: #666666; margin: 0 0 6px; font-size: 13px; }
.lg { margin-right: 16px; font-size: 13px; color: #191919; }
.key { display: inline-block; vertical-align: middle; margin-right: 6px; }
.key.line { width: 14px; height: 2px; border-radius: 1px; }
.key.bar { width: 10px; height: 10px; border-radius: 2px; }
.grid { display: grid; grid-template-columns: repeat(3, 1fr); gap: 14px; }
.panel { background: #ffffff; border: 1px solid rgba(11,11,11,0.10);
         border-radius: 6px; padding: 10px 12px 6px; }
.panel h3 { font-size: 13px; margin: 2px 0 4px; color: #191919; }
svg { display: block; max-width: 100%; }
.hit { cursor: crosshair; outline: none; }
.bar { outline: none; }
.bar:hover, .bar:focus { opacity: 0.82; }
table { border-collapse: collapse; width: 100%; font-size: 12.5px;
        margin-top: 6px; background: #ffffff; }
th, td { border-bottom: 1px solid #e7e7e7; padding: 5px 8px;
         text-align: right; font-variant-numeric: tabular-nums; }
/*ALIGN_COLS*/ { text-align: left; }
th { color: #666666; font-weight: 600; background: #ffffff; }
#tip { position: fixed; display: none; pointer-events: none;
       background: #ffffff; border: 1px solid rgba(11,11,11,0.10);
       border-radius: 4px; padding: 5px 8px; font-size: 12px;
       color: #191919; box-shadow: 0 2px 6px rgba(0,0,0,0.12); z-index: 9; }
.note { color: #666666; font-size: 12px; margin-top: 4px; }
</style>
</head>
<body>
<div class="wrap">
<h1>/*TITLE*/</h1>
<!--RUNINFO-->
<h2>吞吐（线速百分比，按 case）</h2>
<p class="sub">每条线 = 一个（方向 x 端口）；纵轴 0-105% 固定刻度，便于跨面板比较。<!--LEGEND_PORTS--><span class="lg">实线 = 收方向</span><span class="lg">虚线 = 发方向</span></p>
<div class="grid">
<!--THROUGHPUT-->
</div>
<h2>丢包计数（<!--DROP_NAMES-->）</h2>
<p class="sub">每面板一组柱 = 一个包长，各计数器双口相加；面板纵轴独立。<!--LEGEND_DROPS--></p>
<div class="grid">
<!--DROPS-->
</div>
<h2>吞吐数据表</h2>
<table>
<thead><tr><th>case</th><!--VARIANT_TH--><th>包长 (B)</th><th>口</th><th>rx_pps</th><th>rx 线速%</th><th>tx_pps</th><th>tx 线速%</th><th>仪表 tx_pps</th></tr></thead>
<tbody>
<!--ROWS_TH-->
</tbody>
</table>
<h2>丢包计数数据表</h2>
<p class="note">占收包比 = 计数值 / NIC 层总收包（rx_pkts.nic 或 rx_pkt.nic，同窗口同端口）；tx_host_drop 为发方向计数，无占收包比。</p>
<table>
<thead><tr><th>case</th><!--VARIANT_TH--><th>包长 (B)</th><th>口</th><!--DROP_HEAD--></tr></thead>
<tbody>
<!--ROWS_DROP-->
</tbody>
</table>
<p class="note">浅色主题固定；橙/青/黄系列与背景对比度低于 3:1，数值以数据表为准（表视图即为规范要求的兜底通道）。</p>
</div>
<div id="tip"></div>
<script>
(function () {
  var tip = document.getElementById("tip");
  function show(el, ev) {
    tip.textContent = "";
    var parts = (el.getAttribute("data-tip") || "").split("|");
    parts.forEach(function (part, i) {
      if (!part) return;
      var row = document.createElement("div");
      var strong = document.createElement("strong");
      strong.textContent = i === 0 ? part : part.trim();
      // first segment is the category label, later segments carry values
      row.appendChild(strong);
      tip.appendChild(row);
    });
    tip.style.display = "block";
    move(ev);
  }
  function move(ev) {
    tip.style.left = Math.min(ev.clientX + 14,
                              window.innerWidth - tip.offsetWidth - 8) + "px";
    tip.style.top = (ev.clientY + 14) + "px";
  }
  function hide() { tip.style.display = "none"; }
  document.querySelectorAll(".hit, .bar").forEach(function (el) {
    el.addEventListener("pointerenter", function (e) { show(el, e); });
    el.addEventListener("pointermove", move);
    el.addEventListener("pointerleave", hide);
    el.addEventListener("focus", function (e) { show(el, e); });
    el.addEventListener("blur", hide);
  });
})();
</script>
</body>
</html>
"""


def main(argv: List[str]) -> int:
    parser = argparse.ArgumentParser(
        description="render run results as an HTML report")
    parser.add_argument("run_dirs", nargs="+",
                        help="run directories containing caseN/, e.g. "
                             "result/20261224-141756 (multiple dirs are "
                             "merged)")
    parser.add_argument("-o", "--output", default=None,
                        help="output html path (default: <first dir>/report.html)")
    args = parser.parse_args(argv)
    run_dirs = [Path(d) for d in args.run_dirs]
    missing = [str(d) for d in run_dirs if not d.is_dir()]
    if missing:
        print("ERROR: run dir not found: %s" % ", ".join(missing),
              file=sys.stderr)
        return 1
    cases = collect(run_dirs)
    if not cases:
        print("no case*/result.json found under %s" % run_dirs[0],
              file=sys.stderr)
        return 1
    out = (Path(args.output) if args.output
           else run_dirs[0] / "report.html")
    html = build_html(cases, run_dirs[0])
    html = html.replace("<!--RUNINFO-->",
                        "<p class=sub>结果目录 %s · 生成时间 %s</p>"
                        % (esc(", ".join(str(d) for d in run_dirs)),
                           esc(time_stamp())))
    out.write_text(html, encoding="utf-8")
    print("wrote %s (%d cases)" % (out, len(cases)))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
