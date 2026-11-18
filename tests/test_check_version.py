"""bert-daemon --check-version and the daemon.lock record (#23).

  python3 -m unittest discover -s tests

Each case runs against a throwaway HOME. A held lock is simulated by
this process taking the flock, as a running daemon would.
"""

import fcntl
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DAEMON = os.path.join(ROOT, "bin", "bert-daemon")
with open(os.path.join(ROOT, "version")) as _f:
    VERSION = _f.read().strip()


class CheckVersion(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.etc = os.path.join(self.tmp, ".local", "etc", "bert-helpers")
        self.share = os.path.join(self.tmp, ".local", "share", "bert-helpers")
        os.makedirs(self.etc)
        os.makedirs(self.share)
        self.lock = os.path.join(self.share, "daemon.lock")
        self.held = None
        self.env = {k: v for k, v in os.environ.items()
                    if not k.startswith(("BERT_", "CLAUDE", "MAILBOX_"))}
        self.env.update(HOME=self.tmp)

    def tearDown(self):
        if self.held:
            self.held.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def node(self, transport):
        with open(os.path.join(self.etc, "node.json"), "w") as f:
            json.dump({"identity": "agent.test.node", "transport": transport}, f)

    def hold(self, content):
        self.held = open(self.lock, "w")
        fcntl.flock(self.held, fcntl.LOCK_EX | fcntl.LOCK_NB)
        self.held.write(content)
        self.held.flush()

    def run_daemon(self, *args):
        p = subprocess.run([sys.executable, DAEMON] + list(args), env=self.env,
                           capture_output=True, text=True, timeout=20)
        return p.returncode, p.stdout, p.stderr

    def record(self, pid, version, mode):
        return json.dumps({"pid": pid, "version": version, "mode": mode}) + "\n"

    # -- --check-version --------------------------------------------

    def test_stale_resident_names_the_fix(self):
        self.node("resident")
        self.hold(self.record(4242, "0.2.0", "resident"))
        rc, out, err = self.run_daemon("--check-version")
        self.assertEqual(rc, 0, err)
        self.assertEqual(out, "bert-daemon is still running 0.2.0; it switches to %s "
                         "on its next start: kill 4242, then open a Claude Code "
                         "session\n" % VERSION)

    def test_pre_record_daemon_pid_only(self):
        self.node("resident")
        self.hold("4242")
        rc, out, err = self.run_daemon("--check-version")
        self.assertEqual(rc, 0, err)
        self.assertIn("still running a version from before 0.3.2", out)
        self.assertIn("kill 4242,", out)
        self.assertEqual(out.count("\n"), 1)

    def test_current_daemon_says_nothing(self):
        self.node("resident")
        self.hold(self.record(4242, VERSION, "resident"))
        self.assertEqual(self.run_daemon("--check-version"), (0, "", ""))

    def test_no_daemon_says_nothing(self):
        self.node("resident")
        self.assertEqual(self.run_daemon("--check-version"), (0, "", ""))
        with open(self.lock, "w") as f:  # left by a daemon that has exited
            f.write(self.record(4242, "0.2.0", "resident"))
        self.assertEqual(self.run_daemon("--check-version"), (0, "", ""))

    def test_no_node_json_means_resident(self):
        self.hold(self.record(4242, "0.2.0", "resident"))
        rc, out, _ = self.run_daemon("--check-version")
        self.assertIn("kill 4242", out)

    def test_scheduled_node_says_nothing(self):
        self.node("scheduled")
        self.hold("4242")  # a --once run in flight
        self.assertEqual(self.run_daemon("--check-version"), (0, "", ""))

    def test_once_holder_says_nothing(self):
        self.node("resident")
        self.hold(self.record(4242, "0.2.0", "once"))
        self.assertEqual(self.run_daemon("--check-version"), (0, "", ""))

    def test_unreadable_record_is_loud(self):
        self.node("resident")
        self.hold("{garbage")
        rc, out, err = self.run_daemon("--check-version")
        self.assertEqual((rc, out), (1, ""))
        self.assertIn("unreadable", err)

    # -- the record --------------------------------------------------

    def test_daemon_writes_record(self):
        # No credential: the daemon fails after taking the lock, so the
        # record it wrote is still in the file.
        rc, _, _ = self.run_daemon("--once")
        self.assertEqual(rc, 1)
        with open(self.lock) as f:
            rec = json.loads(f.read())
        self.assertEqual((rec["version"], rec["mode"]), (VERSION, "once"))
        self.assertIsInstance(rec["pid"], int)

    def test_losing_instance_keeps_holders_record(self):
        held = self.record(4242, "0.2.0", "resident")
        self.hold(held)
        rc, _, err = self.run_daemon("--once")
        self.assertEqual(rc, 0)
        self.assertIn("another instance is running", err)
        with open(self.lock) as f:
            self.assertEqual(f.read(), held)


if __name__ == "__main__":
    unittest.main()
