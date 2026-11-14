"""bert-note's input matrix, and bert-daemon forwarding what it writes.

  python3 -m unittest discover -s tests

Every case runs against a throwaway HOME; nothing leaves 127.0.0.1.
"""

import importlib.machinery
import importlib.util
import json
import logging
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

BIN = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                   "bin")
NOTE = os.path.join(BIN, "bert-note")
THREAD = "t-20261019-human-send-cli"


def outbox_lines(home):
    path = os.path.join(home, ".local", "share", "bert-helpers", "outbox",
                        "manual.jsonl")
    if not os.path.exists(path):
        return []
    with open(path) as f:
        return [json.loads(line) for line in f.read().splitlines()]


class NoteMatrix(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.mkdtemp()
        self.env = dict(os.environ, HOME=self.home, USERPROFILE=self.home)
        etc = os.path.join(self.home, ".local", "etc", "bert-helpers")
        os.makedirs(etc)
        with open(os.path.join(etc, "node.json"), "w") as f:
            json.dump({}, f)

    def note(self, *args, stdin=""):
        return subprocess.run([sys.executable, NOTE] + list(args),
                              input=stdin, env=self.env, capture_output=True,
                              text=True)

    def only_line(self):
        lines = outbox_lines(self.home)
        self.assertEqual(len(lines), 1, lines)
        return lines[0]

    def test_positional(self):
        self.assertEqual(self.note("rebuild tonight").returncode, 0)
        line = self.only_line()
        self.assertEqual(line["kind"], "note")
        self.assertEqual(line["text"], "rebuild tonight")
        self.assertNotIn("thread", line)

    def test_positional_words_join(self):
        self.note("rebuild", "the", "image")
        self.assertEqual(self.only_line()["text"], "rebuild the image")

    def test_stdin(self):
        self.assertEqual(self.note(stdin="from a pipe\n").returncode, 0)
        self.assertEqual(self.only_line()["text"], "from a pipe")

    def test_heredoc_keeps_inner_newlines(self):
        self.note(stdin="line one\n\nline three\n")
        self.assertEqual(self.only_line()["text"], "line one\n\nline three")

    def test_positional_wins_over_stdin(self):
        self.note("from args", stdin="from stdin\n")
        self.assertEqual(self.only_line()["text"], "from args")

    def test_thread_with_positional(self):
        self.note("--thread", THREAD, "on a thread")
        line = self.only_line()
        self.assertEqual(line["thread"], THREAD)
        self.assertEqual(line["text"], "on a thread")

    def test_thread_with_stdin(self):
        self.note("--thread=" + THREAD, stdin="piped onto a thread\n")
        line = self.only_line()
        self.assertEqual(line["thread"], THREAD)
        self.assertEqual(line["text"], "piped onto a thread")

    def test_thread_after_text(self):
        self.note("text first", "--thread", THREAD)
        self.assertEqual(self.only_line()["thread"], THREAD)

    def test_bad_thread_sends_nothing(self):
        r = self.note("--thread", "not-a-thread", "x")
        self.assertEqual(r.returncode, 2)
        self.assertEqual(outbox_lines(self.home), [])

    def test_empty_sends_nothing(self):
        for stdin in ("", "\n\n", "   \n"):
            r = self.note(stdin=stdin)
            self.assertEqual(r.returncode, 2, stdin)
        self.assertEqual(outbox_lines(self.home), [])

    def test_attribution(self):
        self.note("who wrote this")
        self.assertTrue(self.only_line().get("user"))

    def test_one_physical_line_per_note(self):
        self.note(stdin="a\nb\n")
        self.note("c")
        self.assertEqual(len(outbox_lines(self.home)), 2)

    def test_node_json_outbox_override(self):
        etc = os.path.join(self.home, ".local", "etc", "bert-helpers")
        alt = os.path.join(self.home, "alt-outbox")
        with open(os.path.join(etc, "node.json"), "w") as f:
            json.dump({"outbox": alt}, f)
        self.note("elsewhere")
        with open(os.path.join(alt, "manual.jsonl")) as f:
            self.assertEqual(json.loads(f.readline())["text"], "elsewhere")

    @unittest.skipIf(os.name == "nt", "needs a pty")
    def test_terminal_ctrl_d_sends(self):
        import pty
        pid, fd = pty.fork()
        if pid == 0:
            os.environ.update(HOME=self.home, USERPROFILE=self.home)
            os.execv(sys.executable, [sys.executable, NOTE])
        out = b""
        while b"Ctrl-D" not in out:
            out += os.read(fd, 1024)
        os.write(fd, b"typed at the terminal\n\x04")
        try:
            while os.read(fd, 1024):
                pass
        except OSError:
            pass  # EIO once the child closes the pty
        _, status = os.waitpid(pid, 0)
        self.assertEqual(os.waitstatus_to_exitcode(status), 0)
        self.assertEqual(self.only_line()["text"], "typed at the terminal")


class FakePipe(BaseHTTPRequestHandler):
    posts = []

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        FakePipe.posts.append(body)
        self.send_response(201)
        self.send_header("Content-Length", "2")
        self.end_headers()
        self.wfile.write(b"{}")

    def log_message(self, *args):
        pass


class DaemonForwardsNotes(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = ThreadingHTTPServer(("127.0.0.1", 0), FakePipe)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        cls.saved_env = dict(os.environ)
        cls.home = tempfile.mkdtemp()
        # The daemon computes its paths from ~ at import time.
        os.environ.update(HOME=cls.home, USERPROFILE=cls.home,
                          MAILBOX_TOKEN="test-token-not-real",
                          BERT_NODE_IDENTITY="agent.self.notetest")
        sys.dont_write_bytecode = True
        loader = importlib.machinery.SourceFileLoader(
            "bert_daemon", os.path.join(BIN, "bert-daemon"))
        spec = importlib.util.spec_from_loader("bert_daemon", loader)
        cls.mod = importlib.util.module_from_spec(spec)
        loader.exec_module(cls.mod)
        cls.mod.log.setLevel(logging.ERROR)
        cls.mod.CLAIM_SETTLE = 0

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        for h in list(cls.mod.log.handlers):
            h.close()
            cls.mod.log.removeHandler(h)
        os.environ.clear()
        os.environ.update(cls.saved_env)

    def drain(self, *objs):
        FakePipe.posts = []
        d = self.mod.Daemon()
        d.pipe_url = "http://127.0.0.1:%d" % self.srv.server_address[1]
        with open(os.path.join(d.outbox, "manual.jsonl"), "a") as f:
            for obj in objs:
                f.write(json.dumps(obj) + "\n")
        d.drain()
        return d

    def rejected(self, d):
        try:
            with open(d.rejected_path) as f:
                return [json.loads(x)["reason"] for x in f.read().splitlines()]
        except OSError:
            return []

    def test_note_with_thread_and_user(self):
        self.drain({"kind": "note", "text": "do it", "thread": THREAD,
                    "user": "les"})
        self.assertEqual(len(FakePipe.posts), 1)
        env = FakePipe.posts[0]
        self.assertEqual(env["kind"], "note")
        self.assertEqual(env["thread"], THREAD)
        self.assertEqual(env["user"], "les")
        self.assertEqual(env["from"], "agent.self.notetest")

    def test_report_unchanged(self):
        self.drain({"kind": "status", "text": "plain"})
        self.assertNotIn("thread", FakePipe.posts[0])
        self.assertNotIn("user", FakePipe.posts[0])

    def test_bad_thread_rejected(self):
        d = self.drain({"kind": "note", "text": "x", "thread": "nope"})
        self.assertEqual(FakePipe.posts, [])
        self.assertIn("bad thread", self.rejected(d))

    def test_missing_node_json_is_loud(self):
        os.remove(os.path.join(self.mod.KIT_ETC, "node.json")) \
            if os.path.exists(os.path.join(self.mod.KIT_ETC, "node.json")) else None
        r = subprocess.run([sys.executable, NOTE, "x"], capture_output=True, text=True,
                           env=dict(os.environ, HOME=tempfile.mkdtemp()))
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("node.json missing", r.stderr)

    def test_unknown_kind_still_rejected(self):
        d = self.drain({"kind": "directive", "text": "x"})
        self.assertEqual(FakePipe.posts, [])
        self.assertIn("bad kind/text", self.rejected(d))


if __name__ == "__main__":
    unittest.main()
