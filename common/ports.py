"""Resolve which DUT ports an eal_args string uses.

Topology assumption (see SRS): tester port i <-> DUT port i, where the DUT
port index is its position in DutConfig.pcie_addrs. Single-port cases use
this to tell pktgen which tester port should send.
"""
from __future__ import annotations

import re
from typing import List

# -a / --allow (newer EAL), -w / --pci-whitelist (legacy EAL).
# Accept both "-a 0000:05:00.0" and "-a=0000:05:00.0" spellings.
_ALLOW_RE = re.compile(
    r"(?:^|\s)(?:-a|-w|--allow|--pci-whitelist)[= ](\S+)")


def resolve_ports(eal_args: str, pcie_addrs: List[str]) -> List[int]:
    """Return the pcie_addrs indices used by eal_args, in order of appearance.

    A token like "-a 0000:05:00.0,representers=1" is stripped at the comma.
    If no -a/-w token is present, every port is in use.
    Raises ValueError naming any PCI address not found in pcie_addrs.
    """
    found = []
    for match in _ALLOW_RE.finditer(eal_args or ""):
        token = match.group(1)
        pci = token.split(",", 1)[0].strip()
        if pci not in pcie_addrs:
            raise ValueError(
                "eal_args references PCI address %s which is not in the "
                "configured pcie_addrs %s" % (pci, pcie_addrs))
        found.append(pcie_addrs.index(pci))
    if not found:
        return list(range(len(pcie_addrs)))
    return found


def mentions_ports(eal_args: str) -> bool:
    """True when eal_args carries its own -a/-w/--allow/--pci-whitelist."""
    return bool(_ALLOW_RE.search(eal_args or ""))


def select_ports(spec_ports: int, pcie_addrs: List[str],
                 single_port: int) -> List[int]:
    """pcie_addrs indices a case with spec_ports ports runs on.

    1 port -> [single_port]; 2 ports -> every addr in order. Raises
    ValueError when single_port is out of range for pcie_addrs.
    """
    if spec_ports == 1:
        if not 0 <= single_port < len(pcie_addrs):
            raise ValueError(
                "dut.single_port %d is out of range for pcie_addrs %s "
                "(valid indices 0..%d)"
                % (single_port, pcie_addrs, len(pcie_addrs) - 1))
        return [single_port]
    return list(range(len(pcie_addrs)))


def eal_with_ports(eal_args: str, ports: List[int],
                   pcie_addrs: List[str]) -> str:
    """eal_args with the -a args for ports (pcie_addrs indices) appended."""
    return " ".join([eal_args] +
                    ["-a %s" % pcie_addrs[i] for i in ports])
