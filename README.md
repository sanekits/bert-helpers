# bert-helpers

Bert hive node kit: walk-in sessions report to Bert. A Claude Code
session started by hand in a git working tree gets the spoke text from
the SessionStart hook (`bert-provision`). "Send Bert X" becomes
`bert-report`, which queues a line in this box's outbox. The box's
delivery agent takes it to bert-pipe and from there to Bert's hub.

Design: sanekits/bert-architecture `plans/stage3-walkin-revision.md`
(#11 rev 3). Section numbers below refer to it.

## Layout (dotkit)

- `bin/`: the tools (`_symlinks_` puts them on PATH; hooks use absolute paths).
  - `bert-provision`: the SessionStart hook (bash shim → `lib/bert_provision.py`)
  - `bert-report`: the session send tool
  - `bert-ws`: this workspace's id and name
  - `bert-note`: a note from a plain shell
  - `bert-daemon`: the delivery agent (resident, or `--once`)
  - `bert-node-setup`: stage 2 of the install (per-machine node setup; not on PATH)
  - `bert-register-if-needed`: re-asserts the hook registration
    (`~/.local/bin/claude.d/50-bert-register`)
- `lib/bert_walkin.py`: shared logic (paths, identity, names store,
  session state, the outbox writer). Every tool uses it, so they can't
  disagree.
- `~/.local/etc/bert-helpers/`: `node.json` (`identity`, `transport`,
  `pipe_url`, `outbox`) and `token`, the box's enrolled `post` key.
  The hive secret is **not** accepted (sec. 3.2 step 2).
- `~/.local/share/bert-helpers/`: `outbox/` (`<session>.jsonl`,
  `manual.jsonl`; `*.draining` = claimed by the daemon), `sessions/`,
  `courier.json`, `hook.log`, `daemon.log`, `rejected.jsonl`.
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
| `resident` | `bert-daemon` running here (started by `bert-register-if-needed`) | here | `daemon.lock` held |
| `scheduled` | a scheduler runs `bert-daemon --once` here every minute | here | `courier.json` `last_ok` < 3 min |
| `courier` | another box runs `bert-daemon --once --share <this share> --token-file <its key>` | the courier | `courier.json` `last_ok` < 3 min |

| Environment | Node | transport | Delivery agent | Status |
|---|---|---|---|---|
| hive WSL distro (Stablebeast) | `agent.stablebeast.hive` | scheduled | `bert-walkin-hive.timer` (sanekits/stablebeast-hive `units/`) | built |
| Stablebeast Windows (Git Bash) | `agent.stablebeast.host` | courier | `bert-walkin-host.timer` in the hive, share `/mnt/c/Users/lesma/.local/share/bert-helpers` | built; Windows-side install outstanding |
| Coder workspace | `agent.stablebeast.<workspace>` | resident | `bert-daemon` started by the claude.d runner (#11 sec. 4.4) | not built |
| Jenny (hive, native) | `agent.stablebeast.jenny` | resident | `jenny-uplink.service` | live (not a walk-in environment: her outbox only) |

## Install

Two stages, the dotkit convention (bert-helpers#10):

```sh
# Stage 1, the framework. The checkout IS the kit: clone it straight into
# ~/.local/bin (local.bin's .gitignore already ignores the directory).
git clone https://github.com/sanekits/bert-helpers ~/.local/bin/bert-helpers
~/.local/bin/setup.sh bert-helpers
# Stage 2, this machine's node setup:
~/.local/bin/bert-helpers/bin/bert-node-setup --identity agent.stablebeast.hive --transport scheduled
```

Stage 1 walks `load-depends` (`dotkit`, then `python-setup`) and runs
each kit's setup before this kit's own `setup.sh`, which puts the
`_symlinks_` tools on PATH. To update: `git -C ~/.local/bin/bert-helpers
pull --ff-only`, then both stages again. Both are idempotent.

Stage 2 records
identity/transport in `node.json`, links the claude.d drop-in, and
runs `bert-register-if-needed`. That step merges the hook into
`settings.json`, never overwrites it, and fails on a file that
doesn't parse. It also writes `/bert-ws-rename` and starts the
daemon on `resident` nodes. A `courier` install deletes any `secret`
or `token`, because the courier holds the key. Make the post key
where it will be used:

```sh
bert-pipe/clients/pipe-key.py new <identity> --scope post \
    --out ~/.local/etc/bert-helpers/token --label "<what>"
# PR the printed keyring.tsv line to bert-pipe; after landing: pipe-key.py sync
```

## Tools

- `bert-report <kind> "<text>" [--thread <id>] [--node <id>] [--ref <url>]...`:
  the kind is `status|alert|result|question`, and `-k`/`-t` are aliases.
  It needs `$CLAUDE_CODE_SESSION_ID` and the hook's session state.
- `bert-note "text"`: a note from the shell, no session.
- `bert-ws show | name "<text>" | list`.
- `bert-daemon [--once] [--share DIR] [--token-file FILE]`.

## Outbox line format

One JSON object per line: `kind` and `text`, plus optional `id` (the
pipe's message-id rule), `thread`, `user`, `sent`, and the walk-in
fields `identity` (`agent.ws.*`), `session`, `ws` (an object, at most
4 KB), `node` (a `t-`/`k-` registry id) and `refs` (at most 10). The
daemon validates each field, forwards it in the envelope, and moves
malformed lines to `rejected.jsonl`.

## Tests

```sh
python3 -m unittest discover -s tests
```
