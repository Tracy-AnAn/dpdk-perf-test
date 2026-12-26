from __future__ import annotations

import os
import tempfile
import unittest

from common.config import (ConfigError, load_case, load_global)

VALID_CASE = """
description: 单口rxonly性能测试
arg_groups:
  - eal_args: "-l 2-3 -n 4 -a 0000:05:00.0"
    testpmd_args: "-i --txd=4096 --rxd=4096"
    testpmd_cmds: []
duration_sec: 60
packet_sizes: [64, 128, 1518]
"""

VALID_GLOBAL = """
dut:
  ip: 192.168.1.10
  username: root
  password: ""
  testpmd_path: ""
  pcie_addrs:
    - "0000:05:00.0"
    - "0000:06:00.0"
tester:
  ip: 192.168.1.20
  username: root
  password: ""
  pktgen_cmd: "./pktgen -l 1-3 -n 4 -- -P -m '[1:2].0, [2:3].1'"
"""


class TempYaml(object):
    def __init__(self, content):
        fd, self.path = tempfile.mkstemp(suffix=".yaml")
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(content)

    def load_case(self):
        return load_case(self.path)

    def load_global(self):
        return load_global(self.path)


class TestCaseConfig(unittest.TestCase):

    def test_valid_case_yaml(self):
        cfg = TempYaml(VALID_CASE).load_case()
        self.assertEqual(cfg.description, "单口rxonly性能测试")
        self.assertEqual(len(cfg.arg_groups), 1)
        group = cfg.arg_groups[0]
        self.assertEqual(group.eal_args, "-l 2-3 -n 4 -a 0000:05:00.0")
        self.assertEqual(group.testpmd_args, "-i --txd=4096 --rxd=4096")
        self.assertEqual(group.testpmd_cmds, [])
        self.assertEqual(cfg.duration_sec, 60.0)
        self.assertEqual(cfg.packet_sizes, [64, 128, 1518])

    def test_testpmd_cmds_optional(self):
        cfg = TempYaml("""
description: desc
arg_groups:
  - eal_args: "-a 0000:05:00.0"
    testpmd_args: "-i"
duration_sec: 10
packet_sizes: [64]
""").load_case()
        self.assertEqual(cfg.arg_groups[0].testpmd_cmds, [])

    def test_missing_required_key_names_it(self):
        with self.assertRaises(ConfigError) as ctx:
            TempYaml("""
description: desc
arg_groups:
  - testpmd_args: "-i"
duration_sec: 10
packet_sizes: [64]
""").load_case()
        self.assertIn("eal_args", str(ctx.exception))

    def test_missing_top_level_key_names_it(self):
        with self.assertRaises(ConfigError) as ctx:
            TempYaml("description: desc\n").load_case()
        self.assertIn("arg_groups", str(ctx.exception))

    def test_unknown_top_level_key_names_it(self):
        with self.assertRaises(ConfigError) as ctx:
            TempYaml(VALID_CASE + "extra_key: 1\n").load_case()
        self.assertIn("extra_key", str(ctx.exception))

    def test_unknown_group_key_names_it(self):
        with self.assertRaises(ConfigError) as ctx:
            TempYaml("""
description: desc
arg_groups:
  - eal_args: "-a 0000:05:00.0"
    testpmd_args: "-i"
    bogus: true
duration_sec: 10
packet_sizes: [64]
""").load_case()
        self.assertIn("bogus", str(ctx.exception))

    def test_empty_packet_sizes_raises(self):
        with self.assertRaises(ConfigError) as ctx:
            TempYaml("""
description: desc
arg_groups:
  - eal_args: "-a 0000:05:00.0"
    testpmd_args: "-i"
duration_sec: 10
packet_sizes: []
""").load_case()
        self.assertIn("packet_sizes", str(ctx.exception))

    def test_empty_arg_groups_raises(self):
        with self.assertRaises(ConfigError) as ctx:
            TempYaml("""
description: desc
arg_groups: []
duration_sec: 10
packet_sizes: [64]
""").load_case()
        self.assertIn("arg_groups", str(ctx.exception))

    def test_non_positive_duration_raises(self):
        with self.assertRaises(ConfigError) as ctx:
            TempYaml("""
description: desc
arg_groups:
  - eal_args: "-a 0000:05:00.0"
    testpmd_args: "-i"
duration_sec: 0
packet_sizes: [64]
""").load_case()
        self.assertIn("duration_sec", str(ctx.exception))

    def test_multiple_arg_groups(self):
        cfg = TempYaml("""
description: two groups
arg_groups:
  - eal_args: "-a 0000:05:00.0"
    testpmd_args: "-i"
  - eal_args: "-a 0000:05:00.0 -a 0000:06:00.0"
    testpmd_args: "-i --txd=2048"
duration_sec: 5
packet_sizes: [64]
""").load_case()
        self.assertEqual(len(cfg.arg_groups), 2)
        self.assertEqual(cfg.arg_groups[1].testpmd_args, "-i --txd=2048")


class TestGlobalConfig(unittest.TestCase):

    def test_valid_global_yaml(self):
        gcfg = TempYaml(VALID_GLOBAL).load_global()
        self.assertEqual(gcfg.dut.ip, "192.168.1.10")
        self.assertEqual(gcfg.dut.username, "root")
        self.assertIsNone(gcfg.dut.password)    
        self.assertIsNone(gcfg.dut.testpmd_path)
        self.assertEqual(gcfg.dut.pcie_addrs,
                         ["0000:05:00.0", "0000:06:00.0"])
        self.assertEqual(gcfg.tester.ip, "192.168.1.20")
        self.assertEqual(gcfg.tester.pktgen_cmd,
                         "./pktgen -l 1-3 -n 4 -- -P -m '[1:2].0, [2:3].1'")

    def test_password_kept_when_set(self):
        gcfg = TempYaml("""
dut:
  ip: 1.2.3.4
  username: root
  password: secret
  pcie_addrs: ["0000:05:00.0", "0000:06:00.0"]
tester:
  ip: 5.6.7.8
  username: root
  pktgen_cmd: "./pktgen"
""").load_global()
        self.assertEqual(gcfg.dut.password, "secret")
        self.assertIsNone(gcfg.tester.password)

    def test_pcie_addrs_must_be_two(self):
        with self.assertRaises(ConfigError) as ctx:
            TempYaml("""
dut:
  ip: 1.2.3.4
  username: root
  pcie_addrs: ["0000:05:00.0"]
tester:
  ip: 5.6.7.8
  username: root
  pktgen_cmd: "./pktgen"
""").load_global()
        self.assertIn("pcie_addrs", str(ctx.exception))

    def test_single_port_defaults_to_zero(self):
        gcfg = TempYaml(VALID_GLOBAL).load_global()
        self.assertEqual(gcfg.dut.single_port, 0)

    def test_single_port_parsed_when_set(self):
        gcfg = TempYaml("""
dut:
  ip: 1.2.3.4
  username: root
  pcie_addrs: ["0000:05:00.0", "0000:06:00.0"]
  single_port: 1
tester:
  ip: 5.6.7.8
  username: root
  pktgen_cmd: "./pktgen"
""").load_global()
        self.assertEqual(gcfg.dut.single_port, 1)

    def test_single_port_out_of_range_raises(self):
        with self.assertRaises(ConfigError) as ctx:
            TempYaml("""
dut:
  ip: 1.2.3.4
  username: root
  pcie_addrs: ["0000:05:00.0", "0000:06:00.0"]
  single_port: 2
tester:
  ip: 5.6.7.8
  username: root
  pktgen_cmd: "./pktgen"
""").load_global()
        self.assertIn("single_port", str(ctx.exception))

    def test_single_port_non_integer_raises(self):
        with self.assertRaises(ConfigError) as ctx:
            TempYaml("""
dut:
  ip: 1.2.3.4
  username: root
  pcie_addrs: ["0000:05:00.0", "0000:06:00.0"]
  single_port: "0"
tester:
  ip: 5.6.7.8
  username: root
  pktgen_cmd: "./pktgen"
""").load_global()
        self.assertIn("single_port", str(ctx.exception))

    def test_missing_dut_key_raises(self):
        with self.assertRaises(ConfigError) as ctx:
            TempYaml("""
tester:
  ip: 5.6.7.8
  username: root
  pktgen_cmd: "./pktgen"
""").load_global()
        self.assertIn("dut", str(ctx.exception))

    def test_unknown_dut_key_names_it(self):
        with self.assertRaises(ConfigError) as ctx:
            TempYaml("""
dut:
  ip: 1.2.3.4
  username: root
  pcie_addrs: ["0000:05:00.0", "0000:06:00.0"]
  bogus: 1
tester:
  ip: 5.6.7.8
  username: root
  pktgen_cmd: "./pktgen"
""").load_global()
        self.assertIn("bogus", str(ctx.exception))

    def test_missing_tester_pktgen_cmd_raises(self):
        with self.assertRaises(ConfigError) as ctx:
            TempYaml("""
dut:
  ip: 1.2.3.4
  username: root
  pcie_addrs: ["0000:05:00.0", "0000:06:00.0"]
tester:
  ip: 5.6.7.8
  username: root
""").load_global()
        self.assertIn("pktgen_cmd", str(ctx.exception))

    def test_missing_file_raises(self):
        with self.assertRaises(ConfigError):
            load_global("/nonexistent/global.yaml")

    def test_lua_port_defaults_to_none(self):
        gcfg = TempYaml(VALID_GLOBAL).load_global()
        self.assertIsNone(gcfg.tester.pktgen_lua_port)

    def test_lua_port_parsed_when_set(self):
        gcfg = TempYaml("""
dut:
  ip: 1.2.3.4
  username: root
  pcie_addrs: ["0000:05:00.0", "0000:06:00.0"]
tester:
  ip: 5.6.7.8
  username: root
  pktgen_cmd: "./pktgen -l 1-3 -n 4 -- -P -g 0.0.0.0:22022"
  pktgen_lua_port: 22022
""").load_global()
        self.assertEqual(gcfg.tester.pktgen_lua_port, 22022)

    def test_lua_port_out_of_range_raises(self):
        for bad in (0, 65536):
            with self.assertRaises(ConfigError) as ctx:
                TempYaml("""
dut:
  ip: 1.2.3.4
  username: root
  pcie_addrs: ["0000:05:00.0", "0000:06:00.0"]
tester:
  ip: 5.6.7.8
  username: root
  pktgen_cmd: "./pktgen"
  pktgen_lua_port: %d
""" % bad).load_global()
            self.assertIn("pktgen_lua_port", str(ctx.exception))

    def test_lua_port_non_integer_raises(self):
        with self.assertRaises(ConfigError) as ctx:
            TempYaml("""
dut:
  ip: 1.2.3.4
  username: root
  pcie_addrs: ["0000:05:00.0", "0000:06:00.0"]
tester:
  ip: 5.6.7.8
  username: root
  pktgen_cmd: "./pktgen"
  pktgen_lua_port: "22022"
""").load_global()
        self.assertIn("pktgen_lua_port", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
