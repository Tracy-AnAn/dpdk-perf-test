"""Case registry.

Layering rule: this module (and cases/*) must not import ssh/paramiko, so
`main.py --list` works on a machine without paramiko installed.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, List, Literal

FWD_MODES = ("rxonly", "txonly", "io")
TX_SIDES = ("tester", "dut")
PORT_COUNTS = (1, 2)


@dataclass
class CaseSpec:
    id: str
    fwd_mode: Literal["rxonly", "txonly", "io"]
    tx_side: Literal["tester", "dut"]
    ports: Literal[1, 2]


_REGISTRY: Dict[str, CaseSpec] = {}


def register_case(spec: CaseSpec) -> None:
    if not isinstance(spec, CaseSpec):
        raise TypeError("register_case expects a CaseSpec, got %r" % (spec,))
    if spec.id in _REGISTRY:
        raise ValueError("duplicate case id: %s" % spec.id)
    if spec.fwd_mode not in FWD_MODES:
        raise ValueError("unknown fwd_mode %r for case %s (valid: %s)"
                         % (spec.fwd_mode, spec.id, ", ".join(FWD_MODES)))
    if spec.tx_side not in TX_SIDES:
        raise ValueError("unknown tx_side %r for case %s (valid: %s)"
                         % (spec.tx_side, spec.id, ", ".join(TX_SIDES)))
    if spec.ports not in PORT_COUNTS:
        raise ValueError("ports must be 1 or 2 for case %s, got %r"
                         % (spec.id, spec.ports))
    _REGISTRY[spec.id] = spec


def get_case(case_id: str) -> CaseSpec:
    if case_id not in _REGISTRY:
        raise KeyError("unknown case id: %s (valid: %s)"
                       % (case_id, ", ".join(all_cases())))
    return _REGISTRY[case_id]


def all_cases() -> List[str]:
    return sorted(_REGISTRY)
