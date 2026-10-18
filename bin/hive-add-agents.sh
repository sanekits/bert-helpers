#!/usr/bin/env bash
set -euo pipefail
#shellcheck disable=2154
PS4='$( _0=$?; exec 2>/dev/null; realpath -- "${BASH_SOURCE[0]:-?}:${LINENO} ^$_0 ${FUNCNAME[0]:-?}()=>\" ) '
[[ -n "${DEBUGSH:-}" ]] && set -x

# add-agents.sh — bulk-add bert-q-matheson and mark-q-matheson as collaborators.
#
# Les runs this in git-bash. Takes a file listing repos, one per line as
# org/repo (blank lines and '#' comments ignored), and invites both agents
# to each repo via gh.
#
# Usage: add-agents.sh [-n] [-p permission] repos.txt
#   -n               dry run: print what would be done, change nothing
#   -p permission    pull | triage | push | maintain | admin (default: push)
#
# Example repos.txt:
#   Stabledog/songml
#   sanekits/bert-pipe
#   # Stabledog/not-yet
#
# Requires gh, authenticated as someone who can manage the listed repos
# (org owner, or repo admin). Idempotent: re-adding an existing
# collaborator is a no-op.

scriptName="${scriptName:-"$(command readlink -f -- "$0")"}"

die() {
    builtin echo "ERROR($(basename "${scriptName}")): $*" >&2
    builtin exit 1
}

{  # outer scope braces

    usage() {
        #shellcheck disable=2116
        cut -c 12- <<'EOF'
            Usage: add-agents.sh [-n] [-p permission] repos.txt

              repos.txt: one repo per line as org/repo.
                         Blank lines and lines starting with '#' are ignored.
              -n:        dry run — print what would be done, change nothing.
              -p:        permission to grant: pull | triage | push | maintain | admin
                         (default: push)
EOF
    }

    add_collaborator() {
        local repo="$1" bot="$2" permission="$3" dry_run="$4"
        if (( dry_run )); then
            echo "would add: $repo <- $bot ($permission)"
            return 0
        fi
        printf 'adding %-18s to %s (%s)... ' "$bot" "$repo" "$permission"
        local out
        if out="$(gh api --method PUT "repos/$repo/collaborators/$bot" \
                     --field permission="$permission" 2>&1)"; then
            echo "ok"
        else
            echo "FAILED"
            printf '%s\n' "$out" >&2
            return 1
        fi
    }

}

main() {
    local permission=push dry_run=0
    local opt
    while getopts ":np:h" opt; do
        case "$opt" in
            n) dry_run=1 ;;
            p) permission="$OPTARG" ;;
            h) usage; exit 0 ;;
            *) usage >&2; exit 1 ;;
        esac
    done
    shift $((OPTIND - 1))

    case "$permission" in
        pull|triage|push|maintain|admin) ;;
        *) die "invalid permission '$permission' (want pull|triage|push|maintain|admin)" ;;
    esac

    [[ $# -eq 1 ]] || { usage >&2; exit 1; }
    local file="$1"
    [[ -f "$file" ]] || die "file not found: $file"

    command -v gh >/dev/null 2>&1 || die "gh not found on PATH"
    gh auth status >/dev/null 2>&1 || die "gh is not authenticated (run: gh auth login)"

    local bots=(bert-q-matheson mark-q-matheson)
    local fail=0 repo line bot
    while IFS= read -r line || [[ -n "$line" ]]; do
        repo="$(printf '%s' "$line" | sed -e 's/^[[:space:]]*//' -e 's/[[:space:]]*$//')"
        [[ -z "$repo" || "$repo" == "#"* ]] && continue
        if [[ "$repo" != */* ]]; then
            echo "skip: '$repo' (want org/repo)" >&2
            continue
        fi
        for bot in "${bots[@]}"; do
            add_collaborator "$repo" "$bot" "$permission" "$dry_run" || fail=1
        done
        sleep 1 # be gentle with the API
    done < "$file"

    return "$fail"
}

if [[ -z "${sourceMe:-}" ]]; then
    main "$@"
    builtin exit
fi
command true
