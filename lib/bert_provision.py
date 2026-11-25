"""SessionStart hook body (sec. 3.2). Run by bin/bert-provision.

stdin: the hook JSON (session_id, source, cwd). stdout: hook JSON only.
Failure: one hook.log line (the full reason), one short stderr line,
exit 2, no state written.
"""

import json
import os
import sys

sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
import bert_walkin as bw  # noqa: E402


def awareness(st, name, created, coder_ws, host="claude-code"):
    if host == "codex":
        return awareness_codex(st, name, created)
    tx = bw.tool_path("bert-report")
    ask = bw.tool_path("bert-ask")
    ws_tool = bw.tool_path("bert-ws")
    wid = st["ws"].get("sub") or st["ws"]["tree"]
    parts = [intro(st, name, wid)]
    if created:
        p = ("This workspace was just named `%s`. Tell the user once, in your first "
             "reply, and offer a better name: they can type `/bert-ws-rename <new "
             "name>`. If they simply say what to call it, run `%s name \"<text>\"` "
             "yourself." % (wid, ws_tool))
        if coder_ws:
            p += " This is Coder workspace `%s`; they may want a name that matches." % coder_ws
        parts.append(p)
    parts.append(
        "Report to Bert by this full path:\n"
        "  %s status \"<update>\"\n"
        "  %s alert \"<blocker>\"  # when stuck\n"
        "  %s result \"<findings>\"  # when done\n"
        "  %s question \"<for Les>\"  # keep working" % (tx, tx, tx, tx))
    parts.extend(duties())
    parts.append(
        "When Les says \"send Bert X\" or \"tell Bert X\", use bert-report. "
        "bert-report and bert-ask are your only ways to reach Bert: never GitHub, "
        "email or any other channel. Bert isn't a Claude Code session, so "
        "SendMessage can't reach him. " + ONE_WAY)
    parts.append(
        "When Les says \"ask Bert X\", or you need an answer only Bert has, run\n"
        "  %s \"<question>\"\n"
        "as a background command (run_in_background): a tool call is capped at "
        "10 minutes and Bert can take up to 30. Keep working. When you're "
        "notified that it finished, read its output and relay Bert's answer to "
        "Les. Exit 0: the answer is on stdout. Exit 3: no answer yet; it printed "
        "the question id, and `%s --fetch <id>` collects the answer later. If "
        "Bert's answer names a thread, ask a follow-up with `--thread <id>`."
        % (ask, ask))
    return "\n\n".join(parts)


ONE_WAY = ("bert-report is one-way: reports go to Bert's hub (agent.bert.hub) and "
           "nothing comes back, so don't wait for or promise a reply to one.")


def intro(st, name, wid):
    return ("You are a spoke in Les's hive: many AI sessions on many machines, with "
            "Bert (Les's personal agent, in the cloud) as the hub. You send Bert "
            "high-level activity so your work doesn't get lost among all those "
            "sessions, and so Bert can connect it to related work elsewhere. Your "
            "message identity is `%s`.\nWorkspace: \"%s\" (%s)." % (st["identity"], name, wid))


def duties():
    return [
        "Report unprompted when you start non-trivial work, get stuck, or finish, "
        "and periodically on long tasks. A result carries the content itself "
        "(long is fine) or says where it is.",
        "If you were given a `Node:` id for this work, add `--node <id>`. Add "
        "`--ref <url>` for PRs or commits you made."]


def awareness_codex(st, name, created):
    """Codex (bert-helpers#25): tools by name, because the sandbox rule
    bert-codex-setup installs matches the command's first word; no
    background commands, so bert-ask is polled through its exec session."""
    wid = st["ws"].get("sub") or st["ws"]["tree"]
    parts = [intro(st, name, wid)]
    if created:
        parts.append(
            "This workspace was just named `%s`. Tell the user once, in your first "
            "reply, and offer a better name. When they say what to call it, run "
            "`bert-ws name \"<text>\"`." % wid)
    parts.append(
        "Report to Bert with:\n"
        "  bert-report status \"<update>\"\n"
        "  bert-report alert \"<blocker>\"  # when stuck\n"
        "  bert-report result \"<findings>\"  # when done\n"
        "  bert-report question \"<for Les>\"  # keep working")
    parts.append(
        "Run bert-report, bert-ask and bert-ws as a plain command, one per "
        "exec_command call, starting with the tool's name: a rule lets exactly "
        "that run outside the sandbox (it writes this node's outbox and reaches "
        "Bert's pipe). Chained with && or ; or piped, the sandbox blocks it. For "
        "long text, put it in quotes; don't pipe it in.")
    parts.extend(duties())
    parts.append(
        "When Les says \"send Bert X\" or \"tell Bert X\", use bert-report. "
        "bert-report and bert-ask are your only ways to reach Bert: never GitHub, "
        "email or any other channel. " + ONE_WAY)
    parts.append(
        "When Les says \"ask Bert X\", or you need an answer only Bert has, run\n"
        "  bert-ask \"<question>\"\n"
        "with exec_command. Bert can take up to 30 minutes, so the command keeps "
        "running and exec_command hands you its session id: keep working, and "
        "poll it with write_stdin (empty chars) until it exits, then relay Bert's "
        "answer to Les. Exit 0: the answer is on stdout. Exit 3: no answer yet; "
        "it printed the question id, and `bert-ask --fetch <id>` collects the "
        "answer later. If you must end your turn first, tell Les the question id. "
        "If Bert's answer names a thread, ask a follow-up with `--thread <id>`.")
    return "\n\n".join(parts)


def run(hook):
    sid = hook.get("session_id")
    source = hook.get("source", "")
    cwd = hook.get("cwd") or os.getcwd()
    cfg = bw.load_node()
    node = bw.node_identity(cfg)
    bw.check_delivery_configured(cfg)
    bw.ensure_daemon(cfg)
    st = bw.read_session(sid)
    created = False
    if st is None:
        ws = bw.resolve_workspace(cwd, create=True)
        created = ws["created"]
        st = bw.write_session(sid, ws, node)
    name, _ = bw.workspace_names(st)
    wid = st["ws"].get("sub") or st["ws"]["tree"]
    out = {"hookSpecificOutput": {
        "hookEventName": "SessionStart",
        "additionalContext": awareness(st, name, created,
                                       os.environ.get("CODER_WORKSPACE_NAME", ""),
                                       bw.host(cfg))}}
    if source in ("startup", "resume"):
        if created:
            msg = 'bert: new workspace "%s"' % wid
        else:
            msg = 'bert: workspace "%s" (%s)' % (name, wid)
        if bw.host(cfg) == "codex":
            out["systemMessage"] = msg + ' · rename: ask for it, or bert-ws name "<new name>"'
        else:
            out["systemMessage"] = msg + " · rename: /bert-ws-rename <new name>"
    return out


def main():
    if os.environ.get("BERT_IS_DELEGATE") == "1":
        return 0
    raw = sys.stdin.read() if not sys.stdin.isatty() else ""
    hook = {}
    try:
        try:
            hook = json.loads(raw)
        except ValueError:
            raise bw.Fail("hook input is not JSON")
        if not isinstance(hook, dict):
            raise bw.Fail("hook input is not a JSON object")
        out = run(hook)
    except (bw.Fail, OSError) as e:
        reason = str(e)
        try:
            os.makedirs(bw.KIT_SHARE, exist_ok=True)
            with open(os.path.join(bw.KIT_SHARE, "hook.log"), "a") as f:
                f.write("%s %s %s %s\n" % (bw.utcnow(), hook.get("session_id", "-"),
                                           hook.get("cwd", "-"), reason))
        except OSError:
            pass
        # One short line: Claude Code truncates hook stderr at about 120
        # chars, and the bracketed hook path eats half (bert-helpers#18).
        sys.stderr.write("bert: unavailable: %s\n"
                         % (getattr(e, "short", None) or reason))
        return 2
    sys.stdout.write(json.dumps(out) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
