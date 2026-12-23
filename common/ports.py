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
