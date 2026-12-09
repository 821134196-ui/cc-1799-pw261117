#!/bin/sh
# Reproduce the evidence bundle.  Read-only collector; the fixture is never
# modified (verify: sha256sum of the ELF before and after is identical, no
# POKETEXT/POKEDATA, no int3 patching, no LD_PRELOAD).
#
# Usage: sh collect/run_all.sh [outdir] [repeats]
#   repeats > 1 keeps `-1..-N` suffixes; the first run of each mode is the
#   canonical one quoted in the report.
set -eu
ELF=${ELF:-/workspace/.task-inputs/lab-01.elf}
OUT=${1:-/workspace/collect/evidence}
REPEATS=${2:-${REPEATS:-1}}
DIR=$(dirname "$0")
mkdir -p "$OUT"

before=$(sha256sum "$ELF" | cut -d' ' -f1)

run_case() {
    label=$1; shift
    trace="$OUT/trace-$label.txt"
    python3 -I -u "$DIR/readonly_trace.py" "$@" > "$trace" 2>&1 ||
        { echo "collector failed for $label" >&2; exit 1; }
    python3 -I "$DIR/verify_attribution.py" "$trace" --mode-name "$label" \
        > "$OUT/report-$label.md" 2>&1 ||
        { echo "verifier FAILED for $label (see $OUT/report-$label.md)" >&2; exit 1; }
}

# Canonical three modes (the first run is what the report cites).
run_case normal "$ELF" normal
run_case edge   "$ELF" edge
run_case early  "$ELF" early

# Controlled-late run: park the side that swaps first, so the normally
# second side completes its swap first; proves first-arrival survives.
run_case edge-delay-child "$ELF" edge --delay-switch=child

# Extra repeats for sampling variability (swap order / timing).
[ "$REPEATS" -gt 1 ] && {
    i=2
    while [ "$i" -le "$REPEATS" ]; do
        for m in normal edge early; do
            python3 -I -u "$DIR/readonly_trace.py" "$ELF" "$m" \
                > "$OUT/trace-$m-$i.txt" 2>&1
            python3 -I "$DIR/verify_attribution.py" "$OUT/trace-$m-$i.txt" \
                --mode-name "$m-$i" > "$OUT/report-$m-$i.md" 2>&1 ||
                { echo "verifier FAILED for $m-$i" >&2; exit 1; }
        done
        i=$((i + 1))
    done
}

after=$(sha256sum "$ELF" | cut -d' ' -f1)
if [ "$before" != "$after" ]; then
    echo "ELF CHANGED DURING COLLECTION: $before -> $after" >&2
    exit 1
fi
echo "fixture sha256 unchanged: $before"

echo "evidence written to $OUT"
du -cb "$OUT"/* | tail -1 | awk '{printf "total bytes: %d (%.1f KiB)\n", $1, $1/1024}'
