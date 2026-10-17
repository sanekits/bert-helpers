#!/usr/bin/env bash
# install.sh — install the bert-helpers kit (stage 3: provisioning hook).
# Idempotent: safe to re-run. Merges the SessionStart hook into the AI
# tool's settings.json (merge, never overwrite); with python3 available
# the merge is automatic, otherwise it prints what to add by hand.
set -u

KIT_SRC="$(cd "$(dirname "$0")" && pwd)"
KIT_HOME="${HOME}/.local/share/bert-helpers"

mkdir -p "${KIT_HOME}/bin" "${KIT_HOME}/outbox"
cp "${KIT_SRC}/bin/bert-provision" "${KIT_HOME}/bin/bert-provision"
chmod +x "${KIT_HOME}/bin/bert-provision"
[ -f "${KIT_HOME}/node.json" ] || cp "${KIT_SRC}/etc/node.json.template" "${KIT_HOME}/node.json"
chmod 600 "${KIT_HOME}/node.json" 2>/dev/null || true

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

echo "installed to ${KIT_HOME}"
