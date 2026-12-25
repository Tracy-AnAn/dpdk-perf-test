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
    ("tx_host_drops", "tx_host_drops", "tx_host_drop"),
)
RX_PKTS_NIC_KEY = "rx_pkts.nic"
# NIC-layer receive-total key spellings differ per NIC generation:
# xq210a exposes rx_pkts.nic, xq2107 spells it rx_pkt.nic (with
# rx_pktok.nic as the good-packets variant).
RX_PKTS_NIC_KEYS = ("rx_pkts.nic", "rx_pkt.nic", "rx_pktok.nic")
# drop counters that get a ratio vs the receive total; tx_host_drops is
# tx-side and has no meaningful ratio against a receive denominator
RATIO_COUNTERS = ("rx_dma_missed_pkt", "pwc_rmac_full_drop",
                  "pwc_rmac_half_drop")


def rx_pkts_nic(xstats: Dict[str, Any]) -> int:
    """NIC-layer total received packets for any supported key spelling."""
    for key in RX_PKTS_NIC_KEYS:
        value = xstats.get(key)
        if value:
            return int(value)
    return 0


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
        "rx_pps"/"rx_mbps"/"tx_pps"/"tx_mbps"/"rx_line_rate_pct"/
        "tx_line_rate_pct": float, plus optional per-port drop counters
        keyed by the DROP_COUNTERS fields}. Drop ratios vs rx_pkts.nic
        live only in the HTML report.
        """
        path = Path(path)
        lines = [
            "# %s" % case_id,
            "",
            "%s" % cfg_description,
            "",
            "| group | size (B) | port | rx_pps | rx Mbit/s | rx 线速% | "
            "tx_pps | tx Mbit/s | tx 线速% | dma_missed | rmac_full | "
            "rmac_half | tx_host_drop |",
            "|" + "---:|" * 13,
        ]
        for row in groups_summary:
            lines.append(
                "| %d | %d | %d | %.2f | %.3f | %.4f | %.2f | %.3f "
                "| %.4f | %d | %d | %d | %d |"
                % (row["group"], row["size"], row["port"],
                   row["rx_pps"], row["rx_mbps"], row["rx_line_rate_pct"],
                   row["tx_pps"], row["tx_mbps"], row["tx_line_rate_pct"],
                   row.get("dma_missed_pkt", 0) or 0,
                   row.get("rmac_full_drop", 0) or 0,
                   row.get("rmac_half_drop", 0) or 0,
                   row.get("tx_host_drops", 0) or 0))
        lines.append("")
        lines.append("- line rate denominator: 25 Gbit/s (25GE)，"
                     "收发各自按该方向速率计算")
        lines.append("- wire bytes per packet: size + 20 "
                     "(8B preamble/SFD + 12B inter-frame gap)")
        lines.append("- 丢包计数占收包比（分母 rx_pkts.nic，xq2107 为 "
                     "rx_pkt.nic）见 HTML 报告")
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("\n".join(lines) + "\n")
        return path
