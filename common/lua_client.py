"""TCP client for pktgen's socket+Lua REPL (pktgen -g <host>:<port>).

The REPL is a plain line protocol: each client line is one Lua chunk,
read with fgets on the socket's FILE*. The server never emits a prompt
and never signals completion, so every command travels with a trailing
sentinel print and the reply is whatever lines arrive before the exact
sentinel line. A leading "=" turns a line into "return <expr>" and the
REPL prints the resulting value back, which is how counters are read
(read_int). Launching pktgen itself stays with CliSession: the process
still needs its own pty.
"""
from __future__ import annotations

import re
import socket
import time
from typing import List, Optional

# appended to every command; the reply for that command ends when a line
# consisting of exactly this string arrives
LUA_DONE = "__PKTGEN_LUA_DONE__"


class PktgenLuaError(Exception):
    """The pktgen Lua socket is unreachable or broke its line protocol."""


class PktgenLuaClient(object):
    """Drive pktgen over its TCP Lua REPL.

    Duck-types the CliSession surface the runner uses for pktgen
    (start/cmd/quit, plus transcript for session_tester.log).
    """

    def __init__(self, host: str, port: int, timeout: float = 10.0):
        self._host = host
        self._port = port
        self._timeout = timeout
        self._sock: Optional[socket.socket] = None
        self._buf = b""
        self._log: List[str] = []

    def start(self) -> "PktgenLuaClient":
        """Connect to the REPL.

        ECONNREFUSED is retried within the timeout window: pktgen only
        accepts connections once its socket thread is up, which can lag
        the process launch.
        """
        deadline = time.monotonic() + self._timeout
        while True:
            remaining = max(0.05, deadline - time.monotonic())
            try:
                sock = socket.create_connection((self._host, self._port),
                                                timeout=remaining)
            except OSError as exc:
                if isinstance(exc, ConnectionRefusedError) \
                        and time.monotonic() < deadline:
                    time.sleep(0.2)
                    continue
                raise PktgenLuaError(
                    "cannot connect to pktgen Lua socket %s:%d: %s"
                    % (self._host, self._port, exc))
            sock.settimeout(self._timeout)
            try:
                sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            except OSError:
                pass  # advisory latency tweak only
            self._sock = sock
            return self

    def cmd(self, line: str) -> str:
        """Send one Lua chunk; return the output before the sentinel.

        The sentinel travels through io.write plus io.stdout:flush() on
        purpose: Lua 5.3+ print() and the "=expr" reply path write to the
        process stdout (the pty here), while io.write goes through the
        registry FILE that _socket_open's dup2 lands on the client
        socket. The screen repaint stream may interleave garbage before
        the sentinel; the sentinel line itself is exact and terminates
        the read.
        """
        if self._sock is None:
            raise PktgenLuaError("PktgenLuaClient not started (%s:%d)"
                                 % (self._host, self._port))
        payload = '%s\nio.write("%s\\n") io.stdout:flush()\n' % (line, LUA_DONE)
        try:
            self._sock.sendall(payload.encode("utf-8"))
            output = self._read_to_sentinel()
        except OSError as exc:
            raise PktgenLuaError(
                "command %r on %s:%d failed: %s; last output: %r"
                % (line, self._host, self._port, exc, self._tail()))
        self._log.append(">>> %s\n%s" % (line, output + "\n" if output
                                         else ""))
        return output

    def read_int(self, expr: str) -> Optional[int]:
        """Evaluate expr and return its integer value, or None when the
        value is not a plain integer.

        The value travels as a "RESULT=" line flushed through io.write,
        which keeps it immune to the screen repaint digits that can
        otherwise land inside the reply.
        """
        payload = ('io.write("RESULT=", tostring(%s), "\\n") '
                   'io.stdout:flush()' % expr)
        text = self.cmd(payload)
        for line in text.split("\n"):
            if line.startswith("RESULT="):
                value = line[len("RESULT="):].strip()
                if re.fullmatch(r"-?\d+", value):
                    return int(value)
                return None
        return None

    def quit(self) -> None:
        """Ask pktgen to exit and close the socket; best effort and
        idempotent.

        pktgen.quit() tears the process down before the sentinel print
        for it runs, so the protocol error that causes is expected and
        swallowed here.
        """
        if self._sock is None:
            return
        try:
            self.cmd("pktgen.quit()")
        except Exception:
            pass
        self.close()

    def close(self) -> None:
        if self._sock is None:
            return
        try:
            self._sock.close()
        except OSError:
            pass
        self._sock = None
        self._buf = b""

    def transcript(self) -> str:
        return "".join(self._log)

    def _read_to_sentinel(self) -> str:
        lines: List[str] = []
        while True:
            nl = self._buf.find(b"\n")
            if nl < 0:
                try:
                    chunk = self._sock.recv(4096)
                except OSError as exc:
                    raise PktgenLuaError(
                        "read on %s:%d failed: %s; last output: %r"
                        % (self._host, self._port, exc, self._tail(lines)))
                if not chunk:
                    raise PktgenLuaError(
                        "connection to %s:%d closed before the sentinel "
                        "line; last output: %r"
                        % (self._host, self._port, self._tail(lines)))
                self._buf += chunk
                continue
            raw, self._buf = self._buf[:nl], self._buf[nl + 1:]
            text = raw.decode("utf-8", "replace").rstrip("\r")
            if text == LUA_DONE:
                return "\n".join(lines)
            lines.append(text)

    @staticmethod
    def _tail(lines: List[str]) -> str:
        return "\n".join(lines)[-200:]
