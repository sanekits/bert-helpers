#!/usr/bin/env bash
# setup.sh — dotkit-standard setup for the bert-helpers kit.
# Installs the ~/.local/bin symlinks declared in _symlinks_.
#
# Dotkit is a hard requirement, not a nice-to-have. A missing framework
# means a broken environment: die loudly and stop, never fall back to a
# degraded install that hides the defect until it bites later.
set -u

die() {
    echo "ERROR(bert-helpers-setup): $*" >&2
    exit 1
}

main() {
    local script_dir
    script_dir="$(cd "$(dirname "$0")" && pwd)"
    export DOTKIT_ROOT="${DOTKIT_ROOT:-${HOME}/.local/bin/dotkit}"
    [ -f "${DOTKIT_ROOT}/dotkit-setup-base.sh" ] \
        || die "dotkit framework not found at ${DOTKIT_ROOT} -- broken environment, refusing to install"
    # shellcheck disable=SC1090
    source "${DOTKIT_ROOT}/dotkit-setup-base.sh" \
        || die "failed sourcing dotkit-setup-base.sh"
    cd "$script_dir" || die "cannot cd to $script_dir"
    dotkit_setup_base_main "bert-helpers"
}

if [ -z "${sourceMe:-}" ]; then
    main "$@"
fi

true
