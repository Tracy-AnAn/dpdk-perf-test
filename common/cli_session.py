"""Drive an interactive CLI app (dpdk-testpmd / pktgen) over an SSH shell."""
from __future__ import annotations

import re
from typing import Optional

from common.ssh import SshClient, ShellChannel


class CliSession(object):
    """Launch an interactive CLI app in a shell channel and talk to it.

    prompt is a literal string ("testpmd> " / "pktgen> "); it is regex-
    escaped before matching.
    """

    def __init__(self, ssh: SshClient, launch_cmd: str, prompt: str):
        self._ssh = ssh
        self._launch_cmd = launch_cmd
        self._prompt = prompt
        self._chan: Optional[ShellChannel] = None

    def start(self) -> "CliSession":
        self._chan = self._ssh.shell(re.escape(self._prompt))
        self._chan.send(self._launch_cmd)
        return self

    def cmd(self, line: str) -> str:
        if self._chan is None:
            raise RuntimeError("CliSession not started")
        return self._chan.send(line)

    def quit(self, line: str = "quit") -> None:
        """Send the quit command and close the channel (idempotent)."""
        if self._chan is None:
            return
        try:
            self._chan.send(line, timeout=10)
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
