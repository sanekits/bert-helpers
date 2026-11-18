"""bert-enrol (bert-helpers#18): the remedy the SessionStart hook names.

  python3 -m unittest discover -s tests

Throwaway HOME; no network (bert-enrol never calls the pipe).
"""

import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BIN = os.path.join(ROOT, "bin")
NODE = "agent.self.phishfart"
# bert-pipe clients/pipe-key.py read_keyring: what `sync` accepts.
IDENT_RE = re.compile(
    r"^[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?){0,7}$")
LABEL_RE = re.compile(r"^[\x20-\x7E]{1,64}$")


class Enrol(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.home = os.path.join(self.tmp, "home")
        self.etc = os.path.join(self.home, ".local", "etc", "bert-helpers")
        os.makedirs(self.etc)
        self.node_json({"identity": NODE, "transport": "resident"})
        self.env = {k: v for k, v in os.environ.items() if not k.startswith("BERT_")}
        self.env.update(HOME=self.home, USERPROFILE=self.home)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def node_json(self, cfg):
        with open(os.path.join(self.etc, "node.json"), "w") as f:
            json.dump(dict(cfg, pipe_url="http://127.0.0.1:9"), f)

    def enrol(self, *args):
        p = subprocess.run([sys.executable, os.path.join(BIN, "bert-enrol")] + list(args),
                           env=self.env, capture_output=True, text=True, timeout=20)
        return p.returncode, p.stdout, p.stderr

    def lines(self, out):
        return [x.split("\t") for x in out.splitlines() if "\t" in x]

    def check_line(self, f, scope, path):
        """A line bert-pipe `pipe-key.py sync` accepts, for the key at path."""
        self.assertEqual(len(f), 5)
        ident, sc, h, label, day = f
        self.assertEqual((ident, sc), (NODE, scope))
        self.assertRegex(ident, IDENT_RE)
        self.assertRegex(label, LABEL_RE)
        self.assertRegex(day, r"^\d{4}-\d{2}-\d{2}$")
        with open(path) as fh:
            tok = fh.read().strip()
        self.assertTrue(tok.startswith("bpk1_"))
        self.assertEqual(h, hashlib.sha256(tok.encode()).hexdigest())
        self.assertNotIn(tok, json.dumps(f))
        if os.name == "posix":
            self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)

    def test_unenrolled_resident_node_gets_both_keys(self):
        rc, out, err = self.enrol()
        self.assertEqual(rc, 0, err)
        self.assertIn("bert-enrol: node %s" % NODE, out)
        ls = self.lines(out)
        self.assertEqual([f[1] for f in ls], ["post", "read"])
        self.check_line(ls[0], "post", os.path.join(self.etc, "token"))
        self.check_line(ls[1], "read", os.path.join(self.etc, "read-token"))
        self.assertNotIn("<", out)  # no placeholder for the reader to fill in
        # bert-helpers#21: one plain closing line, the next action, which
        # key each line is, and no warning about a wait
        self.assertEqual(out.splitlines()[-1],
                         "Next: send these lines to Bert. They are bert-report's "
                         "post key and bert-ask's read key; they work once he "
                         "has synced them.")
        self.assertNotIn("hour", out)

    def test_identity_is_the_hooks(self):
        # no identity in node.json: the derived one, as the hook derives it
        self.node_json({"transport": "resident"})
        self.env.update(BERT_NET_HOSTNAME="lan", BERT_NODE_NAME="macbook")
        rc, out, err = self.enrol()
        self.assertEqual(rc, 0, err)
        self.assertEqual({f[0] for f in self.lines(out)}, {"agent.lan.macbook"})

    def test_existing_key_is_kept(self):
        with open(os.path.join(self.etc, "token"), "w") as f:
            f.write("bpk1_already\n")
        rc, out, err = self.enrol()
        self.assertEqual(rc, 0, err)
        self.assertEqual([f[1] for f in self.lines(out)], ["read"])
        self.assertIn("post key: already at", out)
        self.assertEqual(out.splitlines()[-1],
                         "Next: send this line to Bert. It is bert-ask's read "
                         "key; it works once he has synced it.")
        with open(os.path.join(self.etc, "token")) as f:
            self.assertEqual(f.read(), "bpk1_already\n")
        # and again: nothing left to make
        rc, out, _ = self.enrol()
        self.assertEqual((rc, self.lines(out)), (0, []))
        self.assertIn("Nothing to enrol.", out)

    def test_courier_node_makes_no_post_key(self):
        self.node_json({"identity": NODE, "transport": "courier"})
        rc, out, err = self.enrol()
        self.assertEqual(rc, 0, err)
        self.assertEqual([f[1] for f in self.lines(out)], ["read"])
        self.assertFalse(os.path.exists(os.path.join(self.etc, "token")))

    def test_empty_key_file_fails_loudly(self):
        open(os.path.join(self.etc, "token"), "w").close()
        rc, out, err = self.enrol()
        self.assertEqual(rc, 1)
        self.assertIn("exists but is empty", err)
        self.assertFalse(os.path.exists(os.path.join(self.etc, "read-token")))

    def test_checks_all_keys_before_making_any(self):
        open(os.path.join(self.etc, "read-token"), "w").close()
        rc, _, err = self.enrol()
        self.assertEqual(rc, 1)
        self.assertIn("read-token exists but is empty", err)
        self.assertFalse(os.path.exists(os.path.join(self.etc, "token")))

    def test_no_node_json_fails_loudly(self):
        os.remove(os.path.join(self.etc, "node.json"))
        rc, _, err = self.enrol()
        self.assertEqual(rc, 1)
        self.assertIn("run bert-node-setup", err)

    def test_takes_no_arguments(self):
        rc, _, err = self.enrol(NODE)
        self.assertEqual(rc, 2)
        self.assertIn("takes no arguments", err)


if __name__ == "__main__":
    unittest.main()
