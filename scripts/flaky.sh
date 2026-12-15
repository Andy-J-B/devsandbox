#!/usr/bin/env bash
# Hunt for order-dependent and flaky tests.
#
# Each pass runs the selected suite under a different pytest-randomly seed.
# Any pass that fails (even if a later pass succeeds) is reported, because a
# test that depends on execution order or ambient state is still a flake.
#
# Usage:
#   scripts/flaky.sh                          # unit + contract, 3 passes
#   REPEAT=5 scripts/flaky.sh                 # more passes
#   FLAKY_MARKERS="unit or contract" scripts/flaky.sh
#   scripts/flaky.sh tests/unit/test_foo.py   # a subset, still repeated
#   scripts/flaky.sh -k scheduler             # extra pytest arguments
#
# Reruns are opt-in and off by default: a rerun can hide the very flake this
# script is looking for.  Set RERUNS=2 to additionally repeat failed tests
# within a pass; pytest prints which tests needed a rerun.
#
# Reproduce a failure with the seed printed by pytest:
#   python3 -m pytest -q --randomly-seed=<seed> <node id>
#
# Duration tracking is always on (``--durations=15`` in pyproject.toml); this
# script also prints the total wall time per pass so regressions are visible.
set -uo pipefail

cd "$(dirname "$0")/.."

MARKERS="${FLAKY_MARKERS:-unit or contract}"
REPEAT="${REPEAT:-3}"
RERUNS="${RERUNS:-0}"
SEED_BASE="${FLAKY_SEED_BASE:-$(date +%s)}"
PYTEST_ARGS=(-q -m "$MARKERS" --durations=15 -ra)

if [[ "$RERUNS" -gt 0 ]]; then
    PYTEST_ARGS+=(--reruns="$RERUNS" --reruns-delay=1)
    echo "note: reruns=${RERUNS}; a test that only passes on retry is a flake."
fi

if [[ $# -gt 0 ]]; then
    set -- "$@"
else
    set --
fi

FAILED_PASSES=()
STARTED_AT=$(date +%s)

for pass in $(seq 1 "$REPEAT"); do
    seed=$((SEED_BASE + pass * 1009))
    echo
    echo "==> flake pass ${pass}/${REPEAT} (pytest-randomly seed ${seed})"
    pass_started=$(date +%s)
    if python3 -m pytest "${PYTEST_ARGS[@]}" --randomly-seed="$seed" "$@"; then
        echo "==> pass ${pass} ok ($(($(date +%s) - pass_started))s)"
    else
        echo "==> pass ${pass} FAILED (seed ${seed})" >&2
        FAILED_PASSES+=("$pass(seed=${seed})")
    fi
done

echo
echo "==> flake hunt finished in $(($(date +%s) - STARTED_AT))s"
if [[ ${#FAILED_PASSES[@]} -gt 0 ]]; then
    echo "failed passes: ${FAILED_PASSES[*]}" >&2
    exit 1
fi
echo "all ${REPEAT} randomized passes passed"
