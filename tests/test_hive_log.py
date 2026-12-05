"""hive_log and the hive-log CLI (bert-architecture#51, design §2-§8).

  python3 -m unittest discover -s tests

Every case runs against a throwaway HOME and log directory.
"""

import datetime
import hashlib
import io
import logging
import os
import re
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "lib"))
import hive_log  # noqa: E402

CLI = os.path.join(ROOT, "bin", "hive-log")
LINE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}[-+]\d{2}:\d{2} "
                     r"(DEBUG|INFO|WARNING|ERROR) testhost [a-z0-9-]+ ")

# Real-shaped fakes. None of these is a live credential.
SECRETS = {
    "ghp": "ghp_" + "A1b2C3d4E5" * 4,
    "gho": "gho_" + "Z9y8X7w6V5" * 4,
    "pat": "github_pat_" + "11ABCDEFG0" * 5,
    "sk": "sk-ant-api03-" + "q" * 40,
    "pw": "hunter2-correct-horse",
    "bearer": "eyJhbGciOiJIUzI1NiJ9.payload.sig",
    "pem": "MIIEvQIBADANBgkqhkiG9w0BAQEFAASCBKcwggSjAgEAAoIBAQ",
}


class Base(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.mkdtemp()
        self.logdir = os.path.join(self.home, "logs")
        os.makedirs(self.logdir)
        self.env = dict(os.environ, HOME=self.home)
        self.env.pop("HIVE_LOG_LEVEL", None)
        self.patch = mock.patch.dict(os.environ, {"HOME": self.home}, clear=False)
        self.patch.start()
        os.environ.pop("HIVE_LOG_LEVEL", None)
        hive_log.write_conf("testhost", "tester", self.logdir)

    def tearDown(self):
        hive_log._reset()
        self.patch.stop()

    def cli(self, *args, env=None, check=True):
        r = subprocess.run([sys.executable, CLI] + list(args), env=env or self.env,
                           capture_output=True, text=True)
        if check and r.returncode != 0:
            self.fail("hive-log %s: rc=%d\n%s" % (" ".join(args), r.returncode, r.stderr))
        return r

    def day_text(self, component):
        path = os.path.join(self.logdir, "%s-%s.log" % (
            component, hive_log.now().strftime("%Y-%m-%d")))
        with open(path, "rb") as f:
            return f.read()

    def lines(self, component):
        return self.day_text(component).decode("utf-8").splitlines()

    def in_process(self, component="unit"):
        with mock.patch.object(sys, "stderr", io.StringIO()):
            hive_log.setup(component)
        # setup() bound its stderr handler to the patched stream; rebind
        for h in hive_log._state["handlers"]:
            if isinstance(h, logging.StreamHandler) and not isinstance(h, hive_log.DayFileHandler):
                h.setStream(io.StringIO())
        return logging.getLogger(component)


class Format(Base):
    def test_line_shape_ny_time_and_kv(self):
        log = self.in_process()
        log.info("task launched", extra=hive_log.kv(task="k-20261128-x", pr="sanekits/bert-threads#43",
                                                     note="two words"))
        (line,) = self.lines("unit")
        self.assertRegex(line, LINE_RE)
        self.assertIn(" unit task launched task=k-20261128-x pr=sanekits/bert-threads#43 "
                      "note=\"two words\"", line)
        t = datetime.datetime.fromisoformat(line.split(" ")[0])
        self.assertEqual(t.utcoffset(), hive_log.now().utcoffset())

    def test_message_equals_and_newlines_escaped(self):
        log = self.in_process()
        log.info("a=b\nsecond line")
        (line,) = self.lines("unit")
        self.assertIn("a\\=b\\nsecond line", line)
        self.assertNotIn(" a=b", line)

    def test_exception_is_one_line(self):
        log = self.in_process()
        try:
            raise ValueError("boom")
        except ValueError:
            log.exception("it failed")
        (line,) = self.lines("unit")
        self.assertRegex(line, r' ERROR .* it failed exc="Traceback.*\\n.*ValueError: boom"$')

    def test_no_carriage_return(self):
        log = self.in_process()
        log.info("crlf\r\nhere", extra=hive_log.kv(v="x\r\ny"))
        data = self.day_text("unit")
        self.assertNotIn(b"\r", data)
        self.assertEqual(data.count(b"\n"), 1)

    def test_cap_8k_after_redaction(self):
        log = self.in_process()
        big = "x" * 20000
        log.info("big", extra=hive_log.kv(blob=big, token=SECRETS["ghp"]))
        data = self.day_text("unit")
        self.assertLessEqual(len(data), hive_log.LINE_MAX)
        self.assertTrue(data.endswith(b"\n"))
        self.assertRegex(data.decode(), r" truncated=\d+\n$")
        self.assertNotIn(SECRETS["ghp"].encode(), data)

    def test_cap_does_not_split_utf8(self):
        line = hive_log.cap("é" * 9000)
        self.assertLessEqual(len(line), hive_log.LINE_MAX)
        line.decode("utf-8")  # raises if a character was cut

    def test_bad_key_refused(self):
        with self.assertRaises(ValueError):
            hive_log.kv(**{"bad key": 1})

    def test_setup_twice_raises(self):
        self.in_process()
        with self.assertRaises(hive_log.HiveLogError):
            hive_log.setup("unit")


class Redaction(Base):
    def test_no_secret_reaches_the_file(self):
        log = self.in_process()
        log.info("message carries %s and %s" % (SECRETS["ghp"], SECRETS["pat"]))
        log.info("kv", extra=hive_log.kv(token=SECRETS["gho"], api_key=SECRETS["sk"],
                                         password=SECRETS["pw"], x_cookie="c=" + SECRETS["pw"]))
        log.info("message password=%s" % SECRETS["pw"])
        log.info("headers %s" % {"Authorization": "token " + SECRETS["ghp"],
                                 "Accept": "application/json"})
        log.info("Authorization: Bearer %s" % SECRETS["bearer"])
        log.info("curl -H 'authorization: %s'" % SECRETS["bearer"])
        try:
            raise RuntimeError("auth failed for %s password=%s" % (SECRETS["sk"], SECRETS["pw"]))
        except RuntimeError:
            log.exception("call failed", extra=hive_log.kv(secret=SECRETS["pw"]))
        log.info("key -----BEGIN OPENSSH PRIVATE KEY-----\n%s\n-----END OPENSSH PRIVATE KEY----- done"
                 % SECRETS["pem"])
        data = self.day_text("unit")
        for name, secret in SECRETS.items():
            self.assertNotIn(secret.encode(), data, "%s leaked:\n%s" % (name, data.decode()))
        self.assertIn(b"Authorization': 'token ***'", data)
        self.assertIn(b"Bearer ***", data)

    def test_sha256_survives(self):
        log = self.in_process()
        h = hashlib.sha256(b"payload").hexdigest()
        log.info("posted", extra=hive_log.kv(bytes=7, sha256=h, envelope="e-1"))
        self.assertIn(("sha256=" + h).encode(), self.day_text("unit"))


class Jobs(Base):
    def test_ok_job(self):
        log = self.in_process()
        with hive_log.job(log, "pass", pass_id="p-1") as j:
            j.set(launched=3)
        start, end = self.lines("unit")
        self.assertIn(" INFO ", start)
        self.assertIn("pass start pass_id=p-1", start)
        self.assertRegex(end, r" INFO .* pass end pass_id=p-1 outcome=ok ms=\d+ launched=3$")

    def test_exception_writes_error_end_line_and_reraises(self):
        log = self.in_process()
        with self.assertRaises(ConnectionError):
            with hive_log.job(log, "pass") as j:
                j.set(stage="search")
                raise ConnectionError("gh: connection reset")
        start, end = self.lines("unit")
        self.assertRegex(end, r" ERROR .* pass end outcome=error ms=\d+ stage=search "
                              r"reason=\"ConnectionError: gh: connection reset\" exc=\"Traceback")

    def test_aborted_without_exception_is_error_level(self):
        log = self.in_process()
        with hive_log.job(log, "pass") as j:
            j.set(outcome="aborted", stage="push", reason="non-fast-forward")
        end = self.lines("unit")[-1]
        self.assertRegex(end, r" ERROR .* pass end outcome=aborted ms=\d+ stage=push reason=non-fast-forward$")

    def test_keyboard_interrupt_is_aborted(self):
        log = self.in_process()
        with self.assertRaises(KeyboardInterrupt):
            with hive_log.job(log, "pass"):
                raise KeyboardInterrupt()
        self.assertIn("outcome=aborted", self.lines("unit")[-1])

    def test_clean_exit_is_ok(self):
        log = self.in_process()
        with self.assertRaises(SystemExit):
            with hive_log.job(log, "pass"):
                sys.exit(0)
        self.assertIn("outcome=ok", self.lines("unit")[-1])


class SetupFailsLoudly(Base):
    def test_missing_conf(self):
        os.unlink(hive_log.conf_path())
        r = self.cli("unit", "INFO", "x", check=False)
        self.assertEqual(r.returncode, 1)
        self.assertIn("log.conf is missing; run: hive-log setup", r.stderr)

    def test_missing_dir(self):
        os.rmdir(self.logdir)
        r = self.cli("unit", "INFO", "x", check=False)
        self.assertEqual(r.returncode, 1)
        self.assertIn("is the store mounted?", r.stderr)
        self.assertFalse(os.path.exists(self.logdir))

    def test_bad_level_env(self):
        r = self.cli("unit", "INFO", "x", env=dict(self.env, HIVE_LOG_LEVEL="info"), check=False)
        self.assertEqual(r.returncode, 1)
        self.assertIn("HIVE_LOG_LEVEL='info'", r.stderr)

    def test_missing_tz(self):
        with mock.patch.object(hive_log, "TZ_NAME", "Nowhere/Atlantis"):
            with self.assertRaisesRegex(hive_log.HiveLogError, "run setup.sh bert-helpers"):
                hive_log.setup("unit")

    def test_root_already_configured(self):
        h = logging.NullHandler()
        logging.getLogger().addHandler(h)
        try:
            with self.assertRaisesRegex(hive_log.HiveLogError, "already configured"):
                hive_log.setup("unit")
        finally:
            logging.getLogger().removeHandler(h)

    def test_conf_force(self):
        other = tempfile.mkdtemp()
        with self.assertRaisesRegex(hive_log.HiveLogError, "--force"):
            hive_log.write_conf("testhost", "tester", other)
        hive_log.write_conf("testhost", "tester", other, force=True)
        self.assertEqual(hive_log.read_conf()["dir"], other)


class Verbose(Base):
    def test_default_info_drops_debug(self):
        self.cli("unit", "DEBUG", "hidden")
        self.assertFalse(os.path.exists(os.path.join(
            self.logdir, "unit-%s.log" % hive_log.now().strftime("%Y-%m-%d"))))

    def test_env_debug_is_announced(self):
        r = self.cli("unit", "DEBUG", "shown", env=dict(self.env, HIVE_LOG_LEVEL="DEBUG"))
        lines = self.lines("unit")
        self.assertRegex(lines[0], r" WARNING .* verbose logging ON for unit until the end of this "
                                   r"run \(HIVE_LOG_LEVEL\)")
        self.assertIn("this is a lot of text", r.stderr)
        self.assertIn(" DEBUG ", lines[1])

    def test_verbose_file_and_expiry(self):
        self.cli("verbose", "unit", "--for", "1h")
        self.cli("unit", "DEBUG", "shown")
        self.assertIn("verbose logging ON for unit until", self.lines("unit")[0])
        self.assertIn("(hive-log verbose)", self.lines("unit")[0])
        # expire it
        past = (hive_log.now() - datetime.timedelta(minutes=1)).isoformat(timespec="seconds")
        with open(hive_log.verbose_path("unit"), "w") as f:
            f.write(past + "\n")
        self.cli("unit", "DEBUG", "hidden")
        tail = self.lines("unit")[-1]
        self.assertRegex(tail, r" INFO .* verbose expired at .*; file removed")
        self.assertFalse(os.path.exists(hive_log.verbose_path("unit")))
        self.assertNotIn("hidden", self.day_text("unit").decode())

    def test_verbose_limits(self):
        r = self.cli("verbose", "unit", "--for", "25h", check=False)
        self.assertEqual(r.returncode, 1)
        self.assertIn("at most 24h", r.stderr)
        self.cli("verbose", "unit")
        self.cli("verbose", "unit", "--off")
        self.assertFalse(os.path.exists(hive_log.verbose_path("unit")))


class Cli(Base):
    def test_write_with_fields(self):
        self.cli("mark-queue", "WARNING", "retry", "task=k-1", "attempt=2")
        (line,) = self.lines("mark-queue")
        self.assertRegex(line, r" WARNING testhost mark-queue retry task=k-1 attempt=2$")

    def test_setup_create(self):
        new = os.path.join(self.home, "state", "log")
        self.cli("setup", "--host", "bert-vm", "--user", "bert", "--dir", new, "--create", "--force")
        self.assertTrue(os.path.isdir(new))
        self.assertEqual(os.stat(new).st_mode & 0o777, 0o700)
        self.assertEqual(hive_log.read_conf(), {"host": "bert-vm", "user": "bert", "dir": new})


class Readers(Base):
    def write(self, rel, lines, partial=None):
        path = os.path.join(self.store, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", newline="\n") as f:
            f.write("".join(l + "\n" for l in lines))
            if partial:
                f.write(partial)

    def setUp(self):
        super().setUp()
        self.store = tempfile.mkdtemp()
        self.write("bert-vm/bert/bert-drive-2026-12-04.log", [
            "2026-12-04T10:00:00.000-05:00 INFO bert-vm bert-drive pass start pass=p-1",
            "2026-12-04T10:00:02.000-05:00 ERROR bert-vm bert-drive pass end pass=p-1 outcome=aborted",
        ], partial="2026-12-04T10:00:03.000-05:00 ERROR bert-vm bert-drive half")
        self.write("stablebeast/hive/mark-queue-2026-12-04.log", [
            "2026-12-04T10:00:01.000-05:00 WARNING stablebeast mark-queue retry task=k-1",
            "not a log line",
        ])
        self.write("stablebeast/hive/notes.txt", ["ignored"])

    def test_scan_orders_filters_and_skips_partial(self):
        r = self.cli("scan", "--store", self.store, "--level", "WARNING")
        out = r.stdout.splitlines()
        self.assertEqual(len(out), 2)
        self.assertIn("mark-queue retry", out[0])
        self.assertIn("pass end", out[1])
        self.assertNotIn("half", r.stdout)
        self.assertIn("1 line(s) not in the standard format", r.stderr)

    def test_scan_kv_host_since(self):
        out = self.cli("scan", "--store", self.store, "pass=p-1").stdout.splitlines()
        self.assertEqual(len(out), 2)
        out = self.cli("scan", "--store", self.store, "--host", "stablebeast").stdout.splitlines()
        self.assertEqual(len(out), 1)
        out = self.cli("scan", "--store", self.store, "--since",
                       "2026-12-04T10:00:01.500").stdout.splitlines()
        self.assertEqual(len(out), 1)

    def test_scan_missing_store_fails(self):
        r = self.cli("scan", "--store", os.path.join(self.store, "nope"), check=False)
        self.assertEqual(r.returncode, 1)
        self.assertIn("is it mounted?", r.stderr)

    def test_prune_store(self):
        old = (hive_log.now().date() - datetime.timedelta(days=181)).isoformat()
        self.write("stablebeast/hive/q-%s.log" % old, ["x"])
        r = self.cli("prune", "--store", self.store)
        self.assertIn("1 day file(s) pruned (store)", r.stdout)
        self.assertFalse(os.path.exists(os.path.join(self.store, "stablebeast/hive/q-%s.log" % old)))
        self.assertTrue(os.path.exists(os.path.join(self.store, "bert-vm/bert/bert-drive-2026-12-04.log")))

    def test_prune_local_waits_for_ship(self):
        today = hive_log.now().date()
        old = [(today - datetime.timedelta(days=d)).isoformat() for d in (30, 20)]
        for d in old:
            open(os.path.join(self.logdir, "bert-drive-%s.log" % d), "w").close()
        r = self.cli("prune")
        self.assertIn("nothing pruned", r.stdout)
        # a ship that started 25 days ago covered only the 30-day-old file
        os.makedirs(hive_log.state_dir(), exist_ok=True)
        with open(hive_log.ship_ok_path(), "w") as f:
            f.write((hive_log.now() - datetime.timedelta(days=25)).isoformat() + "\n")
        r = self.cli("prune")
        self.assertIn("1 day file(s) pruned (local)", r.stdout)
        self.assertFalse(os.path.exists(os.path.join(self.logdir, "bert-drive-%s.log" % old[0])))
        self.assertTrue(os.path.exists(os.path.join(self.logdir, "bert-drive-%s.log" % old[1])))


if __name__ == "__main__":
    unittest.main()
