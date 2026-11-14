#!/usr/bin/env bash
# install.sh — install the bert-helpers kit on this box. Idempotent.
#
#   install.sh [--identity agent.<net>.<node>] [--transport resident|scheduled|courier]
#
# Places the kit (bin/, lib/, dotkit metadata) in ~/.local/bin/bert-helpers,
# runs the dotkit setup (PATH links), links the claude.d drop-in, records
# --identity/--transport in node.json (other keys kept), and runs
# bert-register-if-needed (hook merge, /bert-ws-rename, daemon if resident).
#
# Transports (who delivers this box's outbox to the pipe; #11 rev 3):
#   resident   bert-daemon runs here (started by bert-register-if-needed)
#   scheduled  a scheduler runs `bert-daemon --once` here every minute,
#              with this box's post key (the hive distro's systemd timer)
#   courier    another box drains this share with ITS key (Stablebeast
#              Windows); no credential may live here, so a leftover hive
#              `secret` is deleted.
# resident and scheduled need this box's post key in ~/.local/etc/bert-helpers/token
# (bert-pipe clients/pipe-key.py new <identity> --scope post --out <that file>).
set -u

#shellcheck disable=2154
PS4='$( _0=$?; exec 2>/dev/null; realpath -- "${BASH_SOURCE[0]:-?}:${LINENO} ^$_0 ${FUNCNAME[0]:-?}()=> " )'
[[ -n "${DEBUGSH:-}" ]] && set -x

die() { printf 'ERROR(bert-helpers install): %s\n' "$*" >&2; exit 1; }

KIT_SRC="$(cd "$(dirname "$0")" && pwd)"
KIT_BIN="${HOME}/.local/bin/bert-helpers"
KIT_ETC="${HOME}/.local/etc/bert-helpers"
KIT_SHARE="${HOME}/.local/share/bert-helpers"
PY="${HOME}/.local/bin/python3"

main() {
    local identity transport tool f
    identity="" transport=""
    while [[ $# -gt 0 ]]; do
        case "$1" in
            --identity) identity="${2:-}"; shift 2 ;;
            --transport) transport="${2:-}"; shift 2 ;;
            -h|--help) sed -n '2,19p' "$0" | cut -c 3-; return 0 ;;
            *) die "unknown argument: $1 (see --help)" ;;
        esac
    done
    case "$transport" in ""|resident|scheduled|courier) ;; *) die "bad --transport $transport" ;; esac
    [[ -x "$PY" ]] || die "$PY missing: install the python-setup kit first (load-depends)"

    mkdir -p "${KIT_BIN}/bin" "${KIT_BIN}/lib" "${KIT_ETC}" "${KIT_SHARE}/outbox" || die "mkdir failed"
    for tool in bert-provision bert-daemon bert-report bert-note bert-ws bert-helpers-help \
                bert-register-if-needed; do
        cp "${KIT_SRC}/bin/${tool}" "${KIT_BIN}/bin/${tool}" || die "copy ${tool} failed"
        chmod +x "${KIT_BIN}/bin/${tool}"
    done
    rm -rf "${KIT_BIN}/lib/__pycache__"
    rm -f "${KIT_BIN}/lib"/*.py
    cp "${KIT_SRC}"/lib/*.py "${KIT_BIN}/lib/" || die "copy lib failed"
    for f in Dotkit _symlinks_ version load-depends description setup.sh; do
        cp "${KIT_SRC}/${f}" "${KIT_BIN}/${f}" || die "copy ${f} failed"
    done
    chmod +x "${KIT_BIN}/setup.sh"
    bash "${KIT_BIN}/setup.sh" || die "dotkit setup failed"

    [[ -f "${KIT_ETC}/node.json" ]] || cp "${KIT_SRC}/etc/node.json.template" "${KIT_ETC}/node.json"
    "$PY" -I "${KIT_BIN}/lib/bert_register.py" --set-node "$identity" "$transport" \
        || die "node.json update failed"

    if [[ "$transport" == courier ]]; then
        for f in secret token; do
            if [[ -e "${KIT_ETC}/${f}" ]]; then
                rm -f "${KIT_ETC}/${f}" && echo "deleted ${KIT_ETC}/${f}: a courier node holds no credential"
            fi
        done
    fi

    mkdir -p "${HOME}/.local/bin/claude.d" || die "mkdir claude.d failed"
    ln -sfn "${KIT_BIN}/bin/bert-register-if-needed" "${HOME}/.local/bin/claude.d/50-bert-register"
    "${KIT_BIN}/bin/bert-register-if-needed" -v || die "bert-register-if-needed failed (above)"

    echo "installed: bin -> ${KIT_BIN}, etc -> ${KIT_ETC}, share -> ${KIT_SHARE}"
}

if [[ -z "${sourceMe:-}" ]]; then
    main "$@"
    builtin exit
fi
command true
