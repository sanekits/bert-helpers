#!/usr/bin/env bash
# append-drvfs.sh: concurrent O_APPEND writers through the Windows mount stay
# line-atomic at the hive_log line cap (bert-architecture#51, design §5.1).
#
#   bash tests/append-drvfs.sh [--cross-distro]
#
# Runs on Stablebeast only: it writes under /mnt/c/temp (DrvFs over 9p), not
# the store. Elsewhere it prints SKIP with the reason and exits 0.
# --cross-distro adds 4 writers in Ubuntu-24.04 (Les's distro, via wsl.exe)
# appending to the same file, as the 11-28 design test did.
# Each writer appends 400 lines of each size 200 B, 4 KiB and 8 KiB (the
# cap); every line must come back whole. The test file is deleted after.

set -euo pipefail

die() { builtin echo "append-drvfs: FAIL: $*" >&2; builtin exit 1; }

cross=0
[[ ${1:-} == --cross-distro ]] && cross=1

if [[ ! -d /mnt/c/temp ]] || ! grep -qi microsoft /proc/version 2>/dev/null; then
    builtin echo "append-drvfs: SKIP: needs WSL with C:\\temp at /mnt/c/temp (Stablebeast); not here" >&2
    builtin exit 0
fi

dir="$(mktemp -d /mnt/c/temp/hive-log-append-test.XXXXXX)"
trap 'rm -rf -- "${dir}"' EXIT
file="${dir}/append.log"

writer='
import os, sys
path, tag, n = sys.argv[1], sys.argv[2], int(sys.argv[3])
fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
for size in (200, 4096, 8192):
    for i in range(n):
        head = "%s %d %d " % (tag, size, i)
        line = (head + "x" * (size - len(head) - 1) + "\n").encode()
        assert os.write(fd, line) == len(line)
os.close(fd)
'

pids=()
for w in 1 2 3 4; do
    python3 -c "${writer}" "${file}" "hive${w}" 400 & pids+=($!)
done
if (( cross )); then
    # Ubuntu-24.04 mounts C: at /mnt/c too, so the path is the same there.
    for w in 1 2 3 4; do
        wsl.exe -d Ubuntu-24.04 --cd / -- python3 -c "${writer}" "${file}" "ubu${w}" 400 & pids+=($!)
    done
fi
for p in "${pids[@]}"; do wait "${p}" || die "writer ${p} failed"; done

python3 - "${file}" "$(( (4 + 4 * cross) * 3 * 400 ))" <<'EOF'
import sys
path, want = sys.argv[1], int(sys.argv[2])
data = open(path, "rb").read()
lines = data.split(b"\n")
assert lines.pop() == b"", "file does not end in \\n"
bad = 0
for l in lines:
    parts = l.split(b" ", 3)
    try:
        size = int(parts[1])
        ok = len(l) + 1 == size and set(parts[3]) <= {ord("x")}
    except (IndexError, ValueError):
        ok = False
    bad += not ok
switches = sum(1 for a, b in zip(lines, lines[1:]) if a.split(b" ")[0] != b.split(b" ")[0])
print("append-drvfs: %d lines, %d torn, %d writer switches" % (len(lines), bad, switches))
if bad or len(lines) != want:
    print("append-drvfs: FAIL: want %d whole lines" % want, file=sys.stderr)
    sys.exit(1)
print("append-drvfs: PASS")
EOF
