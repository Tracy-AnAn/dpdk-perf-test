from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from common.results import ResultWriter, line_rate_pct, rx_pkts_nic


class TestRxPktsNic(unittest.TestCase):
    """Denominator key spellings: xq210a vs xq2107."""

    def test_xq210a_primary_key(self):
        self.assertEqual(rx_pkts_nic({"rx_pkts.nic": 5}), 5)

    def test_xq2107_renamed_key(self):
        self.assertEqual(rx_pkts_nic({"rx_pkt.nic": 7}), 7)
        self.assertEqual(rx_pkts_nic({"rx_pktok.nic": 9}), 9)

    def test_missing_or_zero_yields_zero(self):
        self.assertEqual(rx_pkts_nic({}), 0)
        self.assertEqual(rx_pkts_nic({"rx_pkts.nic": 0, "rx_pkt.nic": 3}), 3)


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
        self.case_dir = Path(self._tmp.name) / "20261223-184549" / "case1"
        self.case_dir.mkdir(parents=True)
        self.writer = ResultWriter(self.case_dir)

    def tearDown(self):
        self._tmp.cleanup()

    def test_write_json_and_text(self):
        self.writer.write_json({"a": 1}, "result.json")
        self.writer.write_text("hello", "session_dut.log")
        self.assertTrue((self.case_dir / "result.json").is_file())
        self.assertIn('"a": 1', (self.case_dir / "result.json").read_text())
        self.assertEqual((self.case_dir / "session_dut.log").read_text(),
                         "hello")

    def test_append_text_accumulates(self):
        self.writer.append_text("one\n", "stats_samples.log")
        self.writer.append_text("two\n", "stats_samples.log")
        self.assertEqual((self.case_dir / "stats_samples.log").read_text(),
                         "one\ntwo\n")

    def test_write_summary_contains_rows_and_math(self):
        path = self.writer.write_summary(
            "case3", "单口io性能测试",
            [{"group": 1, "size": 64, "port": 0,
              "rx_pps": 1488095.0, "rx_mbps": 761.184128,
              "rx_line_rate_pct": 4.0,
              "tx_pps": 1488095.0, "tx_mbps": 761.184128,
              "tx_line_rate_pct": 4.0,
              "dma_missed_pkt": 5, "rmac_full_drop": 10,
              "rmac_half_drop": 0, "tx_host_drops": 0,
              "rx_pkts_nic": 1000000}],
            self.case_dir / "summary.md")
        text = path.read_text(encoding="utf-8")
        self.assertIn("单口io性能测试", text)
        self.assertIn("| 1 | 64 | 0 | 1488095.00 | 761.184 | 4.0000 "
                      "| 1488095.00 | 761.184 | 4.0000 "
                      "| 5 | 10 | 0 | 0 |", text)
        self.assertIn("25 Gbit/s", text)
        # ratios vs rx_pkts.nic live only in the HTML report
        self.assertNotIn("0.0005%", text)
        self.assertIn("见 HTML 报告", text)

    def test_write_summary_without_counters_zero_fills(self):
        path = self.writer.write_summary(
            "case1", "单口rxonly性能测试",
            [{"group": 1, "size": 64, "port": 0,
              "rx_pps": 100.0, "rx_mbps": 1.0, "rx_line_rate_pct": 0.336,
              "tx_pps": 0.0, "tx_mbps": 0.0, "tx_line_rate_pct": 0.0}],
            self.case_dir / "summary.md")
        self.assertIn("| 0.0000 | 0 | 0 | 0 | 0 |",
                      path.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
