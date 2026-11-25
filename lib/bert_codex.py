"""bert_codex — register the bert walk-in with Codex (bert-helpers#26).

Run by the bert-helpers kit's `bert-codex-setup` (Stabledog/local.bin),
once per machine and again after a change. Idempotent.

Codex in the hive WSL distro is its own node (`agent.<net>.codex`), in
the same login as the distro's walk-ins, so everything here works in
kit profile `codex` (~/.local/{etc,share}/bert-helpers.codex/, see
bert_walkin.kit_dirs).

What Codex accepts, checked against the installed codex-cli 0.171
(the desktop app's WSL runtime) rather than carried over from Claude
Code:

- Hooks: $CODEX_HOME/hooks.json, in Claude Code's shape. The SessionStart
  hook gets {session_id, cwd, source, ...} on stdin and its
  hookSpecificOutput.additionalContext reaches the model. A new hook is
  `untrusted` and doesn't run until config.toml
  `hooks.state."<key>".trusted_hash` holds its current hash; the key and
  hash come from the app server's `hooks/list`.
- Shell tool: exec_command, with CODEX_THREAD_ID == the hook's
  session_id. The sandbox (workspace-write) blocks writes outside the
  workspace and the network; a `prefix_rule(..., decision="allow")` in
  $CODEX_HOME/rules/*.rules lets exactly a command starting with that
  word run outside it (a chained command stays sandboxed).
- config.toml `shell_environment_policy.set` adds variables to the shell
  tool's environment.

Steps:
  1. node.json in the profile: identity, transport resident, host codex.
  2. Merge the SessionStart entry into hooks.json (never overwrite it).
  3. Write rules/bert-helpers.rules (ours; refuse a file that isn't).
  4. Through the app server: shell_environment_policy.set
     .BERT_HELPERS_PROFILE = codex, then trust exactly our hook entry.
  5. Check, through hooks/list, that the hook is trusted and enabled.

Every failure is one loud line; nothing falls back.
"""

import json
import os
import select
import subprocess
import sys
import time

sys.dont_write_bytecode = True
PROFILE = "codex"
if os.environ.get("BERT_HELPERS_PROFILE", PROFILE) != PROFILE:
    sys.stderr.write("bert-codex-setup: BERT_HELPERS_PROFILE=%s, but Codex's node "
                     "is profile %s; unset it\n"
                     % (os.environ["BERT_HELPERS_PROFILE"], PROFILE))
    sys.exit(1)
os.environ["BERT_HELPERS_PROFILE"] = PROFILE
sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
import bert_walkin as bw  # noqa: E402
import bert_register as br  # noqa: E402

# The Codex desktop app installs its WSL runtime here (and starts
# `codex app-server` from it); there is no `codex` on PATH.
CODEX_RUNTIME = os.path.join(bw.HOME, ".local", "share", "codex", "desktop-cli",
                             "public", "current", "codex")
RULES_NAME = "bert-helpers.rules"
RULES_MARKER = "# written by bert-helpers bert-codex-setup; do not edit"
RULE_TOOLS = ("bert-report", "bert-ask", "bert-ws")
HOOK_TIMEOUT = 30
RPC_TIMEOUT = 30.0


def codex_home():
    """Codex's own config dir: $CODEX_HOME, which Codex itself defaults
    to ~/.codex."""
    return os.environ.get("CODEX_HOME") or os.path.join(bw.HOME, ".codex")


def hook_command():
    return "BERT_HELPERS_PROFILE=%s %s" % (PROFILE, bw.tool_path("bert-provision"))


def ours(handler):
    return isinstance(handler, dict) and "bert-provision" in str(handler.get("command", ""))


def merge_hooks(home):
    """Put exactly one bert-provision SessionStart handler in hooks.json,
    keeping everything else. An unparseable file is a failure, never {}."""
    path = os.path.join(home, "hooks.json")
    try:
        with open(path) as f:
            doc = json.load(f)
    except FileNotFoundError:
        doc = {}
    except ValueError as e:
        raise bw.Fail("%s is not valid JSON (%s); fix it by hand" % (path, e))
    if not isinstance(doc, dict) or not isinstance(doc.setdefault("hooks", {}), dict):
        raise bw.Fail("%s: expected {\"hooks\": {...}}" % path)
    groups = doc["hooks"].setdefault("SessionStart", [])
    if not isinstance(groups, list):
        raise bw.Fail("%s: hooks.SessionStart is not a list" % path)
    want = {"type": "command", "command": hook_command(), "timeout": HOOK_TIMEOUT}
    found = [(g, h) for g in groups if isinstance(g, dict)
             for h in g.get("hooks", []) if ours(h)]
    if len(found) == 1 and found[0][1] == want:
        return path, "hooks.json: up to date"
    for g, h in found:
        g["hooks"].remove(h)
    doc["hooks"]["SessionStart"] = [g for g in groups
                                    if not (isinstance(g, dict) and g.get("hooks") == [])]
    doc["hooks"]["SessionStart"].append({"hooks": [want]})
    os.makedirs(home, exist_ok=True)
    bw.write_json_atomic(path, doc)
    return path, "hooks.json: %s the bert-provision SessionStart hook" % (
        "refreshed" if found else "registered")


def rules_text():
    lines = [RULES_MARKER,
             "# bert-helpers walk-in tools write this node's outbox and reach",
             "# Bert's pipe, so they run outside the sandbox. Only a command",
             "# that starts with one of these names matches.", ""]
    for t in RULE_TOOLS:
        lines.append('prefix_rule(pattern=["%s"], decision="allow", '
                     'justification="bert-helpers walk-in: reach Bert")' % t)
    return "\n".join(lines) + "\n"


def write_rules(home):
    path = os.path.join(home, "rules", RULES_NAME)
    want = rules_text()
    try:
        with open(path) as f:
            have = f.read()
    except FileNotFoundError:
        have = None
    if have == want:
        return "rules: up to date"
    if have is not None and not have.startswith(RULES_MARKER):
        raise bw.Fail("%s exists and isn't ours (no marker line); move it aside"
                      % path)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        f.write(want)
    os.replace(tmp, path)
    return "rules: wrote %s" % path


class AppServer:
    """A private `codex app-server` over stdio (JSON-RPC, one object per
    line): Codex's own writer for config.toml and its hook-trust view."""

    def __init__(self, codex, home):
        if not os.access(codex, os.X_OK):
            raise bw.Fail("%s is missing: open the Codex app once, so it installs "
                          "its WSL runtime" % codex)
        env = dict(os.environ, CODEX_HOME=home)
        self.p = subprocess.Popen([codex, "app-server"], stdin=subprocess.PIPE,
                                  stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                  env=env, text=True)
        self.n = 0
        self.buf = ""
        self.call("initialize", {"clientInfo": {"name": "bert-codex-setup",
                                                "version": "1"}})
        self._send({"method": "initialized"})

    def _send(self, obj):
        self.p.stdin.write(json.dumps(obj) + "\n")
        self.p.stdin.flush()

    def call(self, method, params):
        self.n += 1
        self._send({"id": self.n, "method": method, "params": params})
        deadline = time.monotonic() + RPC_TIMEOUT
        fd = self.p.stdout.fileno()
        while True:
            while "\n" in self.buf:
                line, self.buf = self.buf.split("\n", 1)
                try:
                    msg = json.loads(line)
                except ValueError:
                    continue
                if msg.get("id") == self.n and ("result" in msg or "error" in msg):
                    if "error" in msg:
                        raise bw.Fail("codex app-server %s: %s"
                                      % (method, msg["error"].get("message", msg["error"])))
                    return msg["result"]
            left = deadline - time.monotonic()
            if left <= 0:
                raise bw.Fail("codex app-server: no answer to %s in %ds"
                              % (method, RPC_TIMEOUT))
            r, _, _ = select.select([fd], [], [], left)
            if r:
                chunk = os.read(fd, 65536).decode("utf-8", "replace")
                if not chunk:
                    raise bw.Fail("codex app-server exited during %s" % method)
                self.buf += chunk

    def close(self):
        try:
            self.p.stdin.close()
        except OSError:
            pass
        self.p.terminate()
        try:
            self.p.wait(5)
        except subprocess.TimeoutExpired:
            self.p.kill()


def our_hook(listing, hooks_path):
    """Our entry in a hooks/list result: user source, our file, our command."""
    found = [h for entry in listing.get("data", []) for h in entry.get("hooks", [])
             if h.get("eventName") == "sessionStart"
             and os.path.realpath(h.get("sourcePath", "")) == os.path.realpath(hooks_path)
             and h.get("command") == hook_command()]
    if len(found) != 1:
        raise bw.Fail("Codex lists %d bert-provision SessionStart hooks in %s, "
                      "want 1" % (len(found), hooks_path))
    return found[0]


def configure(srv, hooks_path):
    msgs = []
    srv.call("config/value/write", {
        "keyPath": "shell_environment_policy.set.BERT_HELPERS_PROFILE",
        "mergeStrategy": "upsert", "value": PROFILE})
    msgs.append("config: shell_environment_policy.set.BERT_HELPERS_PROFILE = %s" % PROFILE)
    h = our_hook(srv.call("hooks/list", {"cwds": [bw.HOME]}), hooks_path)
    if h.get("trustStatus") != "trusted":
        # The key holds '/' '.' ':', so it goes in as a table key under
        # hooks.state, not in a dotted keyPath.
        srv.call("config/value/write", {
            "keyPath": "hooks.state", "mergeStrategy": "upsert",
            "value": {h["key"]: {"trusted_hash": h["currentHash"]}}})
        msgs.append("trust: hook %s was %s; trusted %s"
                    % (h["key"], h["trustStatus"], h["currentHash"]))
        h = our_hook(srv.call("hooks/list", {"cwds": [bw.HOME]}), hooks_path)
    if h.get("trustStatus") != "trusted" or not h.get("enabled"):
        raise bw.Fail("Codex still shows the hook %s as %s (enabled=%s)"
                      % (h["key"], h.get("trustStatus"), h.get("enabled")))
    msgs.append("check: hook %s trusted and enabled" % h["key"])
    return msgs


def register(ident, codex=CODEX_RUNTIME, server=AppServer):
    msgs = [br.set_node(ident, "resident", host="codex")]
    cfg = bw.load_node()
    bw.node_identity(cfg)
    home = codex_home()
    hooks_path, m = merge_hooks(home)
    msgs.append(m)
    msgs.append(write_rules(home))
    srv = server(codex, home)
    try:
        msgs.extend(configure(srv, hooks_path))
    finally:
        srv.close()
    if not os.path.exists(os.path.join(bw.KIT_ETC, "token")):
        msgs.append("next: BERT_HELPERS_PROFILE=%s bert-enrol, and send Bert "
                    "the lines it prints" % PROFILE)
    msgs.append("then: start a new Codex thread; it should say it is a spoke")
    return msgs


def main(argv):
    ident = None
    args = list(argv)
    while args:
        a = args.pop(0)
        if a == "--identity" and args:
            ident = args.pop(0)
        else:
            sys.stderr.write("usage: bert_codex.py [--identity agent.<net>.codex]\n")
            return 2
    try:
        print("\n".join(register(ident)))
    except (bw.Fail, OSError) as e:
        sys.stderr.write("bert-codex-setup: %s\n" % e)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
