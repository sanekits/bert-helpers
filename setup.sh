#!/usr/bin/env bash
# setup.sh — dotkit-standard setup for the bert-helpers kit.
# Installs the ~/.local/bin symlinks declared in _symlinks_.
set -u

die() {
    echo "ERROR(bert-helpers-setup): $*" >&2
    exit 1
}

main() {
    local script_dir
    script_dir="$(cd "$(dirname "$0")" && pwd)"
    export DOTKIT_ROOT="${DOTKIT_ROOT:-${HOME}/.local/bin/dotkit}"
    if [ -f "${DOTKIT_ROOT}/dotkit-setup-base.sh" ]; then
        # shellcheck disable=SC1090
        source "${DOTKIT_ROOT}/dotkit-setup-base.sh" \
            || die "failed sourcing dotkit-setup-base.sh"
        cd "$script_dir" || die "cannot cd to $script_dir"
        dotkit_setup_base_main "bert-helpers"
    else
        # No dotkit framework on this node: link the tools directly.
        local line tool
        while IFS= read -r line; do
            case "$line" in ''|\#*) continue ;; esac
            tool="${line%%[[:space:]]*}"
            if [ -n "$tool" ] && [ -f "${script_dir}/bin/${tool}" ]; then
                ln -sf "./bert-helpers/bin/${tool}" "${HOME}/.local/bin/${tool}"
            fi
        done < "${script_dir}/_symlinks_"
        echo "bert-helpers tools linked (no dotkit framework found)"
    fi
}

if [ -z "${sourceMe:-}" ]; then
    main "$@"
fi

true
