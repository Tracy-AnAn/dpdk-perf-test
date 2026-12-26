"""TCP client for pktgen's socket+Lua REPL (pktgen -g <host>:<port>).

The REPL is a plain line protocol: each client line is one Lua chunk,
read with fgets on the socket's FILE*. The server never emits a prompt
and never signals completion. Measured protocol facts on the lab build
(fd 1/2 dup2'd onto the client socket by the lua_socket.c patch):

- every input line is echoed to the socket (pushline's printf),
- print() reaches the socket (process stdout FILE),
- io.write() does NOT: it goes to Lua's default io.output, not the
  redirected stdout, so its bytes never land on the client socket.

Therefore the sentinel and the counter replies both travel via print().
The sentinel is built by string concatenation so its echo (which shows
the expression, not the value) can never match the sentinel itself.
The screen repaint thread shares fd 1 and its cursor-position escapes
carry no newline, so reply lines can arrive glued to repaint
fragments: the client matches the sentinel as a byte token anywhere in
the stream and parses RESULT= with a regex, never by line-start.
Launching pktgen itself stays with CliSession: the process still needs
its own pty.
"""
from __future__ import annotations

import re
import socket
import time
from typing import List, Optional

# appended to every command; the reply ends when this exact byte token
# appears anywhere in the stream. The Lua side prints it as
# print("__PKTGEN" .. "_LUA_DONE__") so the echoed command line cannot
# contain the concatenated token.
LUA_DONE = "__PKTGEN_LUA_DONE__"
_LUA_DONE_LINE = 'print("__PKTGEN" .. "_LUA_DONE__")'


class PktgenLuaError(Exception):
    """The pktgen Lua socket is unreachable or broke its line protocol."""


class PktgenLuaClient(object):
    """Drive pktgen over its TCP Lua REPL.

    Duck-types the CliSession surface the runner uses for pktgen
    (start/cmd/quit, plus transcript for session_tester.log).
    """

    # wall-clock bound per command; the screen repaint stream keeps the
    # socket busy so a per-recv idle timeout alone can never fire
    _CMD_TIMEOUT = 30.0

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

    def cmd(self, line: str, timeout: Optional[float] = None) -> str:
        """Send one Lua chunk; return the output before the sentinel.

        The sentinel travels via print() because io.write() never
        reaches the client socket (see module docstring). The reply may
        contain echoed command lines and screen repaint fragments; the
        sentinel token terminates the read wherever it lands.

        timeout is a wall-clock bound on the whole wait: with the screen
        repainting every second, per-recv idle timeouts never fire, so
        the deadline is checked against the total elapsed time instead.
        """
        if self._sock is None:
            raise PktgenLuaError("PktgenLuaClient not started (%s:%d)"
                                 % (self._host, self._port))
        payload = "%s\n%s\n" % (line, _LUA_DONE_LINE)
        try:
            self._sock.sendall(payload.encode("utf-8"))
            output = self._read_to_sentinel(
                self._CMD_TIMEOUT if timeout is None else float(timeout))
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

        The value travels as print("RESULT=" .. tostring(expr)): print
        reaches the client socket, io.write does not. The screen repaint
        stream can glue fragments onto the front of the reply line, so
        the token is matched anywhere in the text, not just at the start
        of a line.
        """
        payload = 'print("RESULT=" .. tostring(%s))' % expr
        text = self.cmd(payload)
        m = re.search(r"RESULT=(-?\d+)", text)
        return int(m.group(1)) if m else None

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
            self.cmd("pktgen.quit()", timeout=5.0)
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

    def _read_to_sentinel(self, timeout: float) -> str:
        """Consume bytes until the sentinel token appears anywhere in
        the stream.

        Line discipline would break here: the screen repaint thread
        shares fd 1 with print() and its cursor escapes carry no
        newline, so the token can arrive glued mid-line. Everything
        before the token is this command's output; whatever follows the
        sentinel's newline is kept for the next command.
        """
        token = LUA_DONE.encode("utf-8")
        deadline = time.monotonic() + timeout
        while True:
            idx = self._buf.find(token)
            if idx >= 0:
                out = self._buf[:idx]
                rest = self._buf[idx + len(token):]
                nl = rest.find(b"\n")
                self._buf = rest[nl + 1:] if nl >= 0 else b""
                return out.decode("utf-8", "replace").rstrip("\r\n")
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                # the screen repaint stream keeps the socket busy, so
                # the per-recv idle timeout below can stay silent
                # forever; this wall-clock bound is the real guard
                raise PktgenLuaError(
                    "no sentinel within %.0fs on %s:%d; last output: %r"
                    % (timeout, self._host, self._port,
                       self._tail([self._buf.decode("utf-8", "replace")])))
            # never block past the wall deadline inside recv: a silent
            # socket would otherwise out-wait the bound by the whole
            # idle window
            self._sock.settimeout(max(0.05, min(self._timeout, remaining)))
            try:
                chunk = self._sock.recv(4096)
            except socket.timeout as exc:
                if time.monotonic() >= deadline:
                    raise PktgenLuaError(
                        "no sentinel within %.0fs on %s:%d; last output: %r"
                        % (timeout, self._host, self._port,
                           self._tail([self._buf.decode("utf-8",
                                                      "replace")]))) from exc
                raise PktgenLuaError(
                    "no data within the %.0fs idle window on %s:%d; "
                    "last output: %r"
                    % (self._timeout, self._host, self._port,
                       self._tail([self._buf.decode("utf-8", "replace")]))) \
                    from exc
            except OSError as exc:
                raise PktgenLuaError(
                    "read on %s:%d failed: %s; last output: %r"
                    % (self._host, self._port, exc,
                       self._tail([self._buf.decode("utf-8", "replace")])))
            if not chunk:
                raise PktgenLuaError(
                    "connection to %s:%d closed before the sentinel "
                    "line; last output: %r"
                    % (self._host, self._port,
                       self._tail([self._buf.decode("utf-8", "replace")])))
            self._buf += chunk

    @staticmethod
    def _tail(lines: List[str]) -> str:
        return "\n".join(lines)[-200:]
