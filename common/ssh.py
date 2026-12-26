"""Thin paramiko wrapper: one SSH client, exec + interactive shell channel.

Transport only -- no testpmd/pktgen knowledge lives here.
"""
from __future__ import annotations

import re
import time
from typing import Optional

import paramiko


class SshError(Exception):
    """Raised for connection failures, non-zero exit codes and timeouts."""


class ShellChannel(object):
    """An invoked shell with prompt-based command/response round trips."""

    _POLL_INTERVAL = 0.05
    _PROMPT_QUIET = 0.5  # console silence required after a prompt match

    def __init__(self, chan, prompt_regex: str, cmd_timeout: float = 120.0):
        self._chan = chan
        self._prompt_re = re.compile(prompt_regex)
        self._cmd_timeout = float(cmd_timeout)
        self._chunks = []
        chan.settimeout(0.0)

    def _text(self) -> str:
        return "".join(self._chunks)

    def write(self, line: str, eol: str = "\n") -> None:
        """Write line without waiting for any prompt (blind mode)."""
        self._chan.sendall(line + eol)

    def wait_for(self, pattern: str, timeout: float = 30.0) -> str:
        """Read passively until pattern matches the buffer; return buffer."""
        rx = re.compile(pattern)
        deadline = time.monotonic() + float(timeout)
        while True:
            if self._chan.recv_ready():
                self._chunks.append(
                    self._chan.recv(65536).decode("utf-8", "replace"))
            if rx.search(self._text()):
                return self._text()
            if self._chan.exit_status_ready():
                raise SshError("channel closed while waiting for %r; last "
                               "output: %r" % (pattern, self._text()[-500:]))
            if time.monotonic() >= deadline:
                raise SshError("timed out waiting for %r; last output: %r"
                               % (pattern, self._text()[-500:]))
            time.sleep(self._POLL_INTERVAL)

    def send(self, line: str, timeout: Optional[float] = None) -> str:
        """Write line + "\\n", read until the prompt reappears, return output.

        Completion needs a BARE prompt line (nothing after it): the echoed
        command itself contains the prompt ("testpmd> show port xstats all")
        and on a busy DUT the real output can arrive after a quiet window,
        so matching the echo would cut the output off. Async driver messages
        after the real prompt are absorbed by the _PROMPT_QUIET silence.
        Returns only this command's fresh output; the full transcript stays
        in the buffer for log().

        Raises SshError (with the last 500 chars of output) when the prompt
        does not reappear within the timeout, or when the channel closes.
        """
        start_len = len(self._text())
        self._chan.sendall(line + "\n")
        deadline = time.monotonic() + (
            self._cmd_timeout if timeout is None else float(timeout))
        # a bare prompt: line starts with the prompt and carries nothing
        # after it (the echo line carries the command text instead)
        prompt_re = re.compile(r"(?m)^" + self._prompt_re.pattern
                               + r"[ \t]*\r?$")
        prompt_seen_at: Optional[float] = None
        while True:
            got_bytes = False
            if self._chan.recv_ready():
                data = self._chan.recv(65536)
                if data:
                    got_bytes = True
                    self._chunks.append(data.decode("utf-8", "replace"))
            now = time.monotonic()
            if prompt_seen_at is None and prompt_re.search(
                    self._text()[start_len:]):
                prompt_seen_at = now
            if prompt_seen_at is not None \
                    and now - prompt_seen_at >= self._PROMPT_QUIET:
                # Return only this command's fresh output; the full
                # transcript stays in the buffer for log().
                return self._text()[start_len:]
            if self._chan.exit_status_ready() and not got_bytes:
                raise SshError("shell channel closed while waiting for "
                               "prompt; last output: %r" % self._text()[-500:])
            if prompt_seen_at is None and now >= deadline:
                # unconditional wall-clock bound: a busy DUT that keeps
                # trickling output must not extend the wait forever
                raise SshError(
                    "timed out after %.0fs waiting for prompt %r; last "
                    "output: %r" % (self._cmd_timeout if timeout is None
                                    else float(timeout),
                                    self._prompt_re.pattern,
                                    self._text()[-500:]))
            time.sleep(self._POLL_INTERVAL)

    def read_after(self, delay: float) -> str:
        """Keep reading for `delay` seconds; return the fresh output.

        For apps without a line protocol (pktgen's full-screen UI): the
        caller writes a command, then drains whatever lands in the window.
        """
        start_len = len(self._text())
        deadline = time.monotonic() + float(delay)
        while time.monotonic() < deadline:
            if self._chan.recv_ready():
                self._chunks.append(
                    self._chan.recv(65536).decode("utf-8", "replace"))
            else:
                time.sleep(self._POLL_INTERVAL)
        return self._text()[start_len:]

    def log(self) -> str:
        """Full transcript of everything read since the channel opened."""
        return self._text()

    def close(self) -> None:
        try:
            self._chan.close()
        except Exception:
            pass


class SshClient(object):
    """SSH client with context-manager support.

    password=None -> key/agent based auth, otherwise password auth.
    Host key policy is AutoAdd (test lab assumption).
    """

    def __init__(self, host: str, username: str,
                 password: Optional[str] = None, port: int = 22):
        self.host = host
        self.port = port
        self.username = username
        self.password = password
        self._client: Optional[paramiko.SSHClient] = None

    def connect(self, timeout: float = 10.0) -> None:
        client = paramiko.SSHClient()
        client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
        kwargs = dict(hostname=self.host, port=self.port,
                      username=self.username, timeout=timeout)
        if self.password:
            kwargs.update(password=self.password, allow_agent=False,
                          look_for_keys=False)
        else:
            kwargs.update(allow_agent=True, look_for_keys=True)
        try:
            client.connect(**kwargs)
        except Exception as exc:
            try:
                client.close()
            except Exception:
                pass
            raise SshError("cannot connect to %s@%s:%s: %s"
                           % (self.username, self.host, self.port, exc))
        self._client = client

    def close(self) -> None:
        if self._client is not None:
            self._client.close()
            self._client = None

    def __enter__(self) -> "SshClient":
        if self._client is None:
            self.connect()
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    def _require_connected(self) -> paramiko.SSHClient:
        if self._client is None:
            raise SshError("not connected to %s (call connect() first)"
                           % self.host)
        return self._client

    def exec(self, cmd: str, timeout: float = 30.0) -> str:
        """Run cmd, return combined stdout+stderr; raise SshError on non-zero
        exit status or timeout."""
        client = self._require_connected()
        try:
            _, stdout, stderr = client.exec_command(cmd, timeout=timeout)
        except Exception as exc:
            raise SshError("exec failed on %s: %s" % (self.host, exc))
        chan = stdout.channel
        output = []
        deadline = time.monotonic() + timeout
        while True:
            if chan.recv_ready():
                output.append(chan.recv(65536).decode("utf-8", "replace"))
            if chan.recv_stderr_ready():
                output.append(chan.recv_stderr(65536).decode("utf-8",
                                                             "replace"))
            if chan.exit_status_ready() and not chan.recv_ready() \
                    and not chan.recv_stderr_ready():
                break
            if time.monotonic() >= deadline:
                raise SshError("exec timed out after %.0fs on %s: %r"
                               % (timeout, self.host, cmd[:200]))
            time.sleep(0.01)
        while chan.recv_ready():
            output.append(chan.recv(65536).decode("utf-8", "replace"))
        while chan.recv_stderr_ready():
            output.append(chan.recv_stderr(65536).decode("utf-8", "replace"))
        status = chan.recv_exit_status()
        text = "".join(output)
        if status != 0:
            raise SshError("command failed on %s (exit %d): %r%s"
                           % (self.host, status, cmd[:200], text[-500:]))
        return text

    def shell(self, prompt_regex: str, cmd_timeout: float = 120.0) \
            -> ShellChannel:
        client = self._require_connected()
        try:
            # TERM=dumb keeps the pty free of VT100 redraw escapes.
            chan = client.invoke_shell(term="dumb")
        except Exception as exc:
            raise SshError("cannot open shell on %s: %s" % (self.host, exc))
        return ShellChannel(chan, prompt_regex, cmd_timeout)

    def exec_channel(self, cmd: str, prompt_regex: str,
                     cmd_timeout: float = 120.0) -> ShellChannel:
        """Run cmd on a dedicated channel with a pty and no login shell in
        between, and return the channel for interactive use.

        Some CLI apps (pktgen) ignore input when an interactive shell sits
        between sshd and the app; exec+pty hands the pty to the app directly.
        """
        client = self._require_connected()
        try:
            chan = client.get_transport().open_session(timeout=10)
            chan.settimeout(0.0)
            chan.get_pty(term="dumb")
            chan.exec_command(cmd)
        except Exception as exc:
            raise SshError("cannot run %r on %s: %s"
                           % (cmd[:80], self.host, exc))
        return ShellChannel(chan, prompt_regex, cmd_timeout)
