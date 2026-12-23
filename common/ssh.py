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

    def __init__(self, chan, prompt_regex: str, cmd_timeout: float = 120.0):
        self._chan = chan
        self._prompt_re = re.compile(prompt_regex)
        self._cmd_timeout = float(cmd_timeout)
        self._chunks = []
        chan.settimeout(0.0)

    def _text(self) -> str:
        return "".join(self._chunks)

    def _at_prompt(self, start_len: int) -> bool:
        """True when the buffer ends with a prompt that arrived after the
        command we just sent (start_len guards against matching the previous
        response's trailing prompt)."""
        text = self._text()
        fresh = text[start_len:]
        match = re.search(self._prompt_re.pattern + r"[ \t\r\n]*\Z", fresh)
        return match is not None

    def send(self, line: str, timeout: Optional[float] = None) -> str:
        """Write line + "\\n", read until the prompt reappears, return output.

        Raises SshError (with the last 500 chars of output) when the prompt
        does not reappear within the timeout, or when the channel closes.
        """
        start_len = len(self._text())
        self._chan.sendall(line + "\n")
        deadline = time.monotonic() + (
            self._cmd_timeout if timeout is None else float(timeout))
        while True:
            got_bytes = False
            if self._chan.recv_ready():
                data = self._chan.recv(65536)
                if data:
                    got_bytes = True
                    self._chunks.append(data.decode("utf-8", "replace"))
            if self._chan.exit_status_ready() and not got_bytes:
                raise SshError("shell channel closed while waiting for "
                               "prompt; last output: %r" % self._text()[-500:])
            if self._at_prompt(start_len):
                return self._text()
            now = time.monotonic()
            if now >= deadline and not got_bytes:
                raise SshError(
                    "timed out after %.0fs waiting for prompt %r; last "
                    "output: %r" % (self._cmd_timeout if timeout is None
                                    else float(timeout),
                                    self._prompt_re.pattern,
                                    self._text()[-500:]))
            time.sleep(self._POLL_INTERVAL)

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
            chan = client.invoke_shell()
        except Exception as exc:
            raise SshError("cannot open shell on %s: %s" % (self.host, exc))
        return ShellChannel(chan, prompt_regex, cmd_timeout)
