#!/usr/bin/env bash
# Opt-in mutation testing for the invariant-critical pure modules.
#
# Requirements:
#   python3 -m pip install -e '.[dev,mutation]'
#
# Usage:
#   scripts/mutation.sh                 # incremental run, 80% minimum score
#   MUTMUT_CLEAN=1 scripts/mutation.sh  # discard cached results and rerun all
#   MUTMUT_MIN_SCORE=85 scripts/mutation.sh
#   MUTMUT_MAX_CHILDREN=8 scripts/mutation.sh
#
# The target modules and the tests that may kill their mutants live in
# ``[tool.mutmut]`` in pyproject.toml.  A survivor is a test gap: either add a
# test that fails on the mutant or document why the mutation is equivalent.
# This is deliberately not part of `make check`; run it before releases and
# after changing policy, the state machine, or their tests.
set -euo pipefail

cd "$(dirname "$0")/.."

MIN_SCORE="${MUTMUT_MIN_SCORE:-80}"
MAX_CHILDREN="${MUTMUT_MAX_CHILDREN:-4}"

if ! python3 -c "import mutmut" >/dev/null 2>&1; then
    echo "error: mutmut is not installed; run: python3 -m pip install -e '.[dev,mutation]'" >&2
    exit 2
fi

if [[ "${MUTMUT_CLEAN:-0}" == "1" ]]; then
    echo "==> clearing cached mutation results"
    rm -rf .mutmut
fi

echo "==> mutating [tool.mutmut] targets (max ${MAX_CHILDREN} children)"
python3 -m mutmut run --max-children "$MAX_CHILDREN"

echo
echo "==> surviving mutants"
python3 -m mutmut results
python3 -m mutmut export-cicd-stats

python3 - "$MIN_SCORE" <<'PY'
import json
import sys
from pathlib import Path

minimum = float(sys.argv[1])
stats = json.loads(Path(".mutmut/mutmut-cicd-stats.json").read_text(encoding="utf-8"))
denominator = (
    stats.get("killed", 0)
    + stats.get("survived", 0)
    + stats.get("timeout", 0)
    + stats.get("suspicious", 0)
    + stats.get("segfault", 0)
)
score = 100.0 * stats.get("killed", 0) / denominator if denominator else 100.0
print(
    "==> mutation score: "
    f"{score:.1f}% "
    f"({stats.get('killed', 0)} killed, {stats.get('survived', 0)} survived, "
    f"{stats.get('timeout', 0)} timeout, {stats.get('no_tests', 0)} no-tests, "
    f"{denominator} scored)"
)
if score < minimum:
    print(f"error: mutation score {score:.1f}% is below the {minimum:.1f}% minimum", file=sys.stderr)
    sys.exit(1)
PY
