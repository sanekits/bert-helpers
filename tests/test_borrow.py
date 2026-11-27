"""Borrow mode (Coder row, bert-architecture#34; Les #36): a space that
enrols nothing and rides its parent login's channel.

  python3 -m unittest discover -s tests

The parent login's kit dirs are plain directories here standing in for
the template's mounts (<borrow>/etc read-only, <borrow>/share
read-write). The parent is a courier node, as agent.stablebeast.host is:
its post key lives on the courier, which drains <borrow>/share.
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import http.server
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import test_bert_ask as ta  # noqa: E402

BIN = ta.BIN
LIB = os.path.join(ta.ROOT, "lib")
PARENT = ta.NODE          # the fake pipe's mailbox is the parent's
SID = ta.SID
SPACE = {"kind": "coder", "name": "music-tools"}


class Borrow(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), ta.Pipe)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.url = "http://127.0.0.1:%d" % self.srv.server_port
        # The space (a Coder workspace): its own HOME and kit dirs.
        self.home = os.path.join(self.tmp, "home")
        self.etc = os.path.join(self.home, ".local", "etc", "bert-helpers")
        self.share = os.path.join(self.home, ".local", "share", "bert-helpers")
        os.makedirs(self.etc)
        # The parent login's kit dirs, as mounted by the template.
        self.borrow = os.path.join(self.tmp, "bert-parent")
        self.p_etc = os.path.join(self.borrow, "etc")
        self.p_share = os.path.join(self.borrow, "share")
        os.makedirs(self.p_etc)
        os.makedirs(self.p_share)
        self.parent_json({"identity": PARENT, "transport": "courier"})
        with open(os.path.join(self.p_etc, "read-token"), "w") as f:
            f.write("bpk1_read\n")
        with open(os.path.join(self.p_share, "courier.json"), "w") as f:
            json.dump({"last_ok": None}, f)
        self.node_json({"borrow": self.borrow, "space": SPACE, "transport": "courier"})
        ta.Pipe.mailbox, ta.Pipe.latest, ta.Pipe.acks, ta.Pipe.posts = {}, None, [], []
        ta.Pipe.gets, ta.Pipe.status, ta.Pipe.hub_answers, ta.Pipe.thread = 0, None, False, None
        ta.Pipe.outbox = os.path.join(self.p_share, "outbox")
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

    def node_json(self, cfg):
        with open(os.path.join(self.etc, "node.json"), "w") as f:
            json.dump(dict(cfg, pipe_url=self.url), f)

    def parent_json(self, cfg):
        with open(os.path.join(self.p_etc, "node.json"), "w") as f:
            json.dump(dict(cfg, pipe_url=self.url), f)

    def run_bin(self, name, *args, sid=SID, env=None, stdin=""):
        e = dict(self.env, **(env or {}))
        if sid:
            e["CLAUDE_CODE_SESSION_ID"] = sid
        p = subprocess.run([sys.executable, os.path.join(BIN, name)] + list(args),
                           input=stdin, env=e, capture_output=True, text=True,
                           cwd=self.tree, timeout=30)
        return p.returncode, p.stdout, p.stderr

    def hook(self, env=None):
        p = subprocess.run([os.path.join(BIN, "bert-provision")],
                           input=json.dumps({"session_id": SID, "source": "startup",
                                             "cwd": self.tree}),
                           env=dict(self.env, **(env or {})), capture_output=True,
                           text=True, timeout=20)
        return p.returncode, p.stdout, p.stderr

    def hook_log(self):
        with open(os.path.join(self.share, "hook.log")) as f:
            return f.read()

    def parent_outbox(self, stem):
        path = os.path.join(self.p_share, "outbox", stem + ".jsonl")
        with open(path) as f:
            return [json.loads(x) for x in f.read().splitlines()]

    # -- the hook -----------------------------------------------------

    def test_hook_ok_and_session_stays_local(self):
        rc, out, err = self.hook()
        self.assertEqual(rc, 0, err)
        self.assertIn("You are a spoke", out)
        # Session state is the space's own; only the channel is borrowed.
        self.assertTrue(os.path.exists(os.path.join(self.share, "sessions", SID + ".json")))
        self.assertFalse(os.path.exists(os.path.join(self.p_share, "sessions")))

    def test_missing_mount_fails_naming_it(self):
        shutil.rmtree(self.p_share)
        rc, _, err = self.hook()
        self.assertEqual(rc, 2)
        self.assertIn("borrowed channel not mounted: %s" % self.p_share, err)

    def test_parent_never_set_up_fails(self):
        os.remove(os.path.join(self.p_etc, "node.json"))
        rc, _, err = self.hook()
        self.assertEqual(rc, 2)
        self.assertIn("parent login not set up", err)

    def test_parent_courier_never_ran_fails(self):
        os.remove(os.path.join(self.p_share, "courier.json"))
        rc, _, err = self.hook()
        self.assertEqual(rc, 2)
        self.assertIn("parent's courier has never run", err)

    def test_resident_parent_refused(self):
        self.parent_json({"identity": PARENT, "transport": "resident"})
        rc, _, err = self.hook()
        self.assertEqual(rc, 2)
        log = self.hook_log()
        self.assertIn("only rides a courier parent", log)

    def test_space_required(self):
        self.node_json({"borrow": self.borrow, "transport": "courier"})
        rc, _, _ = self.hook()
        self.assertEqual(rc, 2)
        self.assertIn("borrow mode needs space",
                      self.hook_log())

    def test_space_without_borrow_refused(self):
        self.node_json({"identity": PARENT, "space": SPACE, "transport": "courier"})
        rc, _, _ = self.hook()
        self.assertEqual(rc, 2)
        self.assertIn("borrow must be an absolute directory",
                      self.hook_log())

    def test_own_identity_or_outbox_refused(self):
        self.node_json({"borrow": self.borrow, "space": SPACE, "transport": "courier",
                        "identity": "agent.stablebeast.other"})
        rc, _, _ = self.hook()
        self.assertEqual(rc, 2)
        self.assertIn("is not the parent's", self.hook_log())
        self.node_json({"borrow": self.borrow, "space": SPACE, "transport": "courier",
                        "outbox": "~/x"})
        rc, _, _ = self.hook()
        self.assertEqual(rc, 2)

    def test_identity_override_refused(self):
        rc, _, _ = self.hook(env={"BERT_NODE_IDENTITY": "agent.stablebeast.other"})
        self.assertEqual(rc, 2)
        self.assertIn("unset it", self.hook_log())

    # -- uplink: queued in the parent's outbox, drained by its courier -

    def test_report_rides_parent_courier(self):
        rc, _, err = self.hook()
        self.assertEqual(rc, 0, err)
        rc, out, err = self.run_bin("bert-report", "status", "hello from coder")
        self.assertEqual(rc, 0, err)
        (line,) = self.parent_outbox("music-tools." + SID)
        self.assertEqual(line["ws"]["space"], SPACE)
        self.assertEqual(line["ws"]["host"], PARENT)
        self.assertFalse(os.path.exists(os.path.join(self.share, "outbox")))
        # The parent's courier (in the hive) drains it with its own key.
        # The fake pipe accepts one key for everything (test_bert_ask.READ).
        tok = os.path.join(self.tmp, "courier.token")
        with open(tok, "w") as f:
            f.write(ta.READ.split()[1] + "\n")
        # Its own HOME (the hive login) names the pipe, as in production.
        c_etc = os.path.join(self.tmp, "courier-home", ".local", "etc", "bert-helpers")
        os.makedirs(c_etc)
        with open(os.path.join(c_etc, "node.json"), "w") as f:
            json.dump({"identity": "agent.stablebeast.hive", "pipe_url": self.url}, f)
        p = subprocess.run([sys.executable, os.path.join(BIN, "bert-daemon"), "--once",
                            "--share", self.p_share, "--token-file", tok],
                           env=dict(self.env, BERT_NODE_IDENTITY=PARENT,
                                    HOME=os.path.join(self.tmp, "courier-home")),
                           capture_output=True, text=True, timeout=30)
        self.assertEqual(p.returncode, 0, p.stderr)
        posted = [b for b in ta.Pipe.posts if b.get("kind") == "status"
                  and "hello from coder" in json.dumps(b)]
        self.assertEqual(len(posted), 1, ta.Pipe.posts)
        self.assertEqual(posted[0]["from"], PARENT)
        self.assertIn('"space"', json.dumps(posted[0]))

    def test_enrol_refused(self):
        rc, out, err = self.run_bin("bert-enrol", sid=None)
        self.assertEqual(rc, 1)
        self.assertIn("enrol on that login instead", err)
        self.assertEqual(os.listdir(self.etc), ["node.json"])

    # -- downlink: the parent's mailbox, the parent's answers store ----

    def test_ask_uses_parent_read_key_and_shared_store(self):
        rc, _, err = self.hook()
        self.assertEqual(rc, 0, err)
        ta.Pipe.hub_answers = True
        ta.Pipe.put({"id": "stray-1", "from": "agent.bert.hub", "kind": "status", "text": "x"})
        rc, out, err = self.run_bin("bert-ask", "which", "repo?")
        self.assertEqual(rc, 0, err)
        self.assertEqual(out, "Bert says: which repo?\n")
        (q,) = self.parent_outbox("music-tools." + SID)
        self.assertEqual(q["ws"]["space"], SPACE)
        self.assertTrue(os.path.exists(os.path.join(self.p_share, "answers", q["id"] + ".json")))
        self.assertTrue(os.path.exists(os.path.join(self.p_share, "unexpected.jsonl")))
        self.assertFalse(os.path.exists(os.path.join(self.share, "answers")))

    def test_another_reader_drained_my_answer(self):
        # The parent (or another space) swept the mailbox first: the
        # answer is in the shared store, and --fetch finds it there.
        rc, _, err = self.hook()
        self.assertEqual(rc, 0, err)
        rc, out, _ = self.run_bin("bert-ask", "q", "--wait", "0s")
        self.assertEqual(rc, 3)
        (q,) = self.parent_outbox("music-tools." + SID)
        os.makedirs(os.path.join(self.p_share, "answers"))
        with open(os.path.join(self.p_share, "answers", q["id"] + ".json"), "w") as f:
            json.dump({"id": "a1", "kind": "answer", "re": q["id"], "text": "stored"}, f)
        rc, out, err = self.run_bin("bert-ask", "--fetch", q["id"], sid=None)
        self.assertEqual(rc, 0, err)
        self.assertEqual(out, "stored\n")

    def test_parent_not_enrolled_for_reading(self):
        os.remove(os.path.join(self.p_etc, "read-token"))
        self.assertEqual(self.hook()[0], 0)
        rc, _, err = self.run_bin("bert-ask", "q", "--wait", "0s")
        self.assertEqual(rc, 1)
        self.assertIn("parent login %s isn't enrolled for reading" % PARENT, err)
        self.assertIn("on that login, not here", err)

    # -- bert-node-setup --borrow (bert_register --set-borrow) ---------

    def test_set_borrow(self):
        with open(os.path.join(self.etc, "node.json"), "w") as f:
            json.dump({"identity": "agent.stablebeast.old", "transport": "resident",
                       "outbox": "~/.local/share/bert-helpers/outbox",
                       "pipe_url": self.url}, f)
        for k in ("token", "read-token"):
            with open(os.path.join(self.etc, k), "w") as f:
                f.write("bpk1_old\n")
        p = subprocess.run([sys.executable, os.path.join(LIB, "bert_register.py"),
                            "--set-borrow", self.borrow, "coder:Music-Tools"],
                           env=self.env, capture_output=True, text=True, timeout=20)
        self.assertEqual(p.returncode, 0, p.stderr)
        with open(os.path.join(self.etc, "node.json")) as f:
            cfg = json.load(f)
        self.assertEqual(cfg, {"borrow": self.borrow, "space": SPACE,
                               "transport": "courier", "pipe_url": self.url})
        self.assertEqual(os.listdir(self.etc), ["node.json"])
        self.assertIn("borrowing %s's channel" % PARENT, p.stdout)

    def test_set_borrow_missing_mount_fails(self):
        shutil.rmtree(self.p_etc)
        p = subprocess.run([sys.executable, os.path.join(LIB, "bert_register.py"),
                            "--set-borrow", self.borrow, "coder:music-tools"],
                           env=self.env, capture_output=True, text=True, timeout=20)
        self.assertEqual(p.returncode, 1)
        self.assertIn("must mount the parent login's ~/.local/etc/bert-helpers", p.stderr)


if __name__ == "__main__":
    unittest.main()
