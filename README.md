# bert-helpers

Bert hive node kit. Stage 3 of the bbert→bert port: the SessionStart
provisioning hook (`bert-provision`). Pure context injection — resolves
the node's identity and tells each session where its outbox is. No
network I/O, no daemon needed (stage 4 adds the walk-in daemon that
drains the outbox).

Spec: `bert-provision-spec.md` in the Bert docs note
(Stabledog/notehub.default#20).

## Layout (dotkit conventions)

- `bin/bert-provision` — the hook script (bash, portable: Git Bash on
  Windows, bash on Unix). Installs to
  `~/.local/bin/bert-helpers/bin/bert-provision`.
- `~/.local/etc/bert-helpers/` — config: `node.json` (from
  `etc/node.json.template` on first install, never overwritten),
  `secret` (the hive secret, 0600, placed by dotkit install).
- `~/.local/share/bert-helpers/` — state: `outbox/` (session report
  queues), `daemon.lock`.
- `etc/settings-snippet.{windows,unix}.json` — the SessionStart hook
  registration, merged (never overwritten) into the AI tool's
  settings.json by `install.sh`.
- `install.sh` — idempotent installer: places the kit, merges the hook
  registration.

## Install

```sh
./install.sh
```

On a fresh machine the hook fires from the *next* session (settings
merged during a session take effect then).

## Environment

- `BERT_NODE_IDENTITY` — full identity override (escape hatch).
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
