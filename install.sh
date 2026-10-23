#!/usr/bin/env bash
# install.sh — install the bert-helpers kit (stage 3: provisioning hook).
# Idempotent: safe to re-run. Merges the SessionStart hook into the AI
# tool's settings.json (merge, never overwrite); with python3 available
# the merge is automatic, otherwise it prints what to add by hand.
set -u

KIT_SRC="$(cd "$(dirname "$0")" && pwd)"
KIT_BIN="${HOME}/.local/bin/bert-helpers"
KIT_ETC="${HOME}/.local/etc/bert-helpers"
KIT_SHARE="${HOME}/.local/share/bert-helpers"

mkdir -p "${KIT_BIN}/bin" "${KIT_ETC}" "${KIT_SHARE}/outbox"
for tool in bert-provision bert-daemon bert-report bert-note bert-ws bert-helpers-help; do
    cp "${KIT_SRC}/bin/${tool}" "${KIT_BIN}/bin/${tool}"
    chmod +x "${KIT_BIN}/bin/${tool}"
done
[ -f "${KIT_ETC}/node.json" ] || cp "${KIT_SRC}/etc/node.json.template" "${KIT_ETC}/node.json"
chmod 600 "${KIT_ETC}/node.json" 2>/dev/null || true

# Register as a dotkit: copy kit metadata and run the standard setup so
# _symlinks_ becomes ~/.local/bin/<tool> links (this is what puts
# bert-report etc. on PATH; the hook and daemon use absolute paths).
for f in Dotkit _symlinks_ version load-depends description setup.sh; do
    [ -f "${KIT_SRC}/${f}" ] && cp "${KIT_SRC}/${f}" "${KIT_BIN}/${f}"
done
chmod +x "${KIT_BIN}/setup.sh"
bash "${KIT_BIN}/setup.sh"

# settings.json location: native Windows vs Unix
if [ -n "${USERPROFILE:-}" ] && [ -d "${USERPROFILE}" ]; then
    SETTINGS="${USERPROFILE}/.claude/settings.json"
    SNIPPET="${KIT_SRC}/etc/settings-snippet.windows.json"
else
    SETTINGS="${HOME}/.claude/settings.json"
    SNIPPET="${KIT_SRC}/etc/settings-snippet.unix.json"
fi
mkdir -p "$(dirname "$SETTINGS")"

if command -v python3 >/dev/null 2>&1; then
    python3 - "$SETTINGS" "$SNIPPET" <<'EOF'
import json, sys
settings_path, snippet_path = sys.argv[1], sys.argv[2]
try:
    with open(settings_path) as f:
        settings = json.load(f)
except (FileNotFoundError, json.JSONDecodeError):
    settings = {}
with open(snippet_path) as f:
    snippet = json.load(f)
hook_cmd = snippet["hooks"]["SessionStart"][0]["hooks"][0]["command"]
hooks = settings.setdefault("hooks", {}).setdefault("SessionStart", [])
for entry in hooks:
    for h in entry.get("hooks", []):
        if h.get("command") == hook_cmd:
            print("hook already registered; nothing to do")
            sys.exit(0)
        if "bert-provision" in h.get("command", ""):
            h["command"] = hook_cmd  # moved checkout: repoint
            print("repointed moved bert-provision entry")
            break
    else:
        continue
    break
else:
    hooks.append(snippet["hooks"]["SessionStart"][0])
    print("registered SessionStart hook")
with open(settings_path, "w") as f:
    json.dump(settings, f, indent=2)
    f.write("\n")
EOF
else
    echo "python3 not found; merge this into ${SETTINGS} by hand:"
    cat "$SNIPPET"
fi

echo "installed: bin -> ${KIT_BIN}, etc -> ${KIT_ETC}, share -> ${KIT_SHARE}"

if [[ "${1:-}" == "--daemon" ]]; then
    # Residency for bert-daemon (stage 4). Idempotent-ish: re-running
    # re-installs cleanly.
    PY="${HOME}/.local/bin/python3"
    if [[ ! -x "$PY" ]]; then
        echo "ERROR: ${PY} not executable — dotkit python-setup missing?" >&2
        exit 1
    fi
    DAEMON="${KIT_BIN}/bin/bert-daemon"
    if [[ -n "${USERPROFILE:-}" ]] && [[ -d "${USERPROFILE}" ]]; then
        PYW="$(dirname "$PY")/pythonw.exe"
        [[ -x "$PYW" ]] || PYW="$PY"
        echo "Windows: create the logon task with:"
        echo "  schtasks /create /tn bert-daemon /tr \"\\\"${PYW}\\\" \\\"${DAEMON}\\\"\" /sc onlogon /f"
    elif command -v systemctl >/dev/null 2>&1 \
            && systemctl --user list-units >/dev/null 2>&1; then
        mkdir -p "${HOME}/.config/systemd/user"
        cat > "${HOME}/.config/systemd/user/bert-daemon.service" <<EOF
[Unit]
Description=Bert hive walk-in daemon
After=network-online.target

[Service]
ExecStart=${PY} ${DAEMON}
Restart=always
RestartSec=10

[Install]
WantedBy=default.target
EOF
        systemctl --user daemon-reload
        systemctl --user enable --now bert-daemon.service
        echo "systemd user unit installed and started"
    else
        # cron @reboot (+ start now; cron alone waits for a reboot)
        { crontab -l 2>/dev/null | grep -v "bert-helpers/bin/bert-daemon" || true
          echo "@reboot ${PY} ${DAEMON}"
        } | crontab -
        echo "cron @reboot entry installed"
        if ! pgrep -f "bert-helpers/bin/bert-daemon" >/dev/null 2>&1; then
            nohup "${PY}" "${DAEMON}" >/dev/null 2>&1 &
            echo "daemon started (pid $!)"
        else
            echo "daemon already running"
        fi
    fi
fi
