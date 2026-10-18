#!/usr/bin/env python3
"""Outbox race test for bert-daemon (R1).

Writers append to outbox files in a tight loop while the daemon drains
them against a local fake pipe. Passes when every line arrives exactly
once. Stdlib only; no network beyond 127.0.0.1, no real hive secret.

  python3 tests/test-outbox-race.py
  BERT_DAEMON=/path/to/other/bert-daemon python3 tests/test-outbox-race.py
"""

import importlib.machinery
import importlib.util
import json
import logging
import os
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

LINES_PER_WRITER = 1500
WRITERS = ("session-a", "session-b", "manual")
DEADLINE = 120  # seconds to deliver everything after the writers stop

received = []
received_lock = threading.Lock()


class FakePipe(BaseHTTPRequestHandler):
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        with received_lock:
            received.append(body)
        out = json.dumps({"id": body["id"]}).encode()
        self.send_response(201)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)

    def log_message(self, *args):
        pass


def load_daemon(home):
    # The daemon computes its paths from ~ at import time.
    os.environ["HOME"] = home
    os.environ["USERPROFILE"] = home
    os.environ["MAILBOX_SECRET"] = "test-secret-not-real"
    os.environ["BERT_NODE_IDENTITY"] = "agent.self.racetest"
    path = os.environ.get("BERT_DAEMON") or os.path.join(
        os.path.dirname(os.path.abspath(__file__)), "..", "bin", "bert-daemon")
    sys.dont_write_bytecode = True  # no __pycache__ next to bin/
    loader = importlib.machinery.SourceFileLoader("bert_daemon", path)
    spec = importlib.util.spec_from_loader("bert_daemon", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    mod.log.setLevel(logging.WARNING)
    return mod


def writer(outbox, name, sent):
    path = os.path.join(outbox, name + ".jsonl")
    for i in range(LINES_PER_WRITER):
        text = "%s-%d" % (name, i)
        line = json.dumps({"kind": "status", "text": text})
        while True:
            try:
                with open(path, "a") as f:
                    f.write(line + "\n")
                break
            except PermissionError:
                time.sleep(0.001)  # Windows: rename in progress
        sent.append(text)


def main():
    home = tempfile.mkdtemp(prefix="bert-race-")
    server = ThreadingHTTPServer(("127.0.0.1", 0), FakePipe)
    threading.Thread(target=server.serve_forever, daemon=True).start()

    etc = os.path.join(home, ".local", "etc", "bert-helpers")
    os.makedirs(etc)
    with open(os.path.join(etc, "node.json"), "w") as f:
        json.dump({"pipe_url": "http://127.0.0.1:%d" % server.server_port}, f)

    mod = load_daemon(home)
    daemon = mod.Daemon()
    daemon.signed_in = True  # sign-in is not under test

    sent = {name: [] for name in WRITERS}
    threads = [threading.Thread(target=writer, args=(daemon.outbox, n, sent[n]))
               for n in WRITERS]
    for t in threads:
        t.start()
    while any(t.is_alive() for t in threads):
        daemon.drain()
    deadline = time.time() + DEADLINE
    while os.listdir(daemon.outbox) and time.time() < deadline:
        daemon.drain()
    server.shutdown()

    expected = [text for name in WRITERS for text in sent[name]]
    got = [e["text"] for e in received]
    missing = set(expected) - set(got)
    dupes = len(got) - len(set(got))
    leftover = os.listdir(daemon.outbox)
    misordered = [name for name in WRITERS
                  if [t for t in got if t.rsplit("-", 1)[0] == name] != sent[name]]
    print("sent %d, delivered %d, missing %d, duplicates %d, leftover %s"
          % (len(expected), len(got), len(missing), dupes, leftover))
    if missing:
        print("first missing: %s" % sorted(missing)[:5])
    if misordered:
        print("out of order: %s" % misordered)
    ok = not missing and not dupes and not leftover and not misordered
    print("PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
