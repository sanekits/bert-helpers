# bert-helpers

Bert hive node kit. Stage 3 of the bbert→bert port: the SessionStart
provisioning hook (`bert-provision`). Pure context injection — resolves
the node's identity and tells each session where its outbox is. No
network I/O, no daemon needed (stage 4 adds the walk-in daemon that
drains the outbox).

Spec: `bert-provision-spec.md` in the Bert docs note
(Stabledog/notehub.default#20).

## Layout (dotkit conventions)

Kit root (mirrors `~/.local/bin/bert-helpers/` when adopted by dotkit):

- `Dotkit` — marker file containing `bert-helpers`
- `load-depends` — kit dependencies (`python-setup`)
- `_symlinks_` — tools exported to PATH by dotkit setup, with the
  glosses `bert-helpers-help` prints
- `description` — kit one-liner for `bert-helpers-help`
- `version` — kit version
- `bin/bert-provision` — the hook script (bash, portable: Git Bash on
  Windows, bash on Unix). Installs to
  `~/.local/bin/bert-helpers/bin/bert-provision`. Follows
  `bashics/docs/BASH-CODING-STANDARD.prompt.md` (one documented
  exception: no `set -e` — the hook contract requires exit 0 always).
- `~/.local/etc/bert-helpers/` — config: `node.json` (from
  `etc/node.json.template` on first install, never overwritten by
  install; `bert-ws name` sets its `name` key),
  and a credential for `bert-daemon`: either `token` (this node's
  derived token; needs `BERT_NODE_IDENTITY`) or `secret` (the hive
  secret, 0600, placed by dotkit install). Prefer `token`: it can post
  only as this node. If both are present, `token` wins.
- `~/.local/share/bert-helpers/` — state: `outbox/` (session report
  queues; `*.jsonl.draining` is a queue the daemon has claimed and is
  delivering), `daemon.lock`.
- `etc/settings-snippet.{windows,unix}.json` — the SessionStart hook
  registration, merged (never overwritten) into the AI tool's
  settings.json by `install.sh`.
- `install.sh` — standalone idempotent installer (works outside a
  dotkit realm too, e.g. containers): places the kit, merges the hook
  registration.

## Install

```sh
./install.sh
```

On a fresh machine the hook fires from the *next* session (settings
merged during a session take effect then).

## Hand-run tools

Names and UX match bbert-helpers (`bbert-note` → `bert-note`, and so
on), so the same muscle memory works on both. `bert-helpers-help` lists
them; `<tool> -h` gives details.

- `bert-note "text"` / `echo text | bert-note` / `bert-note` (type,
  Ctrl-D sends), optionally `--thread <id>`: queues a `note` line (a
  directive from the human at the shell) with the thread and the local
  user.
- `bert-ws show | name "<text>" | list`: this node's id and display
  name. `tree`, `path` and `repo` print as gaps: bert identity is per
  node, not per workspace tree.
- `bert-report -k <kind> -t "text"`: queues a session-style report.

## Outbox line format

One JSON object per line: `kind` (`status`, `alert`, `result`,
`question`, or `note`) and `text`, plus optional `thread` (a
bert-thread id) and `user`. bert-daemon forwards `thread` and `user`
in the envelope and rejects lines where they're malformed.

## Environment

- `BERT_NODE_IDENTITY` — full identity override (escape hatch).
  Required with a derived token, which is valid for one identity.
- `MAILBOX_TOKEN` / `MAILBOX_SECRET` — the daemon's credential, instead
  of the `token` / `secret` file.
- `BERT_NET_HOSTNAME` — declares the network host (set once per
  docker/Coder host, e.g. `stablebeast`).
- `BERT_NODE_NAME` — per-container node name (e.g. `music-tools`).
- `BERT_IS_DELEGATE=1` — set by Bert's dispatcher; the hook stays quiet.
- `BERT_NO_REPORT=1` — set by the human; the hook stays quiet. Set
  persistently in the machine env to opt a whole machine out.

## Identity

`agent.<net-host>.<node>` — e.g. `agent.self.stablebeast`,
`agent.stablebeast.music-tools`. See the spec for the full resolution
rules.

## Outbox lines

One JSON object per line: `{"kind": "status|alert|result|question",
"text": "..."}`, plus an optional `"id"` (the pipe's message-id rule,
`[A-Za-z0-9._~-]{1,128}`). With an id, the daemon posts under that id, so
a writer that re-sends after a crash is delivered once. Without one, the
daemon assigns a fresh id per line.

## Tests

```sh
python3 -m unittest discover -s tests
```
