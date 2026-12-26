from __future__ import annotations

import re
import socket
import threading
import unittest

from common.lua_client import LUA_DONE, PktgenLuaClient, PktgenLuaError


class FakeReplServer(object):
    """Threaded stand-in for pktgen's Lua socket REPL.

    Line protocol only, no evaluation: a `print("<text>")` line is
    echoed back as the bare text (what the real REPL prints when it
    executes our sentinel print), a line starting with "=" gets the
    canned reply keyed by the expression, any other exact line gets its
    canned reply, and everything else is ignored.
    """

    def __init__(self, replies=None, close_on_command=False):
        self.replies = dict(replies or {})
        self.close_on_command = close_on_command
        self.lines = []
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._sock.bind(("127.0.0.1", 0))
        self._sock.listen(1)
        self._sock.settimeout(5.0)
        self.port = self._sock.getsockname()[1]
        self._thread = threading.Thread(target=self._serve)
        self._thread.daemon = True
        self._thread.start()

    def _serve(self):
        try:
            conn, _addr = self._sock.accept()
        except OSError:
            return
        buf = b""
        with conn:
            conn.settimeout(5.0)
            while True:
                nl = buf.find(b"\n")
                if nl < 0:
                    try:
                        chunk = conn.recv(4096)
                    except OSError:
                        break
                    if not chunk:
                        break
                    buf += chunk
                    continue
                raw, buf = buf[:nl], buf[nl + 1:]
                line = raw.decode("utf-8")
                self.lines.append(line)
                if self.close_on_command:
                    break  # die mid-command, before any sentinel
                if "__PKTGEN_LUA_DONE__" in line:
                    conn.sendall(("__PKTGEN_LUA_DONE__\n").encode("utf-8"))
                    continue
                m = re.search(r'io\.write\("RESULT=", tostring\((.*)\), "',
                              line)
                if m:
                    reply = self.replies.get(m.group(1))
                    if reply is not None:
                        conn.sendall(("RESULT=%s\n" % reply)
                                     .encode("utf-8"))
                    continue
                reply = self.replies.get(line)
                if reply is not None:
                    conn.sendall((reply + "\n").encode("utf-8"))

    def stop(self):
        try:
            self._sock.close()
        except OSError:
            pass
        self._thread.join(timeout=2.0)


class LuaClientCase(unittest.TestCase):

    def setUp(self):
        self.server = FakeReplServer(replies={
            'pktgen.portStats(0, "rate")[0].opackets': "37202500",
            "pktgen.hello()": "hello 42",
            "pktgen.echo()": "7",
            "pktgen.silent()": None,
        })
        self.client = PktgenLuaClient("127.0.0.1", self.server.port,
                                      timeout=2.0)
        self.addCleanup(self.server.stop)
        self.addCleanup(self.client.close)

    def test_start_returns_client(self):
        self.assertIs(self.client.start(), self.client)

    def test_cmd_waits_for_sentinel_and_returns_output(self):
        self.client.start()
        self.assertEqual(self.client.cmd("pktgen.hello()"), "hello 42")
        self.assertEqual(self.client.cmd("pktgen.silent()"), "")
        # the io.write sentinel traveled right after the command line
        self.assertEqual(self.server.lines[:4], [
            "pktgen.hello()",
            'io.write("%s\\n") io.stdout:flush()' % LUA_DONE,
            "pktgen.silent()",
            'io.write("%s\\n") io.stdout:flush()' % LUA_DONE,
        ])

    def test_read_int_returns_last_integer_of_reply(self):
        self.client.start()
        self.assertEqual(
            self.client.read_int('pktgen.portStats(0, "rate")[0].opackets'),
            37202500)
        self.assertEqual(self.client.read_int("pktgen.echo()"), 7)
        # a non-integer RESULT value reads as None
        self.assertIsNone(self.client.read_int("pktgen.silent()"))

    def test_read_int_returns_none_without_digits(self):
        self.server.replies["pktgen.echo()"] = "no digits here"
        self.client.start()
        self.assertIsNone(self.client.read_int("pktgen.echo()"))

    def test_connection_refused_raises_naming_host_port(self):
        # port 1 on the loopback interface has no listener
        client = PktgenLuaClient("127.0.0.1", 1, timeout=0.4)
        with self.assertRaises(PktgenLuaError) as ctx:
            client.start()
        self.assertIn("127.0.0.1:1", str(ctx.exception))

    def test_close_before_sentinel_raises_with_tail(self):
        server = FakeReplServer(close_on_command=True)
        self.addCleanup(server.stop)
        client = PktgenLuaClient("127.0.0.1", server.port, timeout=2.0)
        self.addCleanup(client.close)
        client.start()
        with self.assertRaises(PktgenLuaError) as ctx:
            client.cmd("pktgen.hello()")
        message = str(ctx.exception)
        self.assertIn("127.0.0.1:%d" % server.port, message)
        self.assertIn("sentinel", message)

    def test_close_is_idempotent_and_cmd_after_close_raises(self):
        self.client.start()
        self.client.close()
        self.client.close()  # no error the second time
        with self.assertRaises(PktgenLuaError):
            self.client.cmd("pktgen.hello()")

    def test_quit_sends_quit_line_and_is_idempotent(self):
        self.client.start()
        self.client.quit()
        self.assertIn("pktgen.quit()", self.server.lines)
        self.client.quit()  # socket already gone; still no error

    def test_transcript_records_commands(self):
        self.client.start()
        self.client.cmd("pktgen.hello()")
        transcript = self.client.transcript()
        self.assertIn(">>> pktgen.hello()", transcript)
        self.assertIn("hello 42", transcript)


if __name__ == "__main__":
    unittest.main()
