from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from common.results import ResultWriter, line_rate_pct


class TestLineRateMath(unittest.TestCase):

    def test_known_small_number(self):
        # pps=1000, size=64: wire = 1000 * (64+20) * 8 = 672_000 bps
        # 672000 / 25e9 * 100 = 0.002688 %
        self.assertAlmostEqual(line_rate_pct(1000, 64), 0.002688, places=9)

    def test_full_line_rate_1518(self):
        # 25e9 / ((1518+20)*8) pps occupies exactly 100 % of the line
        pps = 25e9 / ((1518 + 20) * 8)
        self.assertAlmostEqual(line_rate_pct(pps, 1518), 100.0, places=6)

    def test_full_line_rate_64(self):
        pps = 25e9 / ((64 + 20) * 8)
        self.assertAlmostEqual(line_rate_pct(pps, 64), 100.0, places=6)

    def test_zero_pps(self):
        self.assertEqual(line_rate_pct(0, 1518), 0.0)

    def test_mbps_from_deltas(self):
        # 806250000 bytes over 90 s -> *8 / 90 / 1e6 Mbit/s
        mbps = 806250000 * 8 / 90 / 1e6
        self.assertAlmostEqual(mbps, 71.6666666, places=6)


class TestResultWriter(unittest.TestCase):

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def test_case_dir_layout(self):
        writer = ResultWriter(self.root)
        case_dir = writer.case_dir("case1")
        self.assertTrue(case_dir.is_dir())
        self.assertEqual(case_dir.parent, self.root / "case1")
        stamp = case_dir.name
        self.assertEqual(len(stamp), 15)
        self.assertEqual(stamp[8], "-")
        self.assertTrue(stamp.replace("-", "").isdigit())

    def test_write_json_and_text(self):
        writer = ResultWriter(self.root)
        case_dir = writer.case_dir("case2")
        writer.write_json({"a": 1}, "result.json")
        writer.write_text("hello", "session_dut.log")
        self.assertTrue((case_dir / "result.json").is_file())
        self.assertIn('"a": 1', (case_dir / "result.json").read_text())
        self.assertEqual((case_dir / "session_dut.log").read_text(), "hello")

    def test_write_summary_contains_rows_and_math(self):
        writer = ResultWriter(self.root)
        case_dir = writer.case_dir("case3")
        path = writer.write_summary(
            "case3", "单口io性能测试",
            [{"group": 1, "size": 64, "port": 0, "pps": 1488095.0,
              "mbps": 761.184128}],
            case_dir / "summary.md")
        text = path.read_text(encoding="utf-8")
        self.assertIn("单口io性能测试", text)
        self.assertIn("| 1 | 64 | 0 | 1488095.00 | 761.184 |", text)
        # line_rate_pct(1488095, 64) = 1488095*84*8/25e9*100 = 3.99999936
        self.assertIn("4.0000", text)
        self.assertIn("25 Gbit/s", text)

    def test_write_without_case_dir_raises(self):
        writer = ResultWriter(self.root)
        with self.assertRaises(RuntimeError):
            writer.write_json({}, "result.json")


if __name__ == "__main__":
    unittest.main()
