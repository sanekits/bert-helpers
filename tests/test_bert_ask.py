"""bert-ask (#14): question out through the outbox, answer back from the
node's mailbox.

  python3 -m unittest discover -s tests

Every case runs against a throwaway HOME and git tree. The pipe is a fake
on 127.0.0.1 that can play the hub: with `hub_answers` set, a mailbox
read answers every `want: answer` question it finds in the outbox, the
way M3 will once the daemon has delivered it.
"""

import http.server
import importlib.machinery
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.parse

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BIN = os.path.join(ROOT, "bin")
NODE = "agent.stablebeast.hive"
SID = "11111111-2222-3333-4444-555555555555"
READ = "Bearer bpk1_read"


class Pipe(http.server.BaseHTTPRequestHandler):
    mailbox = {}        # id -> envelope, for NODE
    latest = None
    acks = []
    posts = []
    gets = 0
    status = None       # force this status on mailbox reads
    hub_answers = False
    outbox = None       # dir to scan when hub_answers
    thread = None

    def _send(self, code, obj):
        data = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _authed(self):
        return self.headers.get("Authorization") == READ

    @classmethod
    def put(cls, env):
        env = dict(env, to=NODE, received=time.time())
        cls.mailbox[env["id"]] = env
        cls.latest = env["id"]

    @classmethod
    def answer_outbox(cls):
        for name in sorted(os.listdir(cls.outbox)) if os.path.isdir(cls.outbox) else []:
            with open(os.path.join(cls.outbox, name)) as f:
                for line in f.read().splitlines():
                    q = json.loads(line)
                    aid = "ans-" + q["id"]
                    if q.get("want") == "answer" and aid not in cls.mailbox \
                            and aid not in cls.acks:
                        env = {"id": aid, "from": "agent.bert.hub", "kind": "answer",
                               "re": q["id"], "text": "Bert says: " + q["text"]}
                        if cls.thread:
                            env["thread"] = cls.thread
                        cls.put(env)

    def do_GET(self):
        path = urllib.parse.urlsplit(self.path).path
        if Pipe.status:
            return self._send(Pipe.status, {})
        if not self._authed():
            return self._send(401, {})
        if Pipe.hub_answers:
            Pipe.answer_outbox()
        if path == "/v1/chat/poll/" + NODE:
            return self._send(200, {"latest": Pipe.latest})
        if path == "/v1/mailboxes/%s/messages" % NODE:
            Pipe.gets += 1
            msgs = sorted(Pipe.mailbox.values(), key=lambda e: e["received"])
            return self._send(200, {"messages": msgs})
        self._send(404, {})

    def do_POST(self):
        path = urllib.parse.urlsplit(self.path).path
        n = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(n)
        prefix = "/v1/mailboxes/%s/messages/" % NODE
        if path.startswith(prefix) and path.endswith("/ack"):
            if not self._authed():
                return self._send(401, {})
            mid = urllib.parse.unquote(path[len(prefix):-len("/ack")])
            Pipe.mailbox.pop(mid, None)
            Pipe.acks.append(mid)
            return self._send(200, {"ok": True})
        if path == "/v1/messages":
            Pipe.posts.append(json.loads(body))
            return self._send(201, {})
        self._send(404, {})

    def log_message(self, *a):
        pass


def load_bert_ask():
    loader = importlib.machinery.SourceFileLoader("bert_ask", os.path.join(BIN, "bert-ask"))
    spec = importlib.util.spec_from_loader("bert_ask", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


class Ask(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Pipe)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.home = os.path.join(self.tmp, "home")
        self.etc = os.path.join(self.home, ".local", "etc", "bert-helpers")
        self.share = os.path.join(self.home, ".local", "share", "bert-helpers")
        os.makedirs(self.etc)
        with open(os.path.join(self.etc, "node.json"), "w") as f:
            json.dump({"identity": NODE, "transport": "scheduled",
                       "pipe_url": "http://127.0.0.1:%d" % self.srv.server_port}, f)
        with open(os.path.join(self.etc, "token"), "w") as f:
            f.write("bpk1_post\n")
        with open(os.path.join(self.etc, "read-token"), "w") as f:
            f.write("bpk1_read\n")
        Pipe.mailbox, Pipe.latest, Pipe.acks, Pipe.posts = {}, None, [], []
        Pipe.gets, Pipe.status, Pipe.hub_answers, Pipe.thread = 0, None, False, None
        Pipe.outbox = os.path.join(self.share, "outbox")
        self.tree = os.path.join(self.tmp, "repo")
        os.makedirs(self.tree)
        subprocess.run(["git", "-C", self.tree, "init", "-q"], check=True,
                       env=dict(os.environ, GIT_CONFIG_GLOBAL=os.devnull))
        self.env = {k: v for k, v in os.environ.items()
                    if not k.startswith(("BERT_", "CLAUDE", "MAILBOX_", "CODER_"))}
        self.env.update(HOME=self.home, USERPROFILE=self.home,
                        GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    # -- helpers ------------------------------------------------------

    def hook(self):
        p = subprocess.run([os.path.join(BIN, "bert-provision")],
                           input=json.dumps({"session_id": SID, "source": "startup",
                                             "cwd": self.tree}),
                           env=self.env, capture_output=True, text=True, timeout=20)
        self.assertEqual(p.returncode, 0, p.stderr)
        return json.loads(p.stdout)

    def ask(self, *args, sid=SID):
        e = dict(self.env)
        if sid:
            e["CLAUDE_CODE_SESSION_ID"] = sid
        p = subprocess.run([sys.executable, os.path.join(BIN, "bert-ask")] + list(args),
                           input="", env=e, capture_output=True, text=True,
                           cwd=self.tree, timeout=30)
        return p.returncode, p.stdout, p.stderr

    def outbox(self):
        path = os.path.join(Pipe.outbox, SID + ".jsonl")
        if not os.path.exists(path):
            return []
        with open(path) as f:
            return [json.loads(x) for x in f.read().splitlines()]

    def unexpected(self):
        try:
            with open(os.path.join(self.share, "unexpected.jsonl")) as f:
                return [json.loads(x) for x in f.read().splitlines()]
        except FileNotFoundError:
            return []

    # -- the ask ------------------------------------------------------

    def test_ask_gets_answer_stores_acks(self):
        self.hook()
        Pipe.hub_answers = True
        Pipe.put({"id": "stray-1", "from": "agent.bert.hub", "kind": "status", "text": "x"})
        rc, out, err = self.ask("which", "repo?", "--node", "k-20261118-walkin-ask")
        self.assertEqual(rc, 0, err)
        self.assertEqual(out, "Bert says: which repo?\n")
        (q,) = self.outbox()
        self.assertEqual((q["kind"], q["want"], q["text"]), ("question", "answer", "which repo?"))
        self.assertEqual(q["node"], "k-20261118-walkin-ask")
        self.assertRegex(q["id"], r"^[0-9a-f]{32}$")
        self.assertIn("asked Bert (question %s)" % q["id"], err)
        self.assertIn("waiting up to 30m", err)
        # stored durably, then acked; the stray kind is kept, acked, not acted on
        self.assertEqual(sorted(Pipe.acks), sorted(["ans-" + q["id"], "stray-1"]))
        self.assertEqual(Pipe.mailbox, {})
        with open(os.path.join(self.share, "answers", q["id"] + ".json")) as f:
            self.assertEqual(json.load(f)["re"], q["id"])
        (u,) = self.unexpected()
        self.assertEqual(u["envelope"]["id"], "stray-1")
        self.assertIn("unexpected kind 'status'", err)

    def test_timeout_then_fetch(self):
        self.hook()
        rc, out, err = self.ask("slow one", "--wait", "0s")
        self.assertEqual(rc, 3, err)
        (q,) = self.outbox()
        self.assertEqual(out, "no answer yet to question %s; collect it later: "
                              "bert-ask --fetch %s\n" % (q["id"], q["id"]))
        rc, out, err = self.ask("--fetch", q["id"], sid=None)
        self.assertEqual(rc, 3, err)  # still nothing: one check, no wait
        Pipe.hub_answers = True
        Pipe.thread = "t-20261118-walkin-ask"
        rc, out, err = self.ask("--fetch", q["id"], sid=None)
        self.assertEqual(rc, 0, err)
        self.assertEqual(out, "Bert says: slow one\n")
        self.assertIn("thread t-20261118-walkin-ask", err)
        self.assertIn("bert-ask --thread t-20261118-walkin-ask", err)
        # stored locally: a second fetch needs no pipe
        Pipe.status = 500
        rc, out, _ = self.ask("--fetch", q["id"], sid=None)
        self.assertEqual((rc, out), (0, "Bert says: slow one\n"))

    def test_answer_for_another_asker_is_stored_for_it(self):
        other = "f" * 32
        Pipe.put({"id": "a1", "from": "agent.bert.hub", "kind": "answer", "re": other,
                  "text": "for the other session"})
        rc, _, _ = self.ask("--fetch", "e" * 32, sid=None)
        self.assertEqual(rc, 3)
        self.assertEqual(Pipe.acks, ["a1"])
        rc, out, _ = self.ask("--fetch", other, sid=None)
        self.assertEqual((rc, out), (0, "for the other session\n"))

    def test_bad_answers_go_to_unexpected(self):
        qid = "a" * 32
        Pipe.put({"id": "ok", "from": "agent.bert.hub", "kind": "answer", "re": qid,
                  "text": "first"})
        Pipe.put({"id": "dup", "from": "agent.bert.hub", "kind": "answer", "re": qid,
                  "text": "second"})
        Pipe.put({"id": "badre", "from": "agent.bert.hub", "kind": "answer", "re": "..",
                  "text": "x"})
        Pipe.put({"id": "notext", "from": "agent.bert.hub", "kind": "answer",
                  "re": "b" * 32})
        rc, out, err = self.ask("--fetch", qid, sid=None)
        self.assertEqual((rc, out), (0, "first\n"), err)
        reasons = [u["reason"] for u in self.unexpected()]
        self.assertEqual(reasons, ["a second answer to %s" % qid, "answer with a bad re '..'",
                                   "answer to %s without text" % ("b" * 32)])
        self.assertEqual(sorted(os.listdir(os.path.join(self.share, "answers"))),
                         [qid + ".json"])
        # redelivery (an ack lost in flight) stores nothing twice
        Pipe.put({"id": "dup", "from": "agent.bert.hub", "kind": "answer", "re": qid,
                  "text": "second"})
        self.ask("--fetch", qid, sid=None)
        self.assertEqual(len(self.unexpected()), 3)

    # -- loud failures ------------------------------------------------

    def test_no_read_key_fails_before_asking(self):
        self.hook()
        os.remove(os.path.join(self.etc, "read-token"))
        rc, out, err = self.ask("anyone?")
        self.assertEqual(rc, 1)
        self.assertIn("no read key at", err)
        self.assertIn("pipe-key.py new %s --scope read" % NODE, err)
        self.assertEqual(self.outbox(), [])

    def test_refused_read_key(self):
        self.hook()
        with open(os.path.join(self.etc, "read-token"), "w") as f:
            f.write("bpk1_wrong\n")
        rc, _, err = self.ask("anyone?", "--wait", "1m")
        self.assertEqual(rc, 1)
        self.assertIn("pipe refused the read key for %s (401)" % NODE, err)

    def test_outside_session(self):
        rc, _, err = self.ask("x", sid=None)
        self.assertEqual(rc, 1)
        self.assertIn("not inside a Claude Code session", err)

    def test_usage(self):
        self.assertEqual(self.ask("--fetch", "../etc", sid=None)[0], 2)
        self.assertEqual(self.ask("--fetch", "a" * 32, "extra", sid=None)[0], 2)
        self.assertEqual(self.ask("x", "--wait", "25h")[0], 2)
        self.assertEqual(self.ask(sid=None)[0], 2)

    # -- the question reaches the hub with want: answer -----------------

    def test_daemon_forwards_want(self):
        self.hook()
        rc, _, _ = self.ask("route me", "--wait", "0s")
        self.assertEqual(rc, 3)
        (q,) = self.outbox()
        p = subprocess.run([sys.executable, os.path.join(BIN, "bert-daemon"), "--once"],
                           env=self.env, capture_output=True, text=True, timeout=30)
        self.assertEqual(p.returncode, 0, p.stderr)
        env = Pipe.posts[-1]
        self.assertEqual((env["id"], env["kind"], env["want"], env["to"], env["from"]),
                         (q["id"], "question", "answer", "agent.bert.hub", NODE))

    def test_daemon_rejects_bad_want(self):
        os.makedirs(Pipe.outbox)
        with open(os.path.join(Pipe.outbox, "manual.jsonl"), "w") as f:
            f.write(json.dumps({"kind": "status", "text": "x", "want": "answer"}) + "\n")
            f.write(json.dumps({"kind": "question", "text": "x", "want": "pizza"}) + "\n")
        subprocess.run([sys.executable, os.path.join(BIN, "bert-daemon"), "--once"],
                       env=self.env, capture_output=True, text=True, timeout=30)
        with open(os.path.join(self.share, "rejected.jsonl")) as f:
            reasons = [json.loads(x)["reason"] for x in f]
        self.assertEqual(reasons, ["bad want", "bad want"])

    def test_spoke_text_names_bert_ask(self):
        ctx = self.hook()["hookSpecificOutput"]["additionalContext"]
        self.assertIn(os.path.join(BIN, "bert-ask") + ' "<question>"', ctx)
        self.assertIn("run_in_background", ctx)
        self.assertIn("--fetch <id>", ctx)


class WaitLoop(unittest.TestCase):
    """The poll loop in-process, with the intervals shrunk."""

    @classmethod
    def setUpClass(cls):
        cls.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Pipe)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.ba = load_bert_ask()
        self.ba.bw.KIT_SHARE = self.tmp
        self.ba.POLL_EVERY = 0.05
        self.ba.LIST_EVERY = 3600
        Pipe.mailbox, Pipe.latest, Pipe.acks = {}, None, []
        Pipe.gets, Pipe.status, Pipe.hub_answers = 0, None, False
        self.box = self.ba.Mailbox("http://127.0.0.1:%d" % self.srv.server_port,
                                   NODE, "bpk1_read")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_late_answer_lists_only_on_watermark_change(self):
        qid = "c" * 32
        threading.Timer(0.4, Pipe.put, [{"id": "late", "from": "agent.bert.hub",
                                         "kind": "answer", "re": qid,
                                         "text": "late"}]).start()
        ans = self.ba.wait_for(self.box, qid, 5)
        self.assertEqual(ans["text"], "late")
        self.assertEqual(Pipe.gets, 2)  # the first pass, then the watermark moved

    def test_pipe_outage_is_waited_out(self):
        qid = "d" * 32
        Pipe.status = 503

        def recover():
            Pipe.status = None
            Pipe.put({"id": "x", "from": "agent.bert.hub", "kind": "answer",
                      "re": qid, "text": "back"})
        threading.Timer(0.3, recover).start()
        self.assertEqual(self.ba.wait_for(self.box, qid, 5)["text"], "back")

    def test_deadline(self):
        t = time.time()
        self.assertIsNone(self.ba.wait_for(self.box, "e" * 32, 0.3))
        self.assertLess(time.time() - t, 2)


if __name__ == "__main__":
    unittest.main()
