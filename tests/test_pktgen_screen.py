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
    "\x1b[4;22H            37201000"
    "\x1b[5;22H            37202500"
    "\x1b[6;22H             17856/17856"
    "\x1b[7;22H          3300000000"
    "\x1b[8;22H          3400000000"
    "\x1b[4;46H            37202000"
    "\x1b[5;46H            37201500"
    "\x1b[6;46H             17855/17855"
    "\x1b[7;46H          3300000000"
    "\x1b[8;46H          3400000000"
    "\x1b[4;70H            74403000\x1b[K"
    "\x1b[5;70H            74404000\x1b[K"
    "\x1b8"
)


class TestParseMainPage(unittest.TestCase):

    def test_extracts_per_port_rates_by_row2_labels(self):
        page = parse_main_page(FRAME)
        p0 = page["ports"][0]
        p1 = page["ports"][1]
        self.assertEqual(p0["rx_pps"], 37201000)
        self.assertEqual(p0["tx_pps"], 37202500)
        self.assertEqual(p0["rx_mbps"], 17856)
        self.assertEqual(p0["tx_mbps"], 17856)
        self.assertEqual(p0["rx_pkts"], 3300000000)
        self.assertEqual(p0["tx_pkts"], 3400000000)
        self.assertEqual(p1["tx_pps"], 37201500)
        # the total column carries no row-2 port label: not a port
        self.assertNotIn(70, page["ports"])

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
