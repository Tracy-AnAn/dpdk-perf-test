from __future__ import annotations

import unittest

from common.parser import parse_fwd_stats, parse_port_stats, parse_xstats

# Realistic `show port stats all` output (testpmd style; labels share lines,
# two ports, throughput section present on both).
STATS_ALL = """
######################## NIC statistics for port 0  ########################
RX-packets: 0              RX-missed: 0           RX-bytes: 0
RX-errors: 0               RX-nombuf: 0           TX-packets: 0
TX-errors: 0               TX-bytes: 0
  ###### Throughput (since last show) ######
  Rx-pps:            0
  Rx-bps:            0
  Tx-pps:            0
  Tx-bps:            0
##########################################################################

######################## NIC statistics for port 1  ########################
RX-packets: 1250000        RX-missed: 3           RX-bytes: 806250000
RX-errors: 1               RX-nombuf: 2           TX-packets: 1249990
TX-errors: 4               TX-bytes: 806243520
  ###### Throughput (since last show) ######
  Rx-pps:       244140
  Rx-bps:      1575000000
  Tx-pps:       244138
  Tx-bps:      1574987000
##########################################################################
"""

# Realistic `show fwd stats all` output, including the aggregate block that
# the parser must ignore.
FWD_ALL = """
  ---------------------- Forward statistics for port 0 ----------------------
  RX-packets: 0            RX-dropped: 0           RX-total: 0
  TX-packets: 0            TX-dropped: 0           TX-total: 0
  ----------------------------------------------------------------------------

  ---------------------- Forward statistics for port 1 ----------------------
  RX-packets: 1250000      RX-dropped: 0           RX-total: 1250000
  TX-packets: 1249990      TX-dropped: 10          TX-total: 1250000
  ----------------------------------------------------------------------------

  +++++++++++++++ Accumulated forward statistics for all ports+++++++++++++++
  RX-packets: 1250000      RX-dropped: 0           RX-total: 1250000
  TX-packets: 1249990      TX-dropped: 10          TX-total: 1250000
  ++++++++++++++++++++++++++++++++++++++++++++++++++++++++++++++++++++++++++++
"""

# Realistic `show port xstats all` output (abbreviated, real key names).
XSTATS_ALL = """
###### NIC extended statistics for port 0 ######
rx_good_packets: 0
tx_good_packets: 0
rx_good_bytes: 0
tx_good_bytes: 0
rx_missed_errors: 0
rx_mbuf_allocation_errors: 0

###### NIC extended statistics for port 1 ######
rx_good_packets: 1250000
tx_good_packets: 1249990
rx_good_bytes: 806250000
tx_good_bytes: 806243520
rx_missed_errors: 3
rx_mbuf_allocation_errors: 2
"""

GARBAGE = [
    "",
    "\n\n\n",
    "random garbage with no numbers: ??? ###",
    "Rx-Packets maybe 12 apples",
    "###### NIC statistics for port X ######\nRX-packets: not-a-number\n",
]


class TestParsePortStats(unittest.TestCase):

    def test_counters(self):
        stats = parse_port_stats(STATS_ALL)
        self.assertEqual(sorted(stats), [0, 1])
        self.assertEqual(stats[1]["rx_packets"], 1250000)
        self.assertEqual(stats[1]["rx_missed"], 3)
        self.assertEqual(stats[1]["rx_bytes"], 806250000)
        self.assertEqual(stats[1]["rx_errors"], 1)
        self.assertEqual(stats[1]["rx_nombuf"], 2)
        self.assertEqual(stats[1]["tx_packets"], 1249990)
        self.assertEqual(stats[1]["tx_errors"], 4)
        self.assertEqual(stats[1]["tx_bytes"], 806243520)
        self.assertEqual(stats[0]["rx_packets"], 0)

    def test_throughput_reported_keys(self):
        stats = parse_port_stats(STATS_ALL)
        self.assertEqual(stats[1]["rx_pps_reported"], 244140)
        self.assertEqual(stats[1]["rx_bps_reported"], 1575000000)
        self.assertEqual(stats[1]["tx_pps_reported"], 244138)
        self.assertEqual(stats[1]["tx_bps_reported"], 1574987000)
        self.assertEqual(stats[0]["rx_pps_reported"], 0)

    def test_partial_output_keeps_present_keys(self):
        stats = parse_port_stats("###### NIC statistics for port 3 ######\n"
                                 "RX-packets: 42\n")
        self.assertEqual(stats[3]["rx_packets"], 42)
        self.assertNotIn("tx_packets", stats[3])
        self.assertNotIn("rx_pps_reported", stats[3])

    def test_garbage_never_raises(self):
        for text in GARBAGE:
            result = parse_port_stats(text)
            self.assertIsInstance(result, dict)

    def test_garbage_yields_no_counts(self):
        self.assertEqual(parse_port_stats(GARBAGE[2]), {})
        self.assertEqual(parse_port_stats(GARBAGE[3]), {})


class TestParseFwdStats(unittest.TestCase):

    def test_per_port_values(self):
        stats = parse_fwd_stats(FWD_ALL)
        self.assertEqual(sorted(stats), [0, 1])
        self.assertEqual(stats[1]["rx_packets"], 1250000)
        self.assertEqual(stats[1]["tx_packets"], 1249990)
        self.assertEqual(stats[1]["tx_dropped"], 10)
        self.assertEqual(stats[0]["tx_dropped"], 0)

    def test_garbage_never_raises(self):
        for text in GARBAGE:
            self.assertIsInstance(parse_fwd_stats(text), dict)
        self.assertEqual(parse_fwd_stats("no ports here"), {})


class TestParseXstats(unittest.TestCase):

    def test_key_value_pairs(self):
        stats = parse_xstats(XSTATS_ALL)
        self.assertEqual(sorted(stats), [0, 1])
        self.assertEqual(stats[1]["rx_good_packets"], 1250000)
        self.assertEqual(stats[1]["rx_good_bytes"], 806250000)
        self.assertEqual(stats[1]["rx_missed_errors"], 3)
        self.assertEqual(stats[0]["rx_good_packets"], 0)

    def test_garbage_never_raises(self):
        for text in GARBAGE:
            self.assertIsInstance(parse_xstats(text), dict)
        self.assertEqual(parse_xstats("hello: world\n"), {})


if __name__ == "__main__":
    unittest.main()
