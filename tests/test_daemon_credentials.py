"""bert-daemon against a fake pipe: token mode, secret mode, outbox ids.

  python3 -m unittest discover -s tests
"""

import base64
import hashlib
import hmac
import http.server
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest

DAEMON = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                      "bin", "bert-daemon")
IDENTITY = "agent.stablebeast.jenny"


class Pipe(http.server.BaseHTTPRequestHandler):
    posts = []

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        Pipe.posts.append((self.headers.get("Authorization"), body))
        self.send_response(201)
        self.end_headers()
        self.wfile.write(b"{}")

    def log_message(self, *a):
        pass


class DaemonTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Pipe)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()

    def setUp(self):
        Pipe.posts = []
        self.home = tempfile.mkdtemp()
        self.etc = os.path.join(self.home, ".local", "etc", "bert-helpers")
        self.outbox = os.path.join(self.home, "outbox")
        os.makedirs(self.etc)
        os.makedirs(self.outbox)
        with open(os.path.join(self.etc, "node.json"), "w") as f:
            json.dump({"pipe_url": "http://127.0.0.1:%d" % self.srv.server_port,
                       "outbox": self.outbox}, f)

    def tearDown(self):
        shutil.rmtree(self.home, ignore_errors=True)

    def write(self, name, text):
        with open(os.path.join(self.etc, name), "w") as f:
            f.write(text + "\n")

    def run_daemon(self, env, want_posts=2):
        env = dict({k: v for k, v in os.environ.items()
                    if k not in ("MAILBOX_SECRET", "MAILBOX_TOKEN", "BERT_NODE_IDENTITY")},
                   HOME=self.home, USERPROFILE=self.home, **env)
        p = subprocess.Popen([sys.executable, DAEMON], env=env,
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        deadline = time.time() + 15
        while len(Pipe.posts) < want_posts and p.poll() is None and time.time() < deadline:
            time.sleep(0.1)
        if p.poll() is None:
            p.terminate()
        _, err = p.communicate(timeout=10)
        return p.returncode, err.decode()

    def test_token_mode_posts_with_the_token(self):
        self.write("token", "derived-tok")
        with open(os.path.join(self.outbox, "jenny.jsonl"), "w") as f:
            f.write(json.dumps({"kind": "status", "text": "hi", "id": "a" * 64}) + "\n")
        self.run_daemon({"BERT_NODE_IDENTITY": IDENTITY})
        self.assertEqual(len(Pipe.posts), 2)
        self.assertEqual({a for a, _ in Pipe.posts}, {"Bearer derived-tok"})
        self.assertEqual(Pipe.posts[1][1]["id"], "a" * 64)  # the writer's id, kept
        self.assertEqual(Pipe.posts[1][1]["from"], IDENTITY)

    def test_token_wins_over_secret(self):
        self.write("token", "derived-tok")
        self.run_daemon({"BERT_NODE_IDENTITY": IDENTITY, "MAILBOX_SECRET": "master"},
                        want_posts=1)
        self.assertEqual(Pipe.posts[0][0], "Bearer derived-tok")

    def test_token_mode_needs_identity(self):
        self.write("token", "derived-tok")
        rc, err = self.run_daemon({}, want_posts=1)
        self.assertEqual(rc, 1)
        self.assertIn("BERT_NODE_IDENTITY", err)
        self.assertEqual(Pipe.posts, [])

    def test_secret_mode_unchanged(self):
        with open(os.path.join(self.outbox, "manual.jsonl"), "w") as f:
            f.write(json.dumps({"kind": "status", "text": "hi"}) + "\n")
        self.run_daemon({"BERT_NODE_IDENTITY": IDENTITY, "MAILBOX_SECRET": "master"})
        sig = hmac.new(b"master", IDENTITY.encode(), hashlib.sha256).digest()
        want = "Bearer " + base64.urlsafe_b64encode(sig).rstrip(b"=").decode()
        self.assertEqual({a for a, _ in Pipe.posts}, {want})
        self.assertEqual(len(Pipe.posts[1][1]["id"]), 32)  # generated uuid hex

    def test_no_credential_exits(self):
        rc, err = self.run_daemon({"BERT_NODE_IDENTITY": IDENTITY}, want_posts=1)
        self.assertEqual(rc, 1)
        self.assertIn("no credential", err)

    def test_bad_id_rejected_not_sent(self):
        self.write("token", "derived-tok")
        with open(os.path.join(self.outbox, "jenny.jsonl"), "w") as f:
            f.write(json.dumps({"kind": "status", "text": "x", "id": "no spaces"}) + "\n")
            f.write(json.dumps({"kind": "status", "text": "y"}) + "\n")
        self.run_daemon({"BERT_NODE_IDENTITY": IDENTITY})
        self.assertEqual([b["text"] for _, b in Pipe.posts[1:]], ["y"])
        with open(os.path.join(self.home, ".local", "share", "bert-helpers",
                               "rejected.jsonl")) as f:
            self.assertIn("bad id", f.read())


if __name__ == "__main__":
    unittest.main()
