from __future__ import annotations

import unittest

from common.pktgen_screen import parse_main_page

# compact but structurally faithful redraw of pktgen's Main Page for two
# ports: row 2 carries "<id>:<flags>" per port column (22/46), rows 4-8
# the rate/total cells, plus the total-rate column at 70 and erase codes
FRAME = (
    "\x1b[2J\x1b[25;1H\x1b7"
    "\x1b[1;3H<Main Page> Ports 0-1 of 2"
    "\x1b[3;70H        ---Total Rate---\x1b[K"
    "\x1b[2;22H   0:P------      Single"
    "\x1b[2;46H   1:P------      Single"
    "\x1b[4;22H            37,201,000"
    "\x1b[5;22H            37,202,500"
    "\x1b[6;22H             17856/17856"
    "\x1b[7;22H          3,300,000,000"
    "\x1b[8;22H          3,400,000,000"
    "\x1b[4;46H            37,202,000"
    "\x1b[5;46H            37,201,500"
    "\x1b[6;46H             17855/17855"
    "\x1b[7;46H          3,300,000,000"
    "\x1b[8;46H          3,400,000,000"
    "\x1b[4;70H            74,403,000\x1b[K"
    "\x1b[5;70H            74,404,000\x1b[K"
    "\x1b8"
)


class TestParseMainPage(unittest.TestCase):

    def test_extracts_per_port_rates_by_row2_labels(self):
        page = parse_main_page(FRAME)
        p0 = page["ports"][0]
        p1 = page["ports"][1]
        # pktgen paints counters with thousands separators
        self.assertEqual(p0["rx_pps"], 37201000)
        self.assertEqual(p0["tx_pps"], 37202500)
        self.assertEqual(p0["rx_mbps"], 17856)
        self.assertEqual(p0["tx_mbps"], 17856)
        self.assertEqual(p0["rx_pkts"], 3300000000)
        self.assertEqual(p0["tx_pkts"], 3400000000)
        self.assertEqual(p1["tx_pps"], 37201500)
        # the total column carries no row-2 port label: not a port
        self.assertNotIn(70, page["ports"])

    def test_real_bench_frame_tail(self):
        # exact cell stream shape seen on the lab tester (io case, txonly
        # pktgen: rx stays 0, tx counter runs with commas)
        tail = ("\x1b[4;46H                       0"
                "\x1b[5;46H              21,237,908"
                "\x1b[6;46H                0/49,729"
                "\x1b[7;46H                       0"
                "\x1b[8;46H          42,475,394\x1b[K"
                "\x1b[2;46H   1:P------      Single")
        page = parse_main_page(tail)
        p1 = page["ports"][1]
        self.assertEqual(p1["rx_pps"], 0)
        self.assertEqual(p1["tx_pps"], 21237908)
        self.assertEqual(p1["tx_pkts"], 42475394)
        self.assertEqual(p1["tx_mbps"], 49729)

    def test_empty_or_garbled_frame_yields_no_ports(self):
        self.assertEqual(parse_main_page(""), {"ports": {}})
        self.assertEqual(parse_main_page("\x1b[2Jgarbage"),
                         {"ports": {}})

    def test_partial_frame_keeps_the_cells_that_existed(self):
        frame = "\x1b[2;22H   0:P------\x1b[5;22H          12345"
        page = parse_main_page(frame)
        self.assertEqual(page["ports"][0]["tx_pps"], 12345)
        self.assertIsNone(page["ports"][0]["rx_pps"])
        self.assertIsNone(page["ports"][0]["tx_pkts"])


if __name__ == "__main__":
    unittest.main()
