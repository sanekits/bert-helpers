"""Codex walk-in (bert-helpers#25): kit profile, host codex, bert_codex.

  python3 -m unittest discover -s tests

Throwaway HOME and git tree, fake pipe on 127.0.0.1. bert_codex runs
in a child python (it pins BERT_HELPERS_PROFILE at import), with a fake
app server standing in for `codex app-server`; the real one is exercised
by hand (README, Codex).
"""

import json
import os
import subprocess
import sys
import textwrap
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import test_walkin as tw  # noqa: E402
from test_walkin import BIN, ROOT, Pipe  # noqa: E402

# test_walkin's fixture (throwaway HOME, git tree, fake pipe) without its
# test_ methods, so they don't run again here.
Walkin = type("Walkin", (unittest.TestCase,),
              {k: v for k, v in vars(tw.Walkin).items() if not k.startswith("test_")})

CODEX_NODE = "agent.stablebeast.codex"
THREAD = "01a21439-44cf-7d20-a2a7-d71318b5b0c9"


class CodexProfile(Walkin):
    def setUp(self):
        super().setUp()
        self.cetc = self.etc + ".codex"
        self.cshare = self.share + ".codex"
        os.makedirs(self.cetc)
        self.codex_json({"identity": CODEX_NODE, "transport": "scheduled", "host": "codex"})
        with open(os.path.join(self.cetc, "token"), "w") as f:
            f.write("bpk1_codex\n")
        self.cenv = dict(self.env, BERT_HELPERS_PROFILE="codex")

    def codex_json(self, cfg):
        cfg = dict(cfg, pipe_url="http://127.0.0.1:%d" % self.srv.server_port)
        with open(os.path.join(self.cetc, "node.json"), "w") as f:
            json.dump(cfg, f)

    def chook(self, sid=THREAD):
        p = subprocess.run([os.path.join(BIN, "bert-provision")],
                           input=json.dumps({"session_id": sid, "source": "startup",
                                             "cwd": self.tree,
                                             "hook_event_name": "SessionStart"}),
                           env=self.cenv, capture_output=True, text=True, timeout=20)
        return p.returncode, p.stdout, p.stderr

    def ctool(self, name, *args, env=None):
        e = dict(self.cenv, **(env if env is not None else {"CODEX_THREAD_ID": THREAD}))
        p = subprocess.run([sys.executable, os.path.join(BIN, name)] + list(args),
                           env=e, capture_output=True, text=True, cwd=self.tree,
                           timeout=20)
        return p.returncode, p.stdout, p.stderr

    def coutbox(self, stem=THREAD):
        path = os.path.join(self.cshare, "outbox", stem + ".jsonl")
        if not os.path.exists(path):
            return []
        with open(path) as f:
            return [json.loads(x) for x in f.read().splitlines()]

    def test_profile_is_its_own_node(self):
        rc, out, err = self.chook()
        self.assertEqual(rc, 0, err)
        self.assertTrue(os.path.exists(os.path.join(self.cshare, "sessions", THREAD + ".json")))
        self.assertFalse(os.path.exists(os.path.join(self.share, "sessions")))
        rc, out, err = self.ctool("bert-report", "status", "from codex")
        self.assertEqual(rc, 0, err)
        lines = self.coutbox()
        self.assertEqual(len(lines), 1)
        self.assertEqual(lines[0]["session"], THREAD)
        self.assertEqual(lines[0]["ws"]["host"], CODEX_NODE)
        self.assertFalse(os.path.exists(os.path.join(self.share, "outbox")))
        p = subprocess.run([sys.executable, os.path.join(BIN, "bert-daemon"), "--once"],
                           env=self.cenv, capture_output=True, text=True, timeout=30)
        self.assertEqual(p.returncode, 0, p.stderr)
        reports = [(a, b) for a, b in Pipe.posts if b.get("kind") == "status"
                   and b.get("text") == "from codex"]
        self.assertEqual(len(reports), 1)
        self.assertEqual(reports[0][0], "Bearer bpk1_codex")
        self.assertEqual(reports[0][1]["from"], CODEX_NODE)

    def test_codex_host_reads_codex_thread_id(self):
        self.assertEqual(self.chook()[0], 0)
        rc, out, err = self.ctool("bert-report", "status", "x",
                                  env={"CLAUDE_CODE_SESSION_ID": THREAD})
        self.assertEqual(rc, 1)
        self.assertIn("CODEX_THREAD_ID", err)
        self.assertIn("Codex", err)

    def test_claude_host_unchanged(self):
        self.assertEqual(self.hook()[0], 0)
        rc, out, err = self.tool("bert-report", "status", "x")
        self.assertEqual(rc, 0, err)
        self.assertEqual(self.outbox()[0]["ws"]["host"], "agent.stablebeast.hive")

    def test_codex_awareness(self):
        rc, out, err = self.chook()
        self.assertEqual(rc, 0, err)
        o = json.loads(out)
        ctx = o["hookSpecificOutput"]["additionalContext"]
        self.assertIn("\n  bert-report status", ctx)
        self.assertIn("write_stdin", ctx)
        self.assertNotIn("run_in_background", ctx)
        self.assertNotIn("SendMessage", ctx)
        self.assertNotIn(BIN, ctx)  # by name: the sandbox rule matches the first word
        self.assertIn("bert-ws name", o["systemMessage"])

    def test_bad_profile_name(self):
        e = dict(self.env, BERT_HELPERS_PROFILE="../hive")
        for tool in ("bert-report", "bert-daemon"):
            p = subprocess.run([sys.executable, os.path.join(BIN, tool), "status", "x"],
                               env=e, capture_output=True, text=True, timeout=20)
            self.assertEqual(p.returncode, 1, tool)
            self.assertIn("not a profile name", p.stderr)

    def test_profile_outbox_must_be_its_own(self):
        self.codex_json({"identity": CODEX_NODE, "transport": "scheduled", "host": "codex",
                         "outbox": "~/.local/share/bert-helpers/outbox"})
        rc, out, err = self.chook()
        self.assertEqual(rc, 2)
        self.assertIn("outside this profile", self.read(os.path.join(self.cshare, "hook.log")))

    def test_bad_host(self):
        self.codex_json({"identity": CODEX_NODE, "transport": "scheduled", "host": "gemini"})
        rc, out, err = self.chook()
        self.assertEqual(rc, 2)

    def read(self, path):
        with open(path) as f:
            return f.read()


CHILD = textwrap.dedent("""
    import json, os, sys
    sys.path.insert(0, os.path.join(%(root)r, "lib"))
    import bert_codex as bc
    import bert_walkin as bw

    class Fake:
        trusted = %(trusted)r
        calls = []
        def __init__(self, codex, home):
            pass
        def call(self, method, params):
            Fake.calls.append([method, params])
            if method == "hooks/list":
                hooks = json.load(open(os.path.join(bc.codex_home(), "hooks.json")))
                n = sum(1 for g in hooks["hooks"]["SessionStart"] for h in g["hooks"]
                        if h["command"] == bc.hook_command())
                st = "trusted" if Fake.trusted else "untrusted"
                if any(c[0] == "config/value/write" and c[1]["keyPath"] == "hooks.state"
                       for c in Fake.calls) and %(trust_sticks)r:
                    st = "trusted"
                return {"data": [{"hooks": [{
                    "eventName": "sessionStart", "key": "K", "currentHash": "sha256:h",
                    "sourcePath": os.path.join(bc.codex_home(), "hooks.json"),
                    "command": bc.hook_command(), "trustStatus": st,
                    "enabled": True}] * n}]}
            return {"status": "ok"}
        def close(self):
            pass

    try:
        msgs = bc.register(%(ident)r, server=Fake)
        print(json.dumps({"ok": msgs, "calls": Fake.calls}))
    except bw.Fail as e:
        print(json.dumps({"fail": str(e), "calls": Fake.calls}))
""")


class CodexSetup(Walkin):
    def setUp(self):
        super().setUp()
        self.codex = os.path.join(self.home, ".codex")

    def run_setup(self, ident=CODEX_NODE, trusted=False, trust_sticks=True, env=None):
        code = CHILD % {"root": ROOT, "trusted": trusted, "ident": ident,
                        "trust_sticks": trust_sticks}
        p = subprocess.run([sys.executable, "-I", "-c", code],
                           env=dict(self.env, **(env or {})),
                           capture_output=True, text=True, timeout=30)
        self.assertEqual(p.returncode, 0, p.stderr)
        return json.loads(p.stdout)

    def hooks(self):
        with open(os.path.join(self.codex, "hooks.json")) as f:
            return json.load(f)

    def test_fresh_setup(self):
        r = self.run_setup()
        self.assertIn("ok", r, r)
        with open(os.path.join(self.etc + ".codex", "node.json")) as f:
            cfg = json.load(f)
        self.assertEqual((cfg["identity"], cfg["transport"], cfg["host"]),
                         (CODEX_NODE, "resident", "codex"))
        self.assertNotIn("outbox", cfg)  # the template's is the login node's
        cmds = [h["command"] for g in self.hooks()["hooks"]["SessionStart"] for h in g["hooks"]]
        self.assertEqual(cmds, ["BERT_HELPERS_PROFILE=codex " + os.path.join(BIN, "bert-provision")])
        with open(os.path.join(self.codex, "rules", "bert-helpers.rules")) as f:
            rules = f.read()
        for t in ("bert-report", "bert-ask", "bert-ws"):
            self.assertIn('pattern=["%s"]' % t, rules)
        writes = [c[1] for c in r["calls"] if c[0] == "config/value/write"]
        self.assertEqual(writes[0]["keyPath"], "shell_environment_policy.set.BERT_HELPERS_PROFILE")
        self.assertEqual(writes[0]["value"], "codex")
        self.assertEqual(writes[1], {"keyPath": "hooks.state", "mergeStrategy": "upsert",
                                     "value": {"K": {"trusted_hash": "sha256:h"}}})
        self.assertTrue(any("bert-enrol" in m for m in r["ok"]))

    def test_already_trusted_writes_no_trust(self):
        r = self.run_setup(trusted=True)
        self.assertIn("ok", r, r)
        self.assertFalse(any(c[1].get("keyPath") == "hooks.state" for c in r["calls"]))

    def test_trust_that_does_not_stick_fails(self):
        r = self.run_setup(trust_sticks=False)
        self.assertIn("still shows the hook", r.get("fail", ""))

    def test_keeps_other_hooks_and_replaces_stale_entry(self):
        os.makedirs(self.codex)
        other = {"type": "command", "command": "/usr/bin/other-hook"}
        stale = {"type": "command", "command": "/old/clone/bin/bert-provision"}
        with open(os.path.join(self.codex, "hooks.json"), "w") as f:
            json.dump({"hooks": {"SessionStart": [{"hooks": [other]}, {"hooks": [stale]}],
                                 "Stop": [{"hooks": [other]}]}}, f)
        r = self.run_setup()
        self.assertIn("ok", r, r)
        h = self.hooks()["hooks"]
        self.assertEqual(h["Stop"], [{"hooks": [other]}])
        cmds = [x["command"] for g in h["SessionStart"] for x in g["hooks"]]
        self.assertEqual(cmds, ["/usr/bin/other-hook",
                                "BERT_HELPERS_PROFILE=codex " + os.path.join(BIN, "bert-provision")])
        self.assertIn("ok", self.run_setup())
        self.assertEqual(self.hooks()["hooks"]["SessionStart"], h["SessionStart"])

    def test_unparseable_hooks_json_fails(self):
        os.makedirs(self.codex)
        with open(os.path.join(self.codex, "hooks.json"), "w") as f:
            f.write("{nope")
        r = self.run_setup()
        self.assertIn("not valid JSON", r.get("fail", ""))

    def test_foreign_rules_file_refused(self):
        os.makedirs(os.path.join(self.codex, "rules"))
        with open(os.path.join(self.codex, "rules", "bert-helpers.rules"), "w") as f:
            f.write('prefix_rule(pattern=["rm"], decision="allow")\n')
        r = self.run_setup()
        self.assertIn("isn't ours", r.get("fail", ""))

    def test_other_profile_refused(self):
        code = CHILD % {"root": ROOT, "trusted": False, "ident": CODEX_NODE,
                        "trust_sticks": True}
        p = subprocess.run([sys.executable, "-I", "-c", code],
                           env=dict(self.env, BERT_HELPERS_PROFILE="other"),
                           capture_output=True, text=True, timeout=30)
        self.assertEqual(p.returncode, 1)
        self.assertIn("profile codex", p.stderr)


if __name__ == "__main__":
    unittest.main()
