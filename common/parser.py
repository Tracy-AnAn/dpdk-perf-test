"""Parsers for dpdk-testpmd console output.

All parsers are best-effort: unknown or garbled input yields an empty dict
or missing keys, never an exception.
"""
from __future__ import annotations

import re
from typing import Dict

# "###### NIC statistics for port 0 ######"
_PORT_HEADER_RE = re.compile(r"NIC statistics for port\s+(\d+)")
# "  RX-packets: 12345678   RX-missed: 0   RX-bytes: 789"  (labels share a
# line in real testpmd output, so the pattern must not anchor at all)
_LABEL_INT_RE_TMPL = r"%s\s*:\s*(-?[\d,]+(?:\.\d+)?)"


def _to_number(text: str):
    text = text.replace(",", "")
    try:
        value = float(text)
    except ValueError:
        return None
    if value.is_integer():
        return int(value)
    return value


def _parse_label(chunk: str, label: str):
    # IGNORECASE: counter labels are upper case ("RX-packets") but the
    # throughput section mixes case ("Rx-pps"), and spellings vary between
    # DPDK releases.
    regex = re.compile(_LABEL_INT_RE_TMPL % re.escape(label),
                       re.MULTILINE | re.IGNORECASE)
    match = regex.search(chunk)
    if not match:
        return None
    return _to_number(match.group(1))


def _split_by_port(text: str, header_re) -> Dict[int, str]:
    """Split output into {port_index: chunk} keyed by header matches.

    Everything before the first header is dropped; each chunk extends to the
    next header (so a trailing 'Throughput' or aggregate section stays with
    its port).
    """
    chunks: Dict[int, str] = {}
    matches = list(header_re.finditer(text))
    for idx, match in enumerate(matches):
        end = matches[idx + 1].start() if idx + 1 < len(matches) else len(text)
        chunks[int(match.group(1))] = text[match.start():end]
    return chunks


def parse_port_stats(text: str) -> Dict[int, dict]:
    """Parse `show port stats all` output.

    Per port: rx_packets, tx_packets, rx_bytes, tx_bytes, rx_errors,
    rx_missed, rx_nombuf, tx_errors, and (when the 'Throughput (since last
    show)' section is present) rx_pps_reported, rx_bps_reported,
    tx_pps_reported, tx_bps_reported.
    """
    result: Dict[int, dict] = {}
    if not text:
        return result
    try:
        for port, chunk in _split_by_port(text, _PORT_HEADER_RE).items():
            stats = {}
            wanted = [
                ("RX-packets", "rx_packets"),
                ("TX-packets", "tx_packets"),
                ("RX-bytes", "rx_bytes"),
                ("TX-bytes", "tx_bytes"),
                ("RX-errors", "rx_errors"),
                ("RX-missed", "rx_missed"),
                ("RX-nombuf", "rx_nombuf"),
                ("TX-errors", "tx_errors"),
                # Throughput section uses the same label style; the keys are
                # disambiguated below by section.
            ]
            # Real testpmd prints the throughput labels as "Rx-pps"
            # (mixed case), unlike the upper-case counter labels.
            thru_split = re.split(r"Throughput\s+\(since last show\)", chunk)
            counters_part = thru_split[0]
            throughput_part = thru_split[1] if len(thru_split) > 1 else ""
            for label, key in wanted:
                value = _parse_label(counters_part, label)
                if value is not None:
                    stats[key] = value
            for label, key in [("Rx-pps", "rx_pps_reported"),
                               ("Rx-bps", "rx_bps_reported"),
                               ("Tx-pps", "tx_pps_reported"),
                               ("Tx-bps", "tx_bps_reported")]:
                value = _parse_label(throughput_part, label)
                if value is not None:
                    stats[key] = value
            if stats:
                result[port] = stats
    except Exception:
        return {}
    return result


_FWD_HEADER_RE = re.compile(r"Forward statistics for port\s+(\d+)")


def parse_fwd_stats(text: str) -> Dict[int, dict]:
    """Parse `show fwd stats all` output.

    Per port: rx_packets, tx_packets, tx_dropped plus the reported pps
    (rx_pps, tx_pps) when the throughput section is present. The aggregate
    'Accumulated forward statistics for all ports' block is ignored because
    it carries no port number.
    """
    result: Dict[int, dict] = {}
    if not text:
        return result
    try:
        text = re.split(r"Accumulated forward statistics", text)[0]
        for port, chunk in _split_by_port(text, _FWD_HEADER_RE).items():
            stats = {}
            for label, key in [("RX-packets", "rx_packets"),
                               ("TX-packets", "tx_packets"),
                               ("TX-dropped", "tx_dropped")]:
                value = _parse_label(chunk, label)
                if value is not None:
                    stats[key] = value
            for label, key in [("Rx-pps", "rx_pps"), ("Tx-pps", "tx_pps")]:
                value = _parse_label(chunk, label)
                if value is not None:
                    stats[key] = value
            if stats:
                result[port] = stats
    except Exception:
        return {}
    return result


_XSTATS_HEADER_RE = re.compile(r"statistics for port\s+(\d+)")
_XSTATS_LINE_RE = re.compile(r"^\s*([A-Za-z0-9_.\-/]+)\s*:\s*(-?\d+)\s*$",
                             re.MULTILINE)


def parse_xstats(text: str) -> Dict[int, dict]:
    """Parse `show port xstats all` output: {port: {name: value}}."""
    result: Dict[int, dict] = {}
    if not text:
        return result
    try:
        for port, chunk in _split_by_port(text, _XSTATS_HEADER_RE).items():
            stats = {match.group(1): int(match.group(2))
                     for match in _XSTATS_LINE_RE.finditer(chunk)}
            if stats:
                result[port] = stats
    except Exception:
        return {}
    return result
