"""Parse pktgen's painted Main Page from a single redraw frame.

pktgen 24.10 has no textual stats command (the CLI only switches display
pages; the stats table is drawn with ANSI cursor addressing). The
framework triggers one redraw (`redisplay`) while traffic runs, captures
the fresh stream, and reconstructs the cells that matter here.
"""
from __future__ import annotations

import re
from typing import Any, Dict

# cursor-position escape followed by the cell text
_CUP_RE = re.compile(r"\x1b\[(\d+);(\d+)H([^\x1b]*)")
# rows of interest on the Main Page (1-based)
_ROW_FLAGS = 2     # "<port-id>:<flags>" per port column
_ROW_RX_PPS = 4    # "Pkts/s Rx"
_ROW_TX_PPS = 5    # "Pkts/s Tx"
_ROW_MBPS = 6      # "MBits/s Rx/Tx" as "rx/tx"
_ROW_RX_PKTS = 7   # "Total Rx Pkts"
_ROW_TX_PKTS = 8   # "Total Tx Pkts"


def _num(text: str):
    # pktgen paints counters with thousands separators ("42,000,833")
    text = text.strip().replace(",", "")
    if not text.isdigit():
        return None
    return int(text)


def _mbps_pair(text: str):
    parts = text.strip().split("/", 1)
    if len(parts) != 2:
        return None, None
    return _num(parts[0]), _num(parts[1])


def parse_main_page(frame: str) -> Dict[str, Any]:
    """Reconstruct one painted Main Page frame.

    Returns {"ports": {port_id: {"rx_pps", "tx_pps", "rx_pkts",
    "tx_pkts", "rx_mbps", "tx_mbps"}}}. The column -> port mapping comes
    from the row-2 "<id>:" labels so it follows the on-screen layout.
    Garbled or empty frames yield empty/missing fields, never an error.
    """
    cells: Dict[tuple, str] = {}
    for match in _CUP_RE.finditer(frame or ""):
        row, col = int(match.group(1)), int(match.group(2))
        cells[(row, col)] = match.group(3)

    def _cell(row: int, col: int) -> str:
        return cells.get((row, col), "")

    # port columns: row-2 cells like "   0:P------"
    port_cols = {}
    for (row, col), text in cells.items():
        if row != _ROW_FLAGS:
            continue
        m = re.match(r"\s*(\d+):", text)
        if m:
            port_cols[col] = int(m.group(1))

    ports: Dict[int, dict] = {}
    for col, pid in port_cols.items():
        rx_pps = _num(_cell(_ROW_RX_PPS, col))
        tx_pps = _num(_cell(_ROW_TX_PPS, col))
        rx_mbps, tx_mbps = _mbps_pair(_cell(_ROW_MBPS, col))
        ports[pid] = {
            "rx_pps": rx_pps,
            "tx_pps": tx_pps,
            "rx_pkts": _num(_cell(_ROW_RX_PKTS, col)),
            "tx_pkts": _num(_cell(_ROW_TX_PKTS, col)),
            "rx_mbps": rx_mbps,
            "tx_mbps": tx_mbps,
        }
    return {"ports": ports}
