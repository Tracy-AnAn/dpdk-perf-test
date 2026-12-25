from __future__ import annotations

import unittest

from common.ports import eal_with_ports, mentions_ports, resolve_ports, \
    select_ports

PCIE = ["0000:05:00.0", "0000:06:00.0"]


class TestResolvePorts(unittest.TestCase):

    def test_two_allow_tokens_ordered(self):
        eal = "-l 2-3 -n 4 -a 0000:06:00.0 -a 0000:05:00.0 --log-level=info"
        self.assertEqual(resolve_ports(eal, PCIE), [1, 0])

    def test_comma_suffix_stripped(self):
        eal = "-l 2-3 -n 4 -a 0000:05:00.0,representers=1"
        self.assertEqual(resolve_ports(eal, PCIE), [0])

    def test_allow_long_form(self):
        self.assertEqual(resolve_ports("--allow 0000:06:00.0", PCIE), [1])

    def test_legacy_pci_whitelist_forms(self):
        self.assertEqual(resolve_ports("-w 0000:05:00.0", PCIE), [0])
        self.assertEqual(resolve_ports("--pci-whitelist 0000:06:00.0", PCIE),
                         [1])

    def test_no_allow_means_all_ports(self):
        self.assertEqual(resolve_ports("-l 2-3 -n 4 --log-level=info", PCIE),
                         [0, 1])

    def test_unknown_pci_raises(self):
        with self.assertRaises(ValueError) as ctx:
            resolve_ports("-a 0000:07:00.0", PCIE)
        self.assertIn("0000:07:00.0", str(ctx.exception))
        self.assertIn("0000:05:00.0", str(ctx.exception))

    def test_pci_not_in_config_raises(self):
        with self.assertRaises(ValueError) as ctx:
            resolve_ports("-a 0000:aa:00.0", ["0000:05:00.0"])
        self.assertIn("0000:aa:00.0", str(ctx.exception))

    def test_empty_eal_means_all(self):
        self.assertEqual(resolve_ports("", PCIE), [0, 1])


class TestPortInjection(unittest.TestCase):

    def test_mentions_ports_detects_all_spellings(self):
        self.assertTrue(mentions_ports("-a 0000:05:00.0"))
        self.assertTrue(mentions_ports("-w 0000:05:00.0"))
        self.assertTrue(mentions_ports("--allow 0000:05:00.0"))
        self.assertTrue(mentions_ports("--pci-whitelist=0000:05:00.0"))
        self.assertFalse(mentions_ports("-l 2-3 -n 4"))
        self.assertFalse(mentions_ports(""))

    def test_select_ports_single_uses_single_port_index(self):
        self.assertEqual(select_ports(1, PCIE, 0), [0])
        self.assertEqual(select_ports(1, PCIE, 1), [1])

    def test_select_ports_dual_uses_all_in_order(self):
        self.assertEqual(select_ports(2, PCIE, 1), [0, 1])

    def test_select_ports_single_out_of_range_raises(self):
        with self.assertRaises(ValueError) as ctx:
            select_ports(1, PCIE, 2)
        self.assertIn("single_port", str(ctx.exception))

    def test_eal_with_ports_appends_a_args(self):
        self.assertEqual(
            eal_with_ports("-l 2-3 -n 4", [0, 1], PCIE),
            "-l 2-3 -n 4 -a 0000:05:00.0 -a 0000:06:00.0")
        self.assertEqual(eal_with_ports("-l 2-3", [1], PCIE),
                         "-l 2-3 -a 0000:06:00.0")


if __name__ == "__main__":
    unittest.main()
