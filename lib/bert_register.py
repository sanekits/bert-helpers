"""bert-register-if-needed body (#11 rev 3 sec. 4.3). Run by
bin/bert-register-if-needed, from the bert-helpers kit's bert-node-setup
(Stabledog/local.bin) and from the claude.d runner.

Each step is skipped when already done:
  1. (the shim) python3 is on PATH: python-setup's job, never ours.
  2. Merge the bert-provision SessionStart entry into settings.json.
     A settings.json that doesn't parse is a failure, never `{}`.
  3. Write ~/.claude/commands/bert-ws-rename.md (refuses a file it
     didn't write: no marker line).
  4. transport=resident only: make sure bert-daemon is running.
     scheduled/courier nodes are drained by a timer or a courier.
"""

import json
import os
import subprocess
import sys

sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
import bert_walkin as bw  # noqa: E402

MATCHER = "startup|resume|clear|compact|fork"
MARKER = "<!-- written by bert-helpers bert-register-if-needed; do not edit -->"
WINDOWS = bool(os.environ.get("MSYSTEM")) or sys.platform == "win32"


def hook_command():
    """The SessionStart command: this checkout's bert-provision. On Windows
    it's written $HOME-relative, because Git Bash and Windows Python spell
    the home directory differently."""
    tool = bw.tool_path("bert-provision")
    if not WINDOWS:
        return tool
    rel = os.path.relpath(tool, bw.HOME)
    if rel.startswith(".."):
        raise bw.Fail("%s is outside %s; the hook command can't name it"
                      % (tool, bw.HOME))
    return ('"C:\\Program Files\\Git\\bin\\bash.exe" -c $HOME/%s'
            % rel.replace(os.sep, "/"))


def settings_path():
    base = os.environ.get("CLAUDE_CONFIG_DIR") or os.path.join(bw.HOME, ".claude")
    return os.path.join(base, "settings.json")


def merge_settings():
    path = settings_path()
    try:
        with open(path) as f:
            settings = json.load(f)
    except FileNotFoundError:
        settings = {}
    except ValueError as e:
        raise bw.Fail("%s does not parse (%s); fix it by hand, it was not touched"
                      % (path, e))
    if not isinstance(settings, dict):
        raise bw.Fail("%s is not a JSON object; not touched" % path)
    cmd = hook_command()
    want = {"matcher": MATCHER, "hooks": [{"type": "command", "command": cmd}]}
    hooks = settings.setdefault("hooks", {})
    if not isinstance(hooks, dict):
        raise bw.Fail("%s: hooks is not an object; not touched" % path)
    ss = hooks.setdefault("SessionStart", [])
    if not isinstance(ss, list):
        raise bw.Fail("%s: hooks.SessionStart is not a list; not touched" % path)
    found = None
    for i, entry in enumerate(ss):
        for h in (entry.get("hooks") or []) if isinstance(entry, dict) else []:
            if isinstance(h, dict) and "bert-provision" in str(h.get("command", "")):
                found = i
    if found is not None and ss[found] == want:
        return "settings: up to date"
    if found is None:
        ss.append(want)
        what = "settings: registered SessionStart hook"
    else:
        ss[found] = want  # stale entry (old matcher or moved path): replace in place
        what = "settings: refreshed the bert-provision entry"
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp.%d" % os.getpid()
    with open(tmp, "w") as f:
        json.dump(settings, f, indent=2)
        f.write("\n")
    os.replace(tmp, path)
    return what


def write_command():
    base = os.environ.get("CLAUDE_CONFIG_DIR") or os.path.join(bw.HOME, ".claude")
    path = os.path.join(base, "commands", "bert-ws-rename.md")
    body = ("---\ndescription: Rename this bert workspace (display name only)\n"
            "argument-hint: <new name>\nallowed-tools: Bash(%s name:*)\n---\n%s\n\n"
            "Run `%s name \"$ARGUMENTS\"` and tell the user the result in one line.\n"
            % (bw.tool_path("bert-ws"), MARKER, bw.tool_path("bert-ws")))
    try:
        with open(path) as f:
            cur = f.read()
    except FileNotFoundError:
        cur = None
    if cur == body:
        return "command: up to date"
    if cur is not None and MARKER not in cur:
        raise bw.Fail("%s exists and was not written by bert-helpers; not touched" % path)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        f.write(body)
    return "command: wrote /bert-ws-rename"


def ensure_daemon(cfg):
    if bw.transport(cfg) != "resident":
        return "daemon: not needed (transport %s)" % bw.transport(cfg)
    if bw.lock_is_held(os.path.join(bw.KIT_SHARE, "daemon.lock")):
        return "daemon: running"
    os.makedirs(bw.KIT_SHARE, exist_ok=True)
    # The interpreter running this (python3 by name, from the shim).
    subprocess.Popen([sys.executable, bw.tool_path("bert-daemon")], stdin=subprocess.DEVNULL,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     start_new_session=True)
    return "daemon: started"


def set_node(ident, transport):
    """bert-node-setup: record identity/transport in node.json, other keys
    kept. A missing node.json starts from etc/node.json.template; an
    unparseable one is a failure, never overwritten. A courier node holds
    no credential (the courier signs with its own key), so a leftover
    `secret` or `token` is deleted."""
    if transport and transport not in bw.TRANSPORTS:
        raise bw.Fail("transport %r is not one of %s"
                      % (transport, "|".join(bw.TRANSPORTS)))
    msgs = []
    os.makedirs(bw.KIT_ETC, mode=0o700, exist_ok=True)
    path = os.path.join(bw.KIT_ETC, "node.json")
    if not os.path.exists(path):
        with open(os.path.join(bw.KIT_ROOT, "etc", "node.json.template")) as f:
            bw.write_json_atomic(path, json.load(f), mode=0o600)
        msgs.append("node.json: created from the template")
    with open(path) as f:
        cfg = json.load(f)
    if not isinstance(cfg, dict):
        raise bw.Fail("%s is not a JSON object" % path)
    cfg.pop("name", None)  # retired (#11 rev 3 sec. 1.4)
    if ident:
        cfg["identity"] = ident
    if transport:
        cfg["transport"] = transport
    bw.write_json_atomic(path, cfg, mode=0o600)
    bw.load_node()  # validates transport
    msgs.append("node.json: %s" % json.dumps(cfg, sort_keys=True))
    if bw.transport(cfg) == "courier":
        for name in ("secret", "token"):
            cred = os.path.join(bw.KIT_ETC, name)
            if os.path.lexists(cred):
                os.remove(cred)
                msgs.append("deleted %s: a courier node holds no credential" % cred)
    return "\n".join(msgs)


def main():
    if sys.argv[1:2] == ["--set-node"]:
        try:
            print(set_node(*sys.argv[2:4]))
        except (bw.Fail, OSError, ValueError, TypeError) as e:
            sys.stderr.write("bert-node-setup: %s\n" % e)
            return 1
        return 0
    try:
        cfg = bw.load_node()
        bw.node_identity(cfg)
        msgs = [merge_settings(), write_command(), ensure_daemon(cfg)]
    except (bw.Fail, OSError) as e:
        sys.stderr.write("!!! bert: not working in this session (claude starts anyway) !!!\n"
                         "bert-register-if-needed: %s\n" % e)
        return 2
    if "-v" in sys.argv[1:]:
        print("\n".join(msgs))
    return 0


if __name__ == "__main__":
    sys.exit(main())
