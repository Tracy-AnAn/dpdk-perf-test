"""YAML config loading and validation.

Two config kinds:
- global.yaml -> GlobalConfig (DUT + tester connection info)
- config/cases/caseN.yaml -> CaseConfig (per-case testpmd args, duration, sizes)

Validation is structural only. Cross-field rules that need the case spec
(e.g. the 46-byte tx floor) live in common.runner.
"""
from __future__ import annotations

import numbers
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

import yaml


class ConfigError(Exception):
    """Raised when a config file is missing, malformed or incomplete."""


@dataclass
class DutConfig:
    ip: str
    username: str
    password: Optional[str] = None      # None -> key-based auth
    testpmd_path: Optional[str] = None  # None -> bare "dpdk-testpmd"
    pcie_addrs: List[str] = field(default_factory=list)
    # index into pcie_addrs: which port single-port cases (ports=1) use
    single_port: int = 0


@dataclass
class TesterConfig:
    ip: str
    username: str
    password: Optional[str] = None
    pktgen_cmd: str = ""
    # TCP port of pktgen's Lua socket (-g); None -> blind CLI over the pty
    pktgen_lua_port: Optional[int] = None


@dataclass
class ArgGroup:
    eal_args: str
    testpmd_args: str
    testpmd_cmds: List[str] = field(default_factory=list)


@dataclass
class CaseConfig:
    description: str
    arg_groups: List[ArgGroup]
    duration_sec: float
    packet_sizes: List[int]


@dataclass
class GlobalConfig:
    dut: DutConfig
    tester: TesterConfig


def _load_yaml(path: str) -> Any:
    try:
        with open(path, "r", encoding="utf-8") as fh:
            return yaml.safe_load(fh)
    except OSError as exc:
        raise ConfigError("cannot read config file %s: %s" % (path, exc))
    except yaml.YAMLError as exc:
        raise ConfigError("invalid YAML in %s: %s" % (path, exc))


def _require(mapping: Dict[str, Any], key: str, where: str) -> Any:
    if key not in mapping:
        raise ConfigError("missing required key '%s' in %s" % (key, where))
    return mapping[key]


def _forbid_unknown(mapping: Dict[str, Any], allowed: List[str], where: str) -> None:
    for key in mapping:
        if key not in allowed:
            raise ConfigError("unknown key '%s' in %s (allowed: %s)"
                              % (key, where, ", ".join(allowed)))


def _empty_to_none(value: Optional[str]) -> Optional[str]:
    if value is None or value == "":
        return None
    return value


def _as_str(value: Any, key: str, where: str, allow_empty: bool = False) -> str:
    if not isinstance(value, str):
        raise ConfigError("key '%s' in %s must be a string" % (key, where))
    if not allow_empty and not value.strip():
        raise ConfigError("key '%s' in %s must not be empty" % (key, where))
    return value


def _as_int(value: Any, key: str, where: str) -> int:
    if isinstance(value, bool) or not isinstance(value, numbers.Real):
        raise ConfigError("key '%s' in %s must be an integer" % (key, where))
    ivalue = int(value)
    if ivalue != value:
        raise ConfigError("key '%s' in %s must be an integer" % (key, where))
    return ivalue


def load_global(path: str) -> GlobalConfig:
    data = _load_yaml(path)
    if not isinstance(data, dict):
        raise ConfigError("top level of %s must be a mapping" % path)

    dut = _require(data, "dut", path)
    tester = _require(data, "tester", path)
    if not isinstance(dut, dict) or not isinstance(tester, dict):
        raise ConfigError("'dut' and 'tester' in %s must be mappings" % path)

    _forbid_unknown(dut, ["ip", "username", "password", "testpmd_path",
                          "pcie_addrs", "single_port"],
                    "dut section of %s" % path)
    _forbid_unknown(tester, ["ip", "username", "password", "pktgen_cmd",
                             "pktgen_lua_port"],
                    "tester section of %s" % path)

    pcie_raw = _require(dut, "pcie_addrs", "dut section of %s" % path)
    if not isinstance(pcie_raw, list) or len(pcie_raw) != 2:
        raise ConfigError("key 'pcie_addrs' in dut section of %s must be a "
                          "list of exactly 2 PCI addresses" % path)
    pcie_addrs = [_as_str(addr, "pcie_addrs", "dut section of %s" % path)
                  for addr in pcie_raw]

    single_port = _as_int(dut.get("single_port", 0), "single_port",
                          "dut section of %s" % path)
    if not 0 <= single_port < len(pcie_addrs):
        raise ConfigError(
            "key 'single_port' in dut section of %s must be an index into "
            "pcie_addrs (0..%d), got %d"
            % (path, len(pcie_addrs) - 1, single_port))

    dut_cfg = DutConfig(
        ip=_as_str(_require(dut, "ip", "dut section of %s" % path), "ip",
                   "dut section of %s" % path),
        username=_as_str(_require(dut, "username", "dut section of %s" % path),
                         "username", "dut section of %s" % path),
        password=_empty_to_none(dut.get("password")),
        testpmd_path=_empty_to_none(dut.get("testpmd_path")),
        pcie_addrs=pcie_addrs,
        single_port=single_port,
    )
    lua_port_raw = tester.get("pktgen_lua_port")
    if lua_port_raw is None:
        lua_port = None
    else:
        lua_port = _as_int(lua_port_raw, "pktgen_lua_port",
                           "tester section of %s" % path)
        if not 0 < lua_port < 65536:
            raise ConfigError(
                "key 'pktgen_lua_port' in tester section of %s must be a "
                "TCP port in 1..65535, got %d" % (path, lua_port))

    tester_cfg = TesterConfig(
        ip=_as_str(_require(tester, "ip", "tester section of %s" % path), "ip",
                   "tester section of %s" % path),
        username=_as_str(_require(tester, "username",
                                  "tester section of %s" % path),
                         "username", "tester section of %s" % path),
        password=_empty_to_none(tester.get("password")),
        pktgen_cmd=_as_str(_require(tester, "pktgen_cmd",
                                    "tester section of %s" % path),
                           "pktgen_cmd", "tester section of %s" % path),
        pktgen_lua_port=lua_port,
    )
    return GlobalConfig(dut=dut_cfg, tester=tester_cfg)


def load_case(path: str) -> CaseConfig:
    data = _load_yaml(path)
    if not isinstance(data, dict):
        raise ConfigError("top level of %s must be a mapping" % path)
    _forbid_unknown(data, ["description", "arg_groups", "duration_sec",
                           "packet_sizes"], path)

    description = _as_str(_require(data, "description", path), "description",
                          path)

    groups_raw = _require(data, "arg_groups", path)
    if not isinstance(groups_raw, list) or not groups_raw:
        raise ConfigError("key 'arg_groups' in %s must be a non-empty list"
                          % path)
    arg_groups: List[ArgGroup] = []
    for idx, group in enumerate(groups_raw):
        where = "arg_groups[%d] of %s" % (idx, path)
        if not isinstance(group, dict):
            raise ConfigError("%s must be a mapping" % where)
        _forbid_unknown(group, ["eal_args", "testpmd_args", "testpmd_cmds"],
                        where)
        cmds_raw = group.get("testpmd_cmds", [])
        if not isinstance(cmds_raw, list) or any(
                not isinstance(c, str) for c in cmds_raw):
            raise ConfigError("key 'testpmd_cmds' in %s must be a list of "
                              "strings" % where)
        arg_groups.append(ArgGroup(
            eal_args=_as_str(_require(group, "eal_args", where), "eal_args",
                             where),
            testpmd_args=_as_str(_require(group, "testpmd_args", where),
                                 "testpmd_args", where),
            testpmd_cmds=list(cmds_raw),
        ))

    duration_raw = _require(data, "duration_sec", path)
    if isinstance(duration_raw, bool) or not isinstance(duration_raw,
                                                        numbers.Real):
        raise ConfigError("key 'duration_sec' in %s must be a number" % path)
    if duration_raw <= 0:
        raise ConfigError("key 'duration_sec' in %s must be > 0" % path)

    sizes_raw = _require(data, "packet_sizes", path)
    if not isinstance(sizes_raw, list) or not sizes_raw:
        raise ConfigError("key 'packet_sizes' in %s must be a non-empty list"
                          % path)
    packet_sizes = [_as_int(size, "packet_sizes", path) for size in sizes_raw]

    return CaseConfig(description=description, arg_groups=arg_groups,
                      duration_sec=float(duration_raw),
                      packet_sizes=packet_sizes)
