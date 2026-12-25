from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from report_html import DROP_COUNTERS, build_html, case_views, collect, \
    drop_panel, esc, fmt_compact, group_label, line_panel


def write_case(run_dir: Path, case_id: str, sizes=(), ports=("0",),
               groups_spec=None):
    """Write a caseN/result.json fixture.

    Default shape matches the real runner: one arg group holding every
    size. groups_spec overrides it as [(testpmd_args, sizes), ...] for
    multi-group cases (rxq variants and the like).
    """
    case_dir = run_dir / case_id
    case_dir.mkdir(parents=True)
    if groups_spec is None:
        groups_spec = [("", sizes)]
    groups = []
    for testpmd_args, group_sizes in groups_spec:
        entries = []
        for size in group_sizes:
            pct = min(size / 20.0, 100.0)
            rate = {p: {"rx_pps": 1000.0 * size, "rx_mbps": 1.0,
                        "rx_line_rate_pct": pct,
                        "tx_pps": 1000.0 * size, "tx_mbps": 1.0,
                        "tx_line_rate_pct": pct}
                    for p in ports}
            tester = {"ports": {p: {"tx_pps": 950 * size} for p in ports}}
            xstats = {p: {"rx_good_packets": 1000000,
                          "rx_pkts.nic": 1000000,
                          "rx_dma_missed_pkt": 5 * size,
                          "pwc_rmac_full_drop": size * 10,
                          "pwc_rmac_half_drop": size * 3,
                          "tx_host_drops": size * 7} for p in ports}
            entries.append({"size": size, "rate": rate, "reported_pps": {},
                            "tester": tester,
                            "xstats": xstats, "samples": []})
        groups.append({"testpmd_args": testpmd_args,
                       "ports": list(ports), "sizes": entries})
    payload = {"case": case_id, "description": case_id, "groups": groups}
    with open(case_dir / "result.json", "w", encoding="utf-8") as fh:
        json.dump(payload, fh)


class TestCollect(unittest.TestCase):

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.run_dir = Path(self._tmp.name)
        write_case(self.run_dir, "case1", (64, 128))
        write_case(self.run_dir, "case4", (64,), ports=("0", "1"))

    def tearDown(self):
        self._tmp.cleanup()

    def test_collect_reads_cases_and_sizes(self):
        cases = collect([self.run_dir])
        self.assertEqual([c["id"] for c in cases], ["case1", "case4"])
        self.assertEqual([s["size"] for s in cases[0]["sizes"]], [64, 128])
        self.assertEqual(cases[1]["sizes"][0]["ports"], ["0", "1"])

    def test_collect_merges_dirs_later_wins(self):
        write_case(self.run_dir / "second", "case1", (256,))
        cases = collect([self.run_dir, self.run_dir / "second"])
        by_id = {c["id"]: c for c in cases}
        self.assertEqual([s["size"] for s in by_id["case1"]["sizes"]], [256])

    def test_collect_skips_dirs_without_result(self):
        (self.run_dir / "case9").mkdir()
        self.assertEqual(len(collect([self.run_dir])), 2)

    def test_collect_records_group_index_and_views_split(self):
        write_case(self.run_dir / "mg", "case1",
                   groups_spec=[("-i --rxq=8 --txq=8", (64, 128)),
                                ("-i --rxq=1 --txq=1", (64, 128))])
        case = collect([self.run_dir / "mg"])[0]
        self.assertEqual([r["gidx"] for r in case["sizes"]], [0, 0, 1, 1])
        views = case_views(case)
        self.assertEqual(len(views), 2)
        self.assertIn("rxq=1", views[1][0])
        self.assertEqual([s["size"] for s in views[1][1]], [64, 128])

    def test_single_group_case_keeps_plain_title(self):
        case = collect([self.run_dir])[0]
        views = case_views(case)
        self.assertEqual(len(views), 1)
        self.assertEqual(views[0][0], case["title"])
        self.assertEqual(len(views[0][1]), len(case["sizes"]))


class TestGroupLabel(unittest.TestCase):

    def test_strips_interactive_flag(self):
        self.assertEqual(
            group_label({"testpmd_args": "-i --rxq=1"}, 0), "--rxq=1")

    def test_empty_args_fall_back_to_group_number(self):
        self.assertEqual(group_label({"testpmd_args": ""}, 1), "组2")
        self.assertEqual(group_label({}, 0), "组1")


class TestFmtCompact(unittest.TestCase):

    def test_values(self):
        self.assertEqual(fmt_compact(0), "0")
        self.assertEqual(fmt_compact(573014647), "573M")
        self.assertEqual(fmt_compact(12994574), "13M")
        self.assertEqual(fmt_compact(1500), "1.5K")
        self.assertEqual(fmt_compact(42), "42")


class TestPanels(unittest.TestCase):

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.run_dir = Path(self._tmp.name)
        write_case(self.run_dir, "case4", (64, 128, 256),
                   ports=("0", "1"))
        self.case = collect([self.run_dir])[0]

    def tearDown(self):
        self._tmp.cleanup()

    def test_line_panel_has_hit_bands_and_polylines(self):
        svg = line_panel(self.case)
        # fixture has both rx and tx traffic (io case): 2 dirs x 2 ports,
        # rx solid and tx dashed
        self.assertEqual(svg.count("<polyline"), 4)
        self.assertEqual(svg.count("stroke-dasharray"), 2)
        self.assertEqual(svg.count('class="hit"'), 3)
        self.assertIn("data-tip", svg)

    def test_line_panel_single_direction_when_one_side_idle(self):
        # rxonly: tx rates all zero -> only the two solid rx lines
        for row in self.case["sizes"]:
            for rate in row["rate"].values():
                rate["tx_pps"] = 0.0
                rate["tx_line_rate_pct"] = 0.0
        svg = line_panel(self.case)
        self.assertEqual(svg.count("<polyline"), 2)
        self.assertNotIn("stroke-dasharray", svg)

    def test_drop_panel_groups_four_counters(self):
        svg = drop_panel(self.case)
        # 3 sizes x 4 counters, all nonzero in the fixture
        self.assertEqual(svg.count('class="bar"'), 12)
        self.assertIn("pwc_rmac_full_drop", svg.replace("&quot;", '"'))
        self.assertIn("tx_host_drops", svg.replace("&quot;", '"'))

    def test_drop_panel_all_zero_renders_note(self):
        for row in self.case["sizes"]:
            for port in row["ports"]:
                for key, _field, _short in DROP_COUNTERS:
                    row["xstats"][port][key] = 0
        svg = drop_panel(self.case)
        self.assertNotIn('class="bar"', svg)
        self.assertIn("丢包计数均为 0", svg)

    def test_drop_table_tx_host_drop_has_no_ratio(self):
        html = build_html([self.case], self.run_dir)
        self.assertIn("<th>tx_host_drop</th>", html)
        self.assertNotIn("<th>tx_host_drop 占收包比</th>", html)
        self.assertIn("<th>dma_missed 占收包比</th>", html)

    def test_drop_table_ratio_uses_xq2107_denominator_key(self):
        # xq2107 spells the receive total rx_pkt.nic, not rx_pkts.nic
        for row in self.case["sizes"]:
            for port in row["ports"]:
                xs = row["xstats"][port]
                xs["rx_pkt.nic"] = xs.pop("rx_pkts.nic")
        html = build_html([self.case], self.run_dir)
        # fixture: dma_missed 5*64=320 per port, denom 1e6 -> 0.0320%
        self.assertIn("<td>0.0320%</td>", html)

    def test_throughput_table_shows_rx_and_tx_rates(self):
        html = build_html([self.case], self.run_dir)
        self.assertIn("<th>rx_pps</th>", html)
        self.assertIn("<th>tx_pps</th>", html)
        self.assertIn("<th>rx 线速%</th>", html)
        self.assertIn("<th>tx 线速%</th>", html)
        # pps only: Mbit/s columns are not rendered
        self.assertNotIn("<th>rx Mbit/s</th>", html)
        self.assertNotIn("<th>tx Mbit/s</th>", html)
        # tester's offered-load view, per port (950 * 64 -> 60.8K)
        self.assertIn("<th>仪表 tx_pps</th>", html)
        self.assertIn("<td>60.8K</td>", html)

    def test_legacy_rate_rows_render_dash(self):
        # result.json written before the dual-rate change carries a single
        # direction-aware pps; the split columns must show "-" not 0
        for row in self.case["sizes"]:
            for port in row["ports"]:
                row["rate"][port] = {"pps": 1.0, "mbps": 2.0,
                                     "line_rate_pct": 3.0}
        html = build_html([self.case], self.run_dir)
        self.assertIn("<td>-</td>", html)
        self.assertNotIn("<td>64K</td>", html)
        # the legacy pct lands in the loaded-direction column (rx here)
        self.assertIn("<td>3.00%</td>", html)


class TestBuildHtml(unittest.TestCase):

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.run_dir = Path(self._tmp.name)
        write_case(self.run_dir / "run", "case1",
                   groups_spec=[("-i --rxq=8 --txq=8", (64,)),
                                ("-i --rxq=1 --txq=1", (64,))])
        write_case(self.run_dir / "run", "case4", (64,), ports=("0", "1"))
        self.cases = collect([self.run_dir / "run"])

    def tearDown(self):
        self._tmp.cleanup()

    def test_multi_group_report_splits_panels_and_adds_variant_column(self):
        html = build_html(self.cases, self.run_dir / "run")
        # case1 gets 2 throughput + 2 drop panels, case4 keeps 1 + 1
        self.assertEqual(html.count("<h3>"), 6)
        # 2 panel headers + 2 svg aria-labels carry the variant title
        self.assertEqual(html.count("单口rxonly · --rxq=1 --txq=1"), 4)
        # both data tables gain the variant column, rows carry the label
        self.assertEqual(html.count("<th>变体</th>"), 2)
        self.assertEqual(html.count("<td>--rxq=1 --txq=1</td>"), 2)

    def test_single_group_report_has_no_variant_column(self):
        write_case(self.run_dir / "solo", "case1", (64,))
        cases = collect([self.run_dir / "solo"])
        html = build_html(cases, self.run_dir / "solo")
        self.assertNotIn("<th>变体</th>", html)
        self.assertNotIn("<td>组", html)
        self.assertEqual(html.count("<h3>"), 2)  # 1 case x 2 panel kinds
        # direction tag belongs to the throughput panel only
        self.assertEqual(html.count("<h3>case1 单口rxonly（"), 1)
        self.assertEqual(html.count("<h3>case1 单口rxonly</h3>"), 1)
        for view_title, _sizes, _cid in case_views(cases[0]):
            self.assertIn("<h3>%s" % esc(view_title), html)


if __name__ == "__main__":
    unittest.main()
