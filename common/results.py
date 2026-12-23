"""Result artifacts: JSON, raw logs and a markdown summary per case run.

Layout under the result root:
    <root>/<case_id>/<YYYYmmdd-HHMMSS>/result.json
                                       /summary.md
                                       /stats_samples.log
                                       /session_dut.log
                                       /session_tester.log
"""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

# 25GE line rate (see SRS topology).
LINE_RATE_BPS = 25e9
# 8B preamble+start-of-frame + 12B inter-frame gap count against the wire.
WIRE_OVERHEAD_BYTES = 20


def line_rate_pct(pps: float, packet_size: int) -> float:
    """Percent of 25GE line rate occupied by this packet stream."""
    wire_bps = float(pps) * (packet_size + WIRE_OVERHEAD_BYTES) * 8
    return wire_bps / LINE_RATE_BPS * 100.0


class ResultWriter(object):
    """Write artifacts for one case run into a timestamped directory."""

    def __init__(self, root: Path):
        self.root = Path(root)
        self._dir: Optional[Path] = None

    def case_dir(self, case_id: str) -> Path:
        stamp = time.strftime("%Y%m%d-%H%M%S")
        path = self.root / case_id / stamp
        path.mkdir(parents=True, exist_ok=True)
        self._dir = path
        return path

    def _target(self, name: str, dir_: Optional[Path]) -> Path:
        base = Path(dir_) if dir_ is not None else self._dir
        if base is None:
            raise RuntimeError("no case directory created yet "
                               "(call case_dir() or pass dir=)")
        return base / name

    def write_json(self, obj: Any, name: str,
                   dir_: Optional[Path] = None) -> Path:
        path = self._target(name, dir_)
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(obj, fh, indent=2, ensure_ascii=False)
        return path

    def write_text(self, text: str, name: str,
                   dir_: Optional[Path] = None) -> Path:
        path = self._target(name, dir_)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)
        return path

    def append_text(self, text: str, name: str,
                    dir_: Optional[Path] = None) -> Path:
        path = self._target(name, dir_)
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(text)
        return path

    def write_summary(self, case_id: str, cfg_description: str,
                      groups_summary: List[Dict[str, Any]],
                      path: Path) -> Path:
        """Render summary.md.

        groups_summary rows: {"group": int, "size": int, "port": int,
        "pps": float, "mbps": float}. line_rate_pct is computed here from
        pps + size so the formula lives in exactly one place.
        """
        path = Path(path)
        lines = [
            "# %s" % case_id,
            "",
            "%s" % cfg_description,
            "",
            "| group | size (B) | port | pps | Mbit/s | line rate (%) |",
            "|---:|---:|---:|---:|---:|---:|",
        ]
        for row in groups_summary:
            pct = line_rate_pct(row["pps"], row["size"])
            lines.append(
                "| %d | %d | %d | %.2f | %.3f | %.4f |"
                % (row["group"], row["size"], row["port"],
                   row["pps"], row["mbps"], pct))
        lines.append("")
        lines.append("- line rate denominator: 25 Gbit/s (25GE)")
        lines.append("- wire bytes per packet: size + 20 "
                     "(8B preamble/SFD + 12B inter-frame gap)")
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("\n".join(lines) + "\n")
        return path
