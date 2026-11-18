"""Walk-in path (#11 rev 3): hook -> bert-report -> bert-daemon --once.

  python3 -m unittest discover -s tests

Every case runs against a throwaway HOME and git tree; the pipe is a
fake on 127.0.0.1.
"""

import http.server
import importlib.machinery
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BIN = os.path.join(ROOT, "bin")
NODE = "agent.stablebeast.hive"
SID = "11111111-2222-3333-4444-555555555555"


class Pipe(http.server.BaseHTTPRequestHandler):
    posts = []
    status = 201

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        Pipe.posts.append((self.headers.get("Authorization"), body))
        self.send_response(Pipe.status)
        self.send_header("Content-Length", "2")
        self.end_headers()
        self.wfile.write(b"{}")

    def log_message(self, *a):
        pass


class Walkin(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Pipe)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()

    def setUp(self):
        Pipe.posts = []
        Pipe.status = 201
        self.tmp = tempfile.mkdtemp()
        self.home = os.path.join(self.tmp, "home")
        self.etc = os.path.join(self.home, ".local", "etc", "bert-helpers")
        self.share = os.path.join(self.home, ".local", "share", "bert-helpers")
        os.makedirs(self.etc)
        self.node_json({"identity": NODE, "transport": "scheduled"})
        with open(os.path.join(self.etc, "token"), "w") as f:
            f.write("bpk1_test\n")
        self.tree = os.path.join(self.tmp, "repo")
        os.makedirs(os.path.join(self.tree, "sub", "dir"))
        self.git("init", "-q")
        self.git("remote", "add", "origin", "https://x-access-token:SECRET@github.com/o/r.git")
        self.env = {k: v for k, v in os.environ.items()
                    if not k.startswith(("BERT_", "CLAUDE", "MAILBOX_", "CODER_"))}
        self.env.update(HOME=self.home, USERPROFILE=self.home,
                        GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    # -- helpers ------------------------------------------------------

    def git(self, *args):
        subprocess.run(["git", "-C", self.tree] + list(args), check=True,
                       env=dict(os.environ, GIT_CONFIG_GLOBAL=os.devnull))

    def node_json(self, cfg):
        cfg = dict(cfg, pipe_url="http://127.0.0.1:%d" % self.srv.server_port)
        with open(os.path.join(self.etc, "node.json"), "w") as f:
            json.dump(cfg, f)

    def hook(self, sid=SID, source="startup", cwd=None, env=None):
        e = dict(self.env, **(env or {}))
        p = subprocess.run([os.path.join(BIN, "bert-provision")],
                           input=json.dumps({"session_id": sid, "source": source,
                                             "cwd": cwd or self.tree,
                                             "hook_event_name": "SessionStart"}),
                           env=e, capture_output=True, text=True, timeout=20)
        return p.returncode, p.stdout, p.stderr

    def tool(self, name, *args, sid=SID, stdin=None, cwd=None):
        e = dict(self.env)
        if sid:
            e["CLAUDE_CODE_SESSION_ID"] = sid
        p = subprocess.run([sys.executable, os.path.join(BIN, name)] + list(args),
                           input=stdin or "", env=e, capture_output=True, text=True,
                           cwd=cwd or self.tree, timeout=20)
        return p.returncode, p.stdout, p.stderr

    def daemon_once(self, *args, env=None):
        e = dict(self.env, **(env or {}))
        p = subprocess.run([sys.executable, os.path.join(BIN, "bert-daemon"), "--once"]
                           + list(args), env=e, capture_output=True, text=True,
                           timeout=30)
        return p.returncode, p.stderr

    def outbox(self, stem=SID):
        path = os.path.join(self.share, "outbox", stem + ".jsonl")
        if not os.path.exists(path):
            return []
        with open(path) as f:
            return [json.loads(x) for x in f.read().splitlines()]

    def courier(self):
        with open(os.path.join(self.share, "courier.json")) as f:
            return json.load(f)

    def hook_log(self):
        try:
            with open(os.path.join(self.share, "hook.log")) as f:
                return f.read()
        except OSError:
            return ""

    # -- the hook (sec. 3.2) ------------------------------------------

    def test_new_workspace_injects_spoke_text(self):
        rc, out, err = self.hook()
        self.assertEqual(rc, 0, err)
        o = json.loads(out)
        ctx = o["hookSpecificOutput"]["additionalContext"]
        self.assertEqual(o["hookSpecificOutput"]["hookEventName"], "SessionStart")
        self.assertNotIn("additionalContext", o)  # D1: never top-level
        self.assertIn("You are a spoke in Les's hive", ctx)
        self.assertIn("This workspace was just named", ctx)
        self.assertIn(os.path.join(BIN, "bert-report") + " status", ctx)
        self.assertIn("never GitHub, email or any other channel", ctx)
        self.assertTrue(o["systemMessage"].startswith('bert: new workspace "'))
        with open(os.path.join(self.share, "sessions", SID + ".json")) as f:
            st = json.load(f)
        self.assertRegex(st["identity"], r"^agent\.ws\.[a-z]+-[a-z]+-[a-z]+$")
        self.assertEqual(st["node"], NODE)
        self.assertEqual(st["ws"]["repo"], "https://github.com/o/r.git")  # no userinfo
        names = os.path.join(self.tree, ".git", "bert-names.json")
        self.assertTrue(os.path.exists(names))
        self.assertIn(st["identity"], ctx)

    def test_resume_reads_state_back(self):
        self.hook()
        rc, out, _ = self.hook(source="resume")
        o = json.loads(out)
        self.assertNotIn("just named", o["hookSpecificOutput"]["additionalContext"])
        self.assertTrue(o["systemMessage"].startswith('bert: workspace "'))
        rc, out, _ = self.hook(source="compact")
        self.assertNotIn("systemMessage", json.loads(out))

    def test_second_session_same_tree_same_identity(self):
        self.hook()
        self.hook(sid="22222222-2222-3333-4444-555555555555")
        ids = set()
        for n in os.listdir(os.path.join(self.share, "sessions")):
            with open(os.path.join(self.share, "sessions", n)) as f:
                ids.add(json.load(f)["identity"])
        self.assertEqual(len(ids), 1)

    def test_subdirectory_is_qualified(self):
        rc, out, err = self.hook(cwd=os.path.join(self.tree, "sub", "dir"))
        self.assertEqual(rc, 0, err)
        with open(os.path.join(self.share, "sessions", SID + ".json")) as f:
            st = json.load(f)
        self.assertRegex(st["identity"],
                         r"^agent\.ws\.[a-z]+-[a-z]+-[a-z]+\.[a-z]+-[a-z]+-[a-z]+$")
        self.assertEqual(st["ws"]["path"], "sub/dir")

    def test_outside_tree_fails_loudly(self):
        rc, out, err = self.hook(cwd=self.tmp)
        self.assertEqual(rc, 2)
        self.assertEqual(out, "")
        self.assertIn("bert: unavailable: not inside a git working tree", err)
        self.assertIn("not inside a git working tree", self.hook_log())
        self.assertFalse(os.path.exists(os.path.join(self.share, "sessions", SID + ".json")))

    def test_delegate_is_silent(self):
        rc, out, err = self.hook(env={"BERT_IS_DELEGATE": "1"})
        self.assertEqual((rc, out, err), (0, "", ""))

    def test_no_report_is_not_honoured(self):
        rc, out, _ = self.hook(env={"BERT_NO_REPORT": "1"})
        self.assertEqual(rc, 0)
        self.assertIn("hookSpecificOutput", json.loads(out))

    def test_missing_key_fails(self):
        os.remove(os.path.join(self.etc, "token"))
        rc, out, err = self.hook()
        self.assertEqual(rc, 2)
        # bert-helpers#18: Claude Code shows "[<hook path>] <stderr>" and
        # truncates near 120 chars. The whole remedy must fit beside a
        # real hook path, with nothing left for the reader to fill in.
        self.assertEqual(err, "bert: unavailable: no post key; run bert-enrol\n")
        shown = "[/Users/lesma/workarea/bert-helpers/bin/bert-provision] " + err.strip()
        self.assertLessEqual(len(shown), 120)
        self.assertNotIn("<", err)
        # the full reason, with the path, is in hook.log
        self.assertIn("no post key at %s; run bert-enrol"
                      % os.path.join(self.etc, "token"), self.hook_log())

    def test_courier_node_needs_courier_json(self):
        self.node_json({"identity": "agent.stablebeast.host", "transport": "courier"})
        os.remove(os.path.join(self.etc, "token"))
        rc, _, err = self.hook()
        self.assertEqual(rc, 2)
        self.assertIn("courier", err)
        os.makedirs(self.share, exist_ok=True)
        with open(os.path.join(self.share, "courier.json"), "w") as f:
            json.dump({"last_ok": None}, f)
        rc, _, err = self.hook()
        self.assertEqual(rc, 0, err)

    def test_bad_session_id_fails(self):
        rc, _, err = self.hook(sid="../../etc/x")
        self.assertEqual(rc, 2)
        self.assertIn("bad session id", err)

    def test_missing_python_fails_loudly(self):
        # A PATH with what the shim needs, but no python3.
        nopy = os.path.join(self.tmp, "nopy")
        os.makedirs(nopy)
        for t in ("bash", "dirname", "readlink", "date", "mkdir"):
            os.symlink(shutil.which(t), os.path.join(nopy, t))
        rc, _, err = self.hook(env={"PATH": nopy})
        self.assertEqual(rc, 2)
        self.assertIn("python-setup", err)

    def test_bad_node_json_fails(self):
        with open(os.path.join(self.etc, "node.json"), "w") as f:
            f.write("{nope")
        rc, _, err = self.hook()
        self.assertEqual(rc, 2)
        self.assertIn("not valid JSON", err)

    # -- bert-report (sec. 3.3) ----------------------------------------

    def test_report_outside_session(self):
        rc, _, err = self.tool("bert-report", "status", "x", sid=None)
        self.assertEqual(rc, 1)
        self.assertIn("use bert-note", err)

    def test_report_without_hook_state(self):
        rc, _, err = self.tool("bert-report", "status", "x")
        self.assertEqual(rc, 1)
        self.assertIn("did the SessionStart hook run", err)

    def test_report_positional_and_fields(self):
        self.hook()
        rc, out, err = self.tool("bert-report", "question", "should", "we?",
                                 "--node", "k-20261114-achieve-walkin-parity",
                                 "--ref", "https://github.com/o/r/pull/1")
        self.assertEqual(rc, 0, err)
        (line,) = self.outbox()
        self.assertEqual(line["kind"], "question")
        self.assertEqual(line["text"], "should we?")
        self.assertEqual(line["session"], SID)
        self.assertEqual(line["node"], "k-20261114-achieve-walkin-parity")
        self.assertEqual(line["refs"], ["https://github.com/o/r/pull/1"])
        self.assertEqual(line["ws"]["host"], NODE)
        self.assertRegex(line["id"], r"^[0-9a-f]{32}$")
        # no courier.json yet: the scheduled node says it's only queued
        self.assertIn("queued; the delivery timer hasn't drained", err)

    def test_report_aliases_and_stdin(self):
        self.hook()
        self.tool("bert-report", "-k", "alert", "-t", "stuck")
        self.tool("bert-report", "result", stdin="long\nfindings\n")
        lines = self.outbox()
        self.assertEqual([(l["kind"], l["text"]) for l in lines],
                         [("alert", "stuck"), ("result", "long\nfindings")])

    def test_report_rejects_bad_node_and_ref(self):
        self.hook()
        rc, _, err = self.tool("bert-report", "status", "x", "--node", "whatever")
        self.assertEqual(rc, 1)
        self.assertIn("bad --node", err)
        rc, _, err = self.tool("bert-report", "status", "x", "--ref", "ftp://x")
        self.assertEqual(rc, 1)
        self.assertEqual(self.outbox(), [])

    def test_report_quiet_when_courier_fresh(self):
        self.hook()
        os.makedirs(self.share, exist_ok=True)
        with open(os.path.join(self.share, "courier.json"), "w") as f:
            json.dump({"last_ok": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}, f)
        rc, _, err = self.tool("bert-report", "status", "x")
        self.assertEqual((rc, err), (0, ""))

    def wait_daemon_pid(self):
        """pid from a held daemon.lock, waiting up to 10s; else fail."""
        lock = os.path.join(self.share, "daemon.lock")
        for _ in range(100):
            try:
                with open(lock) as f:
                    rec = f.read().strip()
                if rec:
                    return json.loads(rec)["pid"]
            except (FileNotFoundError, ValueError):  # not written yet
                pass
            time.sleep(0.1)
        self.fail("no bert-daemon took %s" % lock)

    def stop_daemon(self, pid):
        os.kill(pid, 15)
        for _ in range(100):
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                return
            time.sleep(0.1)
        os.kill(pid, 9)

    def test_hook_starts_resident_daemon(self):
        # bert-helpers#13: the SessionStart hook, not only the claude.d
        # runner, restarts a resident daemon (WSL login, Mac).
        self.node_json({"identity": NODE, "transport": "resident"})
        rc, _, err = self.hook()
        self.assertEqual(rc, 0, err)
        pid = self.wait_daemon_pid()
        try:
            rc, _, err = self.tool("bert-report", "status", "x")
            self.assertEqual((rc, err), (0, ""))
            rc, _, err = self.hook(source="resume")   # held lock: no second daemon
            self.assertEqual(rc, 0, err)
            self.assertEqual(self.wait_daemon_pid(), pid)
        finally:
            self.stop_daemon(pid)
        rc, _, err = self.tool("bert-report", "status", "y")
        self.assertEqual(rc, 0)
        self.assertIn("bert-daemon is not running here", err)

    def test_hook_starts_no_daemon_when_scheduled(self):
        rc, _, err = self.hook()
        self.assertEqual(rc, 0, err)
        time.sleep(0.5)
        self.assertFalse(os.path.exists(os.path.join(self.share, "daemon.lock")))

    # -- bert-ws (sec. 1.4) --------------------------------------------

    def test_ws_rename_shows_on_next_report(self):
        self.hook()
        rc, out, err = self.tool("bert-ws", "name", "pricing rewrite")
        self.assertEqual(rc, 0, err)
        (ev,) = self.outbox("manual")
        body = json.loads(ev["text"])
        self.assertEqual(body["event"], "workspace-renamed")
        self.assertEqual(body["to"], "pricing rewrite")
        self.tool("bert-report", "status", "after")
        self.assertEqual(self.outbox()[-1]["ws"]["name"], "pricing rewrite")
        rc, out, _ = self.hook(source="resume")
        self.assertIn('"pricing rewrite"', json.loads(out)["systemMessage"])

    def test_ws_outside_tree(self):
        rc, _, err = self.tool("bert-ws", "show", cwd=self.tmp)
        self.assertEqual(rc, 1)
        self.assertIn("not inside a git working tree", err)

    def test_ws_list(self):
        self.hook()
        self.hook(sid="33333333-2222-3333-4444-555555555555",
                  cwd=os.path.join(self.tree, "sub"))
        rc, out, _ = self.tool("bert-ws", "list")
        self.assertEqual(len(out.strip().splitlines()), 2)

    # -- delivery: bert-daemon --once (sec. 4.5) ------------------------

    def test_end_to_end_once(self):
        self.hook()
        self.tool("bert-report", "question", "tell Bert X")
        rc, err = self.daemon_once()
        self.assertEqual(rc, 0, err)
        auths = {a for a, _ in Pipe.posts}
        self.assertEqual(auths, {"Bearer bpk1_test"})
        events = [json.loads(b["text"])["event"] for _, b in Pipe.posts
                  if b["text"].startswith("{")]
        self.assertEqual(events, ["signed-in"])
        env = Pipe.posts[-1][1]
        self.assertEqual(env["from"], NODE)
        self.assertEqual(env["to"], "agent.bert.hub")
        self.assertEqual(env["kind"], "question")
        self.assertEqual(env["text"], "tell Bert X")
        self.assertRegex(env["identity"], r"^agent\.ws\.")
        self.assertEqual(env["session"], SID)
        self.assertEqual(env["ws"]["repo"], "https://github.com/o/r.git")
        self.assertEqual(self.outbox(), [])
        cj = self.courier()
        self.assertEqual(cj["drained"], 1)
        self.assertEqual(cj["last_ok"], cj["last_run"])
        # second pass: no second sign-in, nothing to drain, still ok
        Pipe.posts = []
        rc, err = self.daemon_once()
        self.assertEqual((rc, Pipe.posts), (0, []))
        rc, _, err = self.tool("bert-report", "status", "y")
        self.assertEqual(err, "")  # fresh courier.json: no queued warning

    def test_once_keeps_line_and_last_ok_on_auth_failure(self):
        self.hook()
        self.tool("bert-report", "status", "x")
        (queued,) = self.outbox()
        Pipe.status = 403
        rc, err = self.daemon_once()
        self.assertEqual(rc, 1)
        self.assertIsNone(self.courier()["last_ok"])
        self.assertEqual(len(Pipe.posts), 1)  # the sign-in only; nothing drained
        Pipe.status = 201
        Pipe.posts = []
        rc, err = self.daemon_once()
        self.assertEqual(rc, 0, err)
        self.assertEqual(Pipe.posts[-1][1]["id"], queued["id"])  # writer's id kept

    def test_once_refused_key_logs_once_across_runs(self):
        # bert-helpers#21: a key used before Bert's sync is the normal case.
        # Each run retries; only the first refusal is logged.
        self.hook()
        self.tool("bert-report", "status", "x")
        Pipe.status = 401
        rc, err = self.daemon_once()
        self.assertEqual(rc, 1)
        self.assertIn("key rejected", err)
        self.assertTrue(self.courier()["key_refused"])
        Pipe.posts = []
        rc, err = self.daemon_once()
        self.assertEqual(rc, 1)
        self.assertEqual(len(Pipe.posts), 1)  # tried again, no wait
        self.assertNotIn("key rejected", err)
        Pipe.status = 201
        rc, err = self.daemon_once()
        self.assertEqual(rc, 0, err)
        self.assertIn("key accepted again", err)
        self.assertFalse(self.courier()["key_refused"])
        self.assertEqual(self.outbox(), [])

    def test_resident_retries_refused_key_each_cycle(self):
        # bert-helpers#21: no hour's wait. Refused on cycles 1-2, synced
        # before cycle 3: cycle 3 signs in and delivers.
        self.hook()  # scheduled: the hook doesn't start a daemon of its own
        self.tool("bert-report", "status", "x")
        (queued,) = self.outbox()
        self.node_json({"identity": NODE, "transport": "resident"})
        old_home = os.environ.get("HOME")
        os.environ["HOME"] = self.home
        try:
            loader = importlib.machinery.SourceFileLoader(
                "bert_daemon_%d" % id(self), os.path.join(BIN, "bert-daemon"))
            mod = types.ModuleType(loader.name)
            mod.__file__ = loader.path
            loader.exec_module(mod)
        finally:
            if old_home is None:
                del os.environ["HOME"]
            else:
                os.environ["HOME"] = old_home
        cycles = []

        class Stop:
            def is_set(self):
                return len(cycles) >= 3

            def wait(self, secs):
                if secs != mod.DRAIN_INTERVAL:
                    return False  # drain's claim settle, not a cycle end
                cycles.append(len(Pipe.posts))
                if len(cycles) == 2:
                    Pipe.status = 201  # Bert synced

        self_ = self
        mod.stop_event = Stop()
        Pipe.status = 403
        d = mod.Daemon()
        with self.assertLogs("bert-daemon", "INFO") as logs:
            d.run()
        # one refused sign-in per cycle (no drain after it), then
        # sign-in + delivery
        self.assertEqual(cycles, [1, 2, 4])
        self.assertEqual(Pipe.posts[-1][1]["id"], queued["id"])
        rejected = [m for m in logs.output if "key rejected" in m]
        self.assertEqual(len(rejected), 1, logs.output)
        self.assertTrue(any("key accepted again" in m for m in logs.output))

    def test_once_rejects_forged_identity(self):
        out = os.path.join(self.share, "outbox")
        os.makedirs(out)
        with open(os.path.join(out, "x.jsonl"), "w") as f:
            f.write(json.dumps({"kind": "status", "text": "x",
                                "identity": "agent.bert.hub"}) + "\n")
        rc, err = self.daemon_once()
        self.assertEqual(rc, 0, err)
        self.assertEqual(len(Pipe.posts), 1)  # sign-in only
        with open(os.path.join(self.share, "rejected.jsonl")) as f:
            self.assertIn("bad identity", f.read())

    def test_courier_share_and_token_file(self):
        # A courier drains another box's share with its own key.
        other = os.path.join(self.tmp, "winshare")
        os.makedirs(os.path.join(other, "outbox"))
        with open(os.path.join(other, "outbox", "s.jsonl"), "w") as f:
            f.write(json.dumps({"kind": "status", "text": "from windows"}) + "\n")
        tok = os.path.join(self.tmp, "courier.token")
        with open(tok, "w") as f:
            f.write("bpk1_courier\n")
        # The courier runs in the hive: its HOME's node.json names the hive.
        # BERT_NODE_IDENTITY must win, or it would sign as the wrong node.
        rc, err = self.daemon_once("--share", other, "--token-file", tok,
                                   env={"BERT_NODE_IDENTITY": "agent.stablebeast.host"})
        self.assertEqual(rc, 0, err)
        self.assertEqual({a for a, _ in Pipe.posts}, {"Bearer bpk1_courier"})
        self.assertEqual(Pipe.posts[-1][1]["from"], "agent.stablebeast.host")
        self.assertTrue(os.path.exists(os.path.join(other, "courier.json")))
        self.assertFalse(os.path.exists(os.path.join(self.share, "courier.json")))

    def test_once_lock_held_exits_quietly(self):
        import fcntl
        os.makedirs(self.share, exist_ok=True)
        with open(os.path.join(self.share, "daemon.lock"), "w") as lf:
            fcntl.flock(lf, fcntl.LOCK_EX)
            rc, err = self.daemon_once()
        self.assertEqual(rc, 0)
        self.assertIn("another instance", err)
        self.assertEqual(Pipe.posts, [])

    def test_once_prunes_old_sessions(self):
        self.hook()
        p = os.path.join(self.share, "sessions", SID + ".json")
        old = time.time() - 31 * 86400
        os.utime(p, (old, old))
        self.daemon_once()
        self.assertFalse(os.path.exists(p))

    def test_no_random_identity(self):
        self.node_json({})
        rc, err = self.daemon_once()
        self.assertEqual(rc, 1)
        self.assertIn("valid for one identity only", err)
        self.assertEqual(Pipe.posts, [])


if __name__ == "__main__":
    unittest.main()


class Register(unittest.TestCase):
    """bert-register-if-needed (sec. 4.3)."""

    def setUp(self):
        self.home = tempfile.mkdtemp()
        etc = self.etc = os.path.join(self.home, ".local", "etc", "bert-helpers")
        os.makedirs(etc)
        with open(os.path.join(etc, "node.json"), "w") as f:
            json.dump({"identity": NODE, "transport": "scheduled"}, f)
        self.claude = os.path.join(self.home, ".claude")
        os.makedirs(self.claude)
        self.env = {k: v for k, v in os.environ.items()
                    if not k.startswith(("BERT_", "CLAUDE", "MSYSTEM"))}
        self.env.update(HOME=self.home)

    def tearDown(self):
        shutil.rmtree(self.home, ignore_errors=True)

    def reg(self):
        p = subprocess.run([os.path.join(BIN, "bert-register-if-needed"), "-v"],
                           env=self.env, capture_output=True, text=True, timeout=20)
        return p.returncode, p.stdout, p.stderr

    def settings(self, obj=None, raw=None):
        path = os.path.join(self.claude, "settings.json")
        if obj is not None or raw is not None:
            with open(path, "w") as f:
                f.write(raw if raw is not None else json.dumps(obj))
        with open(path) as f:
            return f.read()

    def test_unparseable_settings_untouched(self):
        self.settings(raw="{nope")
        rc, _, err = self.reg()
        self.assertEqual(rc, 2)
        self.assertIn("does not parse", err)
        self.assertIn("!!! bert: not working", err)
        self.assertEqual(self.settings(), "{nope")

    def test_stale_entry_replaced_others_kept(self):
        other = {"matcher": "startup", "hooks": [{"type": "command", "command": "x"}]}
        self.settings({"theme": "dark", "hooks": {"SessionStart": [
            other, {"matcher": "startup|resume", "hooks": [
                {"type": "command", "command": "$HOME/old/bert-provision"}]}]}})
        rc, out, err = self.reg()
        self.assertEqual(rc, 0, err)
        s = json.loads(self.settings())
        self.assertEqual(s["theme"], "dark")
        ss = s["hooks"]["SessionStart"]
        self.assertEqual(ss[0], other)
        self.assertEqual(ss[1]["matcher"], "startup|resume|clear|compact|fork")
        self.assertEqual(ss[1]["hooks"][0]["command"], os.path.join(BIN, "bert-provision"))
        rc, out, _ = self.reg()
        self.assertIn("settings: up to date", out)

    def test_foreign_command_file_refused(self):
        os.makedirs(os.path.join(self.claude, "commands"))
        with open(os.path.join(self.claude, "commands", "bert-ws-rename.md"), "w") as f:
            f.write("mine\n")
        rc, _, err = self.reg()
        self.assertEqual(rc, 2)
        self.assertIn("not written by bert-helpers", err)


class SetNode(unittest.TestCase):
    """bert-node-setup's node.json step (bert_register.py --set-node)."""

    def setUp(self):
        self.home = tempfile.mkdtemp()
        self.etc = os.path.join(self.home, ".local", "etc", "bert-helpers")
        self.env = {k: v for k, v in os.environ.items()
                    if not k.startswith(("BERT_", "CLAUDE", "MSYSTEM"))}
        self.env.update(HOME=self.home)

    def tearDown(self):
        shutil.rmtree(self.home, ignore_errors=True)

    def set_node(self, ident, transport):
        p = subprocess.run([sys.executable, "-I", os.path.join(ROOT, "lib", "bert_register.py"),
                            "--set-node", ident, transport],
                           env=self.env, capture_output=True, text=True, timeout=20)
        return p.returncode, p.stdout, p.stderr

    def node(self):
        with open(os.path.join(self.etc, "node.json")) as f:
            return json.load(f)

    def test_seeds_from_template_0700_0600(self):
        rc, out, err = self.set_node(NODE, "scheduled")
        self.assertEqual(rc, 0, err)
        self.assertIn("created from the template", out)
        cfg = self.node()
        self.assertEqual((cfg["identity"], cfg["transport"]), (NODE, "scheduled"))
        self.assertIn("pipe_url", cfg)  # from the template
        self.assertEqual(os.stat(self.etc).st_mode & 0o777, 0o700)
        self.assertEqual(os.stat(os.path.join(self.etc, "node.json")).st_mode & 0o777, 0o600)

    def test_keeps_other_keys_and_reruns_clean(self):
        os.makedirs(self.etc)
        with open(os.path.join(self.etc, "node.json"), "w") as f:
            json.dump({"pipe_url": "http://x", "name": "old", "outbox": "/o"}, f)
        rc, out, err = self.set_node(NODE, "resident")
        self.assertEqual(rc, 0, err)
        self.assertEqual(self.node(), {"pipe_url": "http://x", "outbox": "/o",
                                       "identity": NODE, "transport": "resident"})
        rc, out, err = self.set_node("", "")  # nothing given: nothing changes
        self.assertEqual(rc, 0, err)
        self.assertEqual(self.node()["transport"], "resident")

    def test_courier_deletes_credentials(self):
        os.makedirs(self.etc)
        for name in ("secret", "token"):
            with open(os.path.join(self.etc, name), "w") as f:
                f.write("x\n")
        rc, out, err = self.set_node("agent.stablebeast.host", "courier")
        self.assertEqual(rc, 0, err)
        self.assertEqual(sorted(os.listdir(self.etc)), ["node.json"])
        self.assertEqual(out.count("a courier node holds no credential"), 2)

    def test_scheduled_keeps_token(self):
        os.makedirs(self.etc)
        with open(os.path.join(self.etc, "token"), "w") as f:
            f.write("bpk1_x\n")
        rc, _, err = self.set_node(NODE, "scheduled")
        self.assertEqual(rc, 0, err)
        self.assertTrue(os.path.exists(os.path.join(self.etc, "token")))

    def test_bad_transport_writes_nothing(self):
        rc, _, err = self.set_node(NODE, "carrier-pigeon")
        self.assertEqual(rc, 1)
        self.assertIn("not one of", err)
        self.assertFalse(os.path.exists(self.etc))

    def test_unparseable_node_json_untouched(self):
        os.makedirs(self.etc)
        with open(os.path.join(self.etc, "node.json"), "w") as f:
            f.write("{nope")
        rc, _, err = self.set_node(NODE, "scheduled")
        self.assertEqual(rc, 1)
        with open(os.path.join(self.etc, "node.json")) as f:
            self.assertEqual(f.read(), "{nope")


class HookCommand(unittest.TestCase):
    """The Windows hook command names this checkout, $HOME-relative."""

    def test_windows_command_is_home_relative(self):
        sys.path.insert(0, os.path.join(ROOT, "lib"))
        import bert_register as br
        import bert_walkin as bw
        home = os.path.dirname(os.path.dirname(ROOT))
        saved = (br.WINDOWS, bw.HOME)
        try:
            br.WINDOWS, bw.HOME = True, home
            cmd = br.hook_command()
            rel = os.path.relpath(os.path.join(BIN, "bert-provision"), home)
            self.assertEqual(cmd, '"C:\\Program Files\\Git\\bin\\bash.exe" -c $HOME/' + rel)
            bw.HOME = os.path.join(ROOT, "tests")  # checkout outside HOME: refuse
            with self.assertRaises(bw.Fail):
                br.hook_command()
        finally:
            br.WINDOWS, bw.HOME = saved
