"""Drive an interactive CLI app (dpdk-testpmd / pktgen) over an SSH shell."""
from __future__ import annotations

import re
import time
from typing import Optional

from common.ssh import SshClient, ShellChannel

BLIND_CMD_DELAY = 0.2  # seconds between queued commands in blind mode


class CliSession(object):
    """Launch an interactive CLI app in a shell channel and talk to it.

    prompt is a literal string ("testpmd> " / "Pktgen:/>"); it is regex-
    escaped before matching.

    Two modes:
    - "shell": prompt-synced line protocol (testpmd). cmd() returns the
      command output once the prompt reappears.
    - "blind": pty apps that always draw a full-screen UI and never emit a
      line prompt (pktgen; it aborts without a tty). Commands queue in the
      tty input buffer and run in order; cmd() is fire-and-forget.
    """

    def __init__(self, ssh: SshClient, launch_cmd: str, prompt: str,
                 mode: str = "shell"):
        if mode not in ("shell", "blind"):
            raise ValueError("unknown CliSession mode %r" % mode)
        self._ssh = ssh
        self._launch_cmd = launch_cmd
        self._prompt = prompt
        self._mode = mode
        self._chan: Optional[ShellChannel] = None

    def start(self) -> "CliSession":
        self._chan = self._ssh.shell(re.escape(self._prompt))
        if self._mode == "shell":
            self._chan.send(self._launch_cmd)
        else:
            # pktgen needs a pty but must own it directly: an interactive
            # login shell between sshd and pktgen swallows our input
            # (verified on the lab tester). Run the launch command itself
            # as the exec request, then wait for its CLI prompt.
            self._chan = self._ssh.exec_channel(self._launch_cmd,
                                                re.escape(self._prompt))
            self._chan.wait_for(re.escape(self._prompt), timeout=45.0)
            time.sleep(0.5)
        return self

    def cmd(self, line: str) -> str:
        if self._chan is None:
            raise RuntimeError("CliSession not started")
        if self._mode == "shell":
            return self._chan.send(line)
        self._chan.write(line, eol="\r")
        time.sleep(BLIND_CMD_DELAY)
        return ""

    def cmd_read(self, line: str, delay: float = 1.0) -> str:
        """Blind-write a command, then drain `delay` seconds of output.

        Shell mode ignores the delay and prompt-syncs as usual. Blind mode
        has no prompt protocol, so the read window is fixed; used for
        one-shot screen captures (e.g. pktgen's `redisplay` frame).
        """
        if self._chan is None:
            raise RuntimeError("CliSession not started")
        if self._mode == "shell":
            return self._chan.send(line)
        self._chan.write(line, eol="\r")
        return self._chan.read_after(delay)

    def quit(self, line: str = "quit") -> None:
        """Send the quit command and close the channel (idempotent)."""
        if self._chan is None:
            return
        try:
            if self._mode == "shell":
                self._chan.send(line, timeout=10)
            else:
                self._chan.write(line, eol="\r")
                time.sleep(1.5)
        except Exception:
            pass  # app may already be gone; transcript is kept either way
        finally:
            self._chan.close()

    def transcript(self) -> str:
        return self._chan.log() if self._chan is not None else ""

    def __enter__(self) -> "CliSession":
        return self.start()

    def __exit__(self, exc_type, exc, tb) -> None:
        self.quit()
