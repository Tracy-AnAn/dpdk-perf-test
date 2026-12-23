"""Case package. Discovery is by filename so adding case7.py needs no edit
here. Layering: these modules import only common.registry (config-level, no
ssh/paramiko)."""
from __future__ import annotations

import importlib
import pkgutil


def register_all() -> None:
    """Import every case*.py sibling so each module registers its CaseSpec."""
    for _info in sorted(pkgutil.iter_modules(__path__), key=lambda m: m.name):
        if _info.name.startswith("case"):
            importlib.import_module("." + _info.name, __package__)
