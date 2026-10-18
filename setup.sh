#!/usr/bin/env bash
# setup.sh — dotkit-standard setup for the bert-helpers kit.
# Installs the ~/.local/bin symlinks declared in _symlinks_.
#
# Invoked by the dotkit machinery (setup.sh bert-helpers), not by hand.
# It is not this kit's job to validate the dotkit install: it just
# invokes what should be there, and a missing framework aborts loudly
# as the natural consequence. No fallbacks, ever.
set -u

die() {
    echo "ERROR(bert-helpers-setup): $*" >&2
    exit 1
}

main() {
    local script_dir
    script_dir="$(cd "$(dirname "$0")" && pwd)"
    export DOTKIT_ROOT="${DOTKIT_ROOT:-${HOME}/.local/bin/dotkit}"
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
