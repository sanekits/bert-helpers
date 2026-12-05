# bert-helpers

Bert hive node kit: walk-in sessions report to Bert. A Claude Code
session started by hand in a git working tree gets the spoke text from
the SessionStart hook (`bert-provision`). "Send Bert X" becomes
`bert-report`, which queues a line in this box's outbox. The box's
delivery agent takes it to bert-pipe and from there to Bert's hub.

Design: sanekits/bert-architecture `plans/stage3-walkin-revision.md`
(#11 rev 3). Section numbers below refer to it.

## Layout

This repo isn't a dotkit and doesn't install itself. The `bert-helpers`
wrapper kit in [Stabledog/local.bin](https://github.com/Stabledog/local.bin)
installs it (see **Install** below).

- `bin/`: the tools. The kit links them onto PATH; the hook and the
  session text name them by their path in this checkout.
  - `bert-provision`: the SessionStart hook (bash shim → `lib/bert_provision.py`)
  - `bert-report`: the session send tool
  - `bert-ask`: ask Bert and wait for his answer (#14)
  - `bert-ws`: this workspace's id and name
  - `bert-note`: a note from a plain shell
  - `bert-daemon`: the delivery agent (resident, or `--once`)
  - `bert-register-if-needed`: re-asserts the hook registration
    (linked as dotclaude's `claude.d/50-bert-register`)
- `lib/bert_walkin.py`: shared logic (paths, identity, names store,
  session state, the outbox writer). Every tool uses it, so they can't
  disagree.
- `~/.local/etc/bert-helpers/`: `node.json` (`identity`, `transport`,
  `pipe_url`, `outbox`), `token`, the box's enrolled `post` key, and
  `read-token`, its enrolled `read` key (only `bert-ask` uses it). The
  hive secret is **not** accepted (sec. 3.2 step 2).
- `~/.local/share/bert-helpers/`: `outbox/` (`<session>.jsonl`,
  `manual.jsonl`; `*.draining` = claimed by the daemon), `sessions/`,
  `courier.json`, `hook.log`, `daemon.log`, `rejected.jsonl`, and
  `bert-ask`'s `answers/<question id>.json` (kept 30 days) and
  `unexpected.jsonl`.
- `lib/hive_log.py` and `bin/hive-log`: the hive logging standard
  (see **Logging** below). The kit puts `lib/` on `PYTHONPATH`, so any
  hive repo's Python can `import hive_log`.
- `~/.local/etc/hive/log.conf`: `host=`, `user=`, `dir=` for this HOME's
  logs (`hive-log setup`); `~/.local/state/hive/verbose/<component>`:
  a `hive-log verbose` expiry.
- `lib/bert_codex.py`: registers the walk-in with Codex (run by the
  kit's `bert-codex-setup`; see **Codex** below).
- `BERT_HELPERS_PROFILE=<p>`: a second node in the same login, with its
  own `~/.local/etc/bert-helpers.<p>/` and `~/.local/share/bert-helpers.<p>/`
  (node.json, keys, outbox, sessions, answers, daemon). Unset: the
  login's node, the two directories above. Codex in the hive distro is
  profile `codex`. A profile node's outbox must be in its own share.
- `node.json` `host`: `claude-code` (the default) or `codex`, the AI tool
  whose sessions walk in on this node. It decides the SessionStart text
  and which variable the tools read the session id from
  (`CLAUDE_CODE_SESSION_ID`, `CODEX_THREAD_ID`).
- `<git dir>/bert-names.json`: workspace ids and names for this tree
  (sec. 1.2). It's never committed, and every worktree has its own.

## Identity

- **Sender**: `agent.ws.<tree-id>[.<sub-id>]`. Ids are three random
  words, and names are labels you can rename (`bert-ws name`,
  `/bert-ws-rename`). Outside a git tree there's no identity, and the
  hook fails loudly (exit 2, one stderr line, `hook.log`).
- **Node** (the box that signs): `agent.<net>.<node>`, set explicitly
  in `node.json` `identity` (or `BERT_NODE_IDENTITY`). An envelope's
  `from` is always the node. The sender travels in `identity`,
  `session` and `ws` (sec. 3.4).
- `BERT_IS_DELEGATE=1` (Bert's dispatchers) is the only exclusion.
  `BERT_NO_REPORT` is not read.

## Delivery: transports and the environment register

Every environment needs something that drains its outbox to the pipe
(the delivery-agent role). The contract:

- Drain with an enrolled `post` key for the node.
- Keep the writer's `id`, so retries dedupe at the pipe.
- Claim before reading (atomic rename), so no line is ever lost.
- Record `courier.json` `{last_run, last_ok, drained, rejected}`.
- Get a report to the hub in about 2 minutes.
- Sign in once per kit version and heartbeat hourly, so the hub's
  registry can see staleness.

`node.json` `transport` says which kind of agent serves this box.
`bert-report` uses it to warn `queued; …` when nothing is delivering.

| transport | who drains | key lives | liveness |
|---|---|---|---|
| `resident` | `bert-daemon` running here, started by the SessionStart hook (`bert-provision`) and by `bert-register-if-needed` when its lock isn't held | here | `daemon.lock` held |
| `scheduled` | a scheduler runs `bert-daemon --once` here every minute | here | `courier.json` `last_ok` < 3 min |
| `courier` | another box runs `bert-daemon --once --share <this share> --token-file <its key>` | the courier | `courier.json` `last_ok` < 3 min |

| Environment | Node | transport | Delivery agent | Status |
|---|---|---|---|---|
| hive WSL distro (Stablebeast) | `agent.stablebeast.hive` | scheduled | `bert-walkin-hive.timer` (sanekits/stablebeast-hive `units/`) | built |
| Stablebeast Windows (Git Bash) | `agent.stablebeast.host` | courier | `bert-walkin-host.timer` in the hive, share `/mnt/c/Users/lesma/.local/share/bert-helpers` | built; Windows-side install outstanding |
| Coder workspace | borrows `agent.stablebeast.host` (space `coder:<workspace>`) | courier (borrow mode) | the parent's `bert-walkin-host.timer`: the space queues into the Windows share | built: bert-helpers#27 + sanekits/coder-templates#8; proof needs the Windows install (read key) |
| Les's WSL login (Stablebeast, distro `Ubuntu-24.04`, user `lesma`) | `agent.stablebeast.lesma` | resident | `bert-daemon`, started by the SessionStart hook | building: stage 1 done; key made in place, enrolled by sanekits/bert-pipe#16; stage 2 after land + sync |
| Mac (phishfart, Les's login) | `agent.phishfart.les` | resident | `bert-daemon`, started by the SessionStart hook | building: everything runs on the Mac (below) |
| Codex desktop app in the hive distro (Stablebeast) | `agent.stablebeast.codex` (profile `codex`) | resident | `bert-daemon`, started by the SessionStart hook | built: bert-helpers#26 + local.bin#15 `bert-codex-setup`; keys made in place, enrolled by bert-pipe#40; live proof with Les |
| Jenny (hive, native) | `agent.stablebeast.jenny` | resident | `jenny-uplink.service` | live (not a walk-in environment: her outbox only) |

## Install

The `bert-helpers` kit in Stabledog/local.bin installs this repo, in
two stages:

```sh
setup.sh bert-helpers            # stage 1: the dotkit framework walk
bert-node-setup --identity agent.stablebeast.hive --transport scheduled   # stage 2
```

Stage 1 sets up the kit's dependencies (`dotkit`, `python-setup`),
clones this repo to `~/workarea/bert-helpers` if it isn't there, and
links the tools onto PATH. It never moves an existing clone:
`bert-helpers-update` fast-forwards it, on purpose, when you deploy.
It restarts nothing. If a resident `bert-daemon` is still running an
older version, it ends with one line from `bert-daemon --check-version`
naming the restart (the daemon records its pid, version and mode in
`daemon.lock`).

Stage 2 is per machine. It records identity/transport in `node.json`,
links the claude.d drop-in, and runs `bert-register-if-needed`. That
step merges the hook into `settings.json`, never overwrites it, and
fails on a file that doesn't parse. It also writes `/bert-ws-rename`
and starts the daemon on `resident` nodes. A `courier` node gets any
`secret` or `token` deleted, because the courier holds the key.

Then enrol the node's keys, on the node, after stage 2:

```sh
bert-enrol
```

It resolves the node's identity from `node.json` (you never type it),
makes each key the node lacks in `~/.local/etc/bert-helpers/` (the
`token` post key, except on a courier node, and the `read-token` read
key for `bert-ask`), mode 0600, never overwriting one, and prints their
`keyring.tsv` lines: hashes only, the keys never leave the machine.
Send the lines to Bert; he adds them to bert-pipe `keyring.tsv` and
runs `pipe-key.py sync`. The keys follow bert-pipe
`clients/pipe-key.py new`'s format, so its `sync` checks every line.

Until then the SessionStart hook says, in one line that fits Claude
Code's truncated hook display, `bert: unavailable: no post key; run
bert-enrol`. The full reason is in `~/.local/share/bert-helpers/hook.log`.

### Codex (the desktop app's WSL runtime)

The Codex desktop app on Stablebeast runs its agent in the hive distro,
as `hive`: `codex app-server` from
`~/.local/share/codex/desktop-cli/public/current/`, `CODEX_HOME=~/.codex`.
That login already is `agent.stablebeast.hive`, so Codex gets its own
node, `agent.stablebeast.codex`, in kit profile `codex`. Its sessions
report and ask under that name, with their own keys and outbox; they
don't ride the hive node's timer. Separate keys mean separate grants
and revocation. They are not isolation: both nodes run as `hive`.

What Codex accepts was read off the installed codex-cli 0.171, not
assumed from Claude Code (bert-helpers#26 has the probes):

| Need | Codex mechanism |
|------|-----------------|
| spoke text at session start | `$CODEX_HOME/hooks.json` SessionStart, Claude Code's shape; `hookSpecificOutput.additionalContext` reaches the model |
| hook runs at all | trust: config.toml `hooks.state."<key>".trusted_hash` = its hash from the app server's `hooks/list` (a new hook is `untrusted`; an edited one `modified`) |
| session id in tools | `CODEX_THREAD_ID` in exec_command's env, equal to the hook's `session_id` |
| outbox write + pipe access from a sandboxed session | `$CODEX_HOME/rules/bert-helpers.rules`: `prefix_rule(pattern=["bert-report"], decision="allow")` etc.; exactly a command starting with that word runs outside the sandbox, a chained one doesn't |
| profile in tools | config.toml `shell_environment_policy.set.BERT_HELPERS_PROFILE = "codex"`; the hook command sets it itself |
| bert-ask's long wait | no background commands: exec_command yields a running session that the model polls with write_stdin |

Install, after stage 1, in an interactive shell in the hive distro:

```sh
bert-codex-setup --identity agent.stablebeast.codex
BERT_HELPERS_PROFILE=codex bert-enrol    # send Bert the two lines
```

`bert-codex-setup` writes the profile's `node.json` (`resident`, host
`codex`), merges the hook into `hooks.json` (never overwriting it),
writes the rules file (refusing one it didn't write), and then, through
a private `codex app-server` (Codex's own config writer), sets the
shell variable and trusts exactly its own hook entry. It ends by
checking, through `hooks/list`, that the hook is trusted and enabled.
Re-run it after `bert-helpers-update` moves the clone or after you add
another SessionStart hook to `hooks.json`: trust is keyed by the
entry's position and hash.

Prove it with Les: a new Codex thread in a git tree says it is a spoke;
"tell Bert X" queues in `~/.local/share/bert-helpers.codex/outbox/` and
reaches the hub from `agent.stablebeast.codex`; "ask Bert X" comes back.

### Borrow mode: Coder workspaces (and other ephemeral spaces)

Les ruled on bert-architecture#36 that an ephemeral space enrols **zero**
times. A Coder workspace rides its parent login's channel instead, which
on Stablebeast is the Windows login, `agent.stablebeast.host`. The
template mounts the parent's kit dirs under one directory and declares
it in the workspace's own `node.json`:

```
<borrow>/etc    parent's ~/.local/etc/bert-helpers    read-only  (read-token)
<borrow>/share  parent's ~/.local/share/bert-helpers  read-write (outbox/, courier.json, answers/)
```

```json
{"borrow": "/mnt/bert-parent", "space": {"kind": "coder", "name": "music-tools"},
 "identity": "agent.stablebeast.host", "transport": "courier", "pipe_url": "..."}
```

`bert-node-setup --borrow /mnt/bert-parent --space coder:<workspace>
--identity agent.stablebeast.host` writes it. It drops any `outbox` or
key the space has of its own, then checks the mounts and the parent's
courier straight away.

- **Identity**: the parent's, declared by the template. It's checked
  against the identity the parent's courier signs as (`courier.json`
  `identity` in the parent's share), so the two can't drift apart.
  `BERT_NODE_IDENTITY` set to anything else is a failure. The parent's
  own `node.json` isn't read, so uplink works before the parent login has
  run stage 2.
- **Uplink**: reports queue in the parent's outbox as
  `<space>.<session>.jsonl`, so a space's files never mix with the
  parent's or another space's. The parent's courier delivers them with
  its own key. Every line carries `ws.space`, so the hub can tell spaces
  that share one identity apart (bert-architecture#45 W1). The parent has
  to be a courier node (a `courier.json` in its share).
- **Downlink**: `bert-ask` reads the parent's mailbox with the parent's
  `read-token`. It stores every answer in the parent's `answers/`, the
  store shared by everyone who reads that mailbox, so it never drains an
  answer another reader is waiting for.
- **Nothing to enrol**: `bert-enrol` refuses. A missing mount, a courier
  that has never drained the share, a courier signing as someone else,
  or a parent without a read key each fails loudly and says which of
  them it is. The read key is enrolled on the parent login.
- Session state, workspace names and `hook.log` stay the space's own, in
  its own `~/.local/share/bert-helpers`.

### Les's logins: WSL (`lesma`) and the Mac

Both are `resident`. The daemon needs no unit, timer or launchd job. The
SessionStart hook starts it whenever its lock isn't held, so the first
session after a reboot or a WSL shutdown brings it back. A daemon whose
key isn't synced yet gets a 401, logs it once, and tries again each
30-second cycle, so it starts delivering as soon as Bert has synced.
(Before `bert-enrol` there is no key, and the daemon stage 2 starts
exits at once, so stage 2 can go first.)

1. Stage 1: `setup.sh bert-helpers` (needs `dotkit`, `python-setup`,
   `dotclaude`).
2. Stage 2, in an interactive shell: `bert-node-setup --identity
   <identity> --transport resident`.
3. `bert-enrol`. Send Bert the lines it prints; wait until he confirms
   they're synced.
4. Prove it with the #18 G6 test. Start `claude` there; the first reply
   shows the spoke text. Say "tell Bert X"; it runs `bert-report
   question "X"`, and within about 2 minutes the report reaches the hub
   with origin `<identity>`.

## Tools

- `bert-report <kind> "<text>" [--thread <id>] [--node <id>] [--ref <url>]...`:
  the kind is `status|alert|result|question`, and `-k`/`-t` are aliases.
  It needs the session id (`$CLAUDE_CODE_SESSION_ID`, or `$CODEX_THREAD_ID`
  on a `host: codex` node) and the hook's session state.
- `bert-ask "<question>" [--wait DUR] [--thread <id>] [--node <id>] [--ref <url>]...`
  and `bert-ask --fetch <question id> [--wait DUR]`: see **Asking Bert**.
- `bert-note "text"`: a note from the shell, no session.
- `bert-ws show | name "<text>" | list`.
- `bert-enrol`: make this node's missing post/read keys and print the
  keyring lines to send Bert. No arguments.
- `bert-daemon [--once] [--share DIR] [--token-file FILE]`.
- `hive-log ...`: see **Logging**.
- `bert-helpers-help`: one line per tool (from the kit).

## Logging

The hive logging standard (sanekits/bert-architecture#51, design
`plans/hive-logging-design.md`; section numbers below refer to it).
Python components configure stdlib `logging` once and then use it
plainly:

```python
import logging, hive_log
log = logging.getLogger("bert-drive")

def main():
    hive_log.setup("bert-drive", verbose=args.verbose)   # first thing, once
    with hive_log.job(log, "pass", pass_id=pid) as j:     # start + end lines
        log.info("task launched", extra=hive_log.kv(task=t.id, pr=t.pr))
        j.set(launched=3)                                 # end-line fields
```

- A line is `time level host component message key=value ...`, with New
  York time (`2026-11-28T15:23:04.117-05:00`). It goes to
  `<dir>/<component>-<New York date>.log`, appended with one `os.write`,
  and WARNING and up also go to stderr. Lines are redacted (§7), then
  capped at 8 KiB with `truncated=<bytes>`.
- Levels (§2): ERROR = it failed; WARNING = degraded, continuing; INFO =
  every state change (the default); DEBUG = request detail, verbose only.
- `job()` writes `<name> start`, and `<name> end outcome=ok|error|aborted
  ms=...` from a `finally`. An uncaught exception is logged at ERROR with
  `exc=` and re-raised. `j.set(outcome="aborted", stage=..., reason=...)`
  marks a failure the code caught itself.
- Nothing falls back. A missing `log.conf`, a missing or unwritable `dir`
  (an unmounted store), a missing tz database or a bad `HIVE_LOG_LEVEL`
  stops `setup()` with a message naming the fix.
- Shell scripts: `hive-log <component> <level> <message> [key=value ...]`.
- Once per HOME: `hive-log setup --host <hive name> --user <name> --dir
  <path>`. On Stablebeast `dir` is `/srv/hive-log/stablebeast/<user>`; on a
  host that ships it is `~/.local/state/hive/log` (add `--create`).
- Verbose (§2.1): `--verbose` where a CLI has it, `HIVE_LOG_LEVEL=DEBUG`
  for one run, or `hive-log verbose <component> [--for 2h]` for timer
  and daemon jobs (max 24h, `--off` to end early). The run's first line
  is a WARNING saying so.
- Readers (§8): `hive-log scan [--store /srv/hive-log] [--since 2h]
  [--level WARNING] [--host H] [--component C] [key=value ...]`.
- Retention (§5.3): `hive-log prune --store /srv/hive-log` (180 days);
  `hive-log prune` on a shipping host (14 days, only what the last
  successful ship covered).

## Asking Bert

`bert-ask` is the one path where something comes back
(sanekits/bert-architecture#35; contract: bert-pipe `docs/mailbox-v1.md`,
Answers).

1. It queues a `question` line with `want: answer` and its own `id` (the
   question id) in the session's outbox, like `bert-report`. The node's
   delivery agent takes it to the hub; the daemon forwards `want`.
2. The hub answers into the **node's** mailbox (the envelope's `from`):
   `kind: answer`, `re: <question id>`, `text`, and `thread` when there
   is one.
3. `bert-ask` polls that mailbox with the node's `read-token`. It checks
   the pipe's watermark (`/v1/chat/poll/<node>`, one KV read) every 15
   s, and lists the mailbox when the watermark moves and at least every
   2 minutes, because KV reads are eventually consistent. Every message
   is stored before it's acked. Answers go to `answers/<re>.json`,
   whichever session asked, so concurrent askers on one node share the
   mailbox safely. Anything else (another kind, a bad `re`, a second
   answer) goes to `unexpected.jsonl` and is reported, never acted on.
4. Exit 0 prints the answer on stdout. Exit 3 means the `--wait` bound
   (default 30m) passed: it prints the question id, and `bert-ask
   --fetch <id>` collects the answer later, from the local store or the
   mailbox. Exit 1 is a failure: no read key, a refused key, no session.
   A pipe outage is waited out until the deadline.

The SessionStart text tells the session to run it in the background,
because a Claude Code tool call is capped at 10 minutes, and to relay
the answer when it's notified.

**Read key.** Every node that asks needs one, made where it's used,
like the post key. `bert-enrol` makes it.

Without it, `bert-ask` fails before it asks.

## Outbox line format

One JSON object per line: `kind` and `text`, plus optional `id` (the
pipe's message-id rule), `thread`, `user`, `sent`, and the walk-in
fields `identity` (`agent.ws.*`), `session`, `ws` (an object, at most
4 KB), `node` (a `t-`/`k-` registry id), `refs` (at most 10) and `want`
(`answer`, on a `question` only; `bert-ask` sets it). The
daemon validates each field, forwards it in the envelope, and moves
malformed lines to `rejected.jsonl`.

## Tests

```sh
python3 -m unittest discover -s tests
bash tests/append-drvfs.sh      # Stablebeast only: appends through the C: mount (§5.1)
```
