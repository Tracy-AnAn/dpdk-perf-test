from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from report_html import DROP_COUNTERS, collect, drop_panel, fmt_compact, \
    line_panel


def write_case(run_dir: Path, case_id: str, sizes, ports=("0",)):
    case_dir = run_dir / case_id
    case_dir.mkdir(parents=True)
    groups = []
    for size in sizes:
        rate = {p: {"pps": 1000.0 * size, "mbps": 1.0,
                    "line_rate_pct": min(size / 20.0, 100.0)} for p in ports}
        xstats = {p: {"rx_good_packets": 1000000,
                      "rx_dma_missed_pkt": 5 * size,
                      "pwc_rmac_full_drop": size * 10,
                      "pwc_rmac_half_drop": size * 3} for p in ports}
        groups.append({"ports": list(ports), "sizes": [{
            "size": size, "rate": rate, "reported_pps": {},
            "xstats": xstats, "samples": [],
        }]})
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
        self.assertEqual(svg.count("<polyline"), 2)
        self.assertEqual(svg.count('class="hit"'), 3)
        self.assertIn("data-tip", svg)

    def test_drop_panel_groups_three_counters(self):
        svg = drop_panel(self.case)
        # 3 sizes x 3 counters, all nonzero in the fixture
        self.assertEqual(svg.count('class="bar"'), 9)
        self.assertIn("pwc_rmac_full_drop", svg.replace("&quot;", '"'))

    def test_drop_panel_all_zero_renders_note(self):
        for row in self.case["sizes"]:
            for port in row["ports"]:
                for key, _field, _short in DROP_COUNTERS:
                    row["xstats"][port][key] = 0
        svg = drop_panel(self.case)
        self.assertNotIn('class="bar"', svg)
        self.assertIn("三个丢包计数均为 0", svg)


if __name__ == "__main__":
    unittest.main()
