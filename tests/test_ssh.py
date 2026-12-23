from __future__ import annotations

import re
import unittest

from common.ssh import ShellChannel, SshError

PROMPT = "testpmd> "


class FakeChan(object):
    """In-memory paramiko channel: queued bytes plus prompt replies."""

    def __init__(self, replies):
        # replies: list of bytes returned, one per sent command
        self.replies = list(replies)
        self.pending = b""
        self.sent = []
        self.closed = False

    def settimeout(self, _t):
        pass

    def sendall(self, data):
        self.sent.append(data)
        if self.replies:
            self.pending += self.replies.pop(0)

    def recv_ready(self):
        return bool(self.pending)

    def recv(self, _n):
        data, self.pending = self.pending, b""
        return data

    def exit_status_ready(self):
        return False

    def close(self):
        self.closed = True


class TestShellChannel(unittest.TestCase):

    def test_send_returns_only_fresh_output(self):
        chan = FakeChan([
            b"banner\r\ntestpmd> ",
            b"Port 0 statistics\r\n  RX-packets: 1\r\ntestpmd> ",
            b"Port 0 statistics\r\n  RX-packets: 2\r\ntestpmd> ",
        ])
        shell = ShellChannel(chan, re.escape(PROMPT))
        start = shell.send("start")
        self.assertIn("banner", start)
        one = shell.send("show port stats all")
        self.assertEqual(one, "Port 0 statistics\r\n  RX-packets: 1\r\n"
                         "testpmd> ")
        two = shell.send("show port stats all")
        self.assertEqual(two, "Port 0 statistics\r\n  RX-packets: 2\r\n"
                         "testpmd> ")
        # the full transcript is still available for session logs
        self.assertIn("banner", shell.log())
        self.assertIn("RX-packets: 2", shell.log())

    def test_timeout_raises_with_tail(self):
        chan = FakeChan([b"no prompt ever\r\n"])
        shell = ShellChannel(chan, re.escape(PROMPT), cmd_timeout=0.2)
        with self.assertRaises(SshError) as ctx:
            shell.send("start", timeout=0.2)
        self.assertIn("timed out", str(ctx.exception))

    def test_wait_for_matches_before_timeout(self):
        chan = FakeChan([b"working...\r\n\x1b[2J\r\ntestpmd> "])
        shell = ShellChannel(chan, re.escape(PROMPT))
        shell.write("launch", eol="\r")
        text = shell.wait_for(r"\x1b\[2J", timeout=1.0)
        self.assertIn("\x1b[2J", text)


if __name__ == "__main__":
    unittest.main()
