"""Result artifacts: JSON, raw logs and a markdown summary per case run.

Layout under the result root (--result, default ./result):
    <root>/<YYYYmmdd-HHMMSS>/result.json          (one dir per invocation)
                              /<case_id>/summary.md
                              /stats_samples.log
                              /session_dut.log
                              /session_tester.log
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List

# 25GE line rate (see SRS topology).
LINE_RATE_BPS = 25e9
# 8B preamble+start-of-frame + 12B inter-frame gap count against the wire.
WIRE_OVERHEAD_BYTES = 20

# AIM/xq210a xstats drop counters tracked per size, and the NIC-level total
# receive counter used as the drop-ratio denominator.
# Entries: (xstats key, summary-row field, short label).
DROP_COUNTERS = (
    ("rx_dma_missed_pkt", "dma_missed_pkt", "dma_missed"),
    ("pwc_rmac_full_drop", "rmac_full_drop", "rmac_full"),
    ("pwc_rmac_half_drop", "rmac_half_drop", "rmac_half"),
)
RX_PKTS_NIC_KEY = "rx_pkts.nic"


def line_rate_pct(pps: float, packet_size: int) -> float:
    """Percent of 25GE line rate occupied by this packet stream."""
    wire_bps = float(pps) * (packet_size + WIRE_OVERHEAD_BYTES) * 8
    return wire_bps / LINE_RATE_BPS * 100.0


class ResultWriter(object):
    """Write artifacts for one case run into its case directory."""

    def __init__(self, dir_: Path):
        self.dir_ = Path(dir_)

    def _target(self, name: str) -> Path:
        return self.dir_ / name

    def write_json(self, obj: Any, name: str) -> Path:
        path = self._target(name)
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(obj, fh, indent=2, ensure_ascii=False)
        return path

    def write_text(self, text: str, name: str) -> Path:
        path = self._target(name)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)
        return path

    def append_text(self, text: str, name: str) -> Path:
        path = self._target(name)
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(text)
        return path

    def write_summary(self, case_id: str, cfg_description: str,
                      groups_summary: List[Dict[str, Any]],
                      path: Path) -> Path:
        """Render summary.md.

        groups_summary rows: {"group": int, "size": int, "port": int,
        "pps": float, "mbps": float, plus optional per-port drop counters
        "dma_missed_pkt" / "rmac_full_drop" / "rmac_half_drop" and the
        "rx_pkts_nic" denominator}. line_rate_pct is computed here from
        pps + size so the formula lives in exactly one place; drop ratios
        are counter / rx_pkts.nic, computed here the same way.
        """
        path = Path(path)
        lines = [
            "# %s" % case_id,
            "",
            "%s" % cfg_description,
            "",
            "| group | size (B) | port | pps | Mbit/s | line rate (%) | "
            "dma_missed | rmac_full | rmac_half | dma% | rmac_full% | "
            "rmac_half% |",
            "|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
        ]
        for row in groups_summary:
            pct = line_rate_pct(row["pps"], row["size"])
            denom = row.get("rx_pkts_nic", 0) or 0
            ratio_cells = []
            for _xkey, row_key, _short in DROP_COUNTERS:
                value = row.get(row_key, 0) or 0
                ratio = (value / denom * 100.0) if denom else None
                ratio_cells.append("%.4f%%" % ratio if ratio is not None
                                   else "-")
            lines.append(
                "| %d | %d | %d | %.2f | %.3f | %.4f | %d | %d | %d | %s |"
                " %s | %s |"
                % (row["group"], row["size"], row["port"],
                   row["pps"], row["mbps"], pct,
                   row.get("dma_missed_pkt", 0) or 0,
                   row.get("rmac_full_drop", 0) or 0,
                   row.get("rmac_half_drop", 0) or 0,
                   ratio_cells[0], ratio_cells[1], ratio_cells[2]))
        lines.append("")
        lines.append("- line rate denominator: 25 Gbit/s (25GE)")
        lines.append("- wire bytes per packet: size + 20 "
                     "(8B preamble/SFD + 12B inter-frame gap)")
        lines.append("- 丢包率分母: rx_pkts.nic（NIC 层总收包）")
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("\n".join(lines) + "\n")
        return path
