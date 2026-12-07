#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."

test_python=python3
if [[ -x "$PWD/.venv/bin/python" ]]; then
    export PATH="$PWD/.venv/bin:$PATH"
    test_python="$PWD/.venv/bin/python"
fi

if [[ -z "${BILI_RESTIC_BIN:-}" && "$(uname -s)" == Darwin ]] && ! command -v restic >/dev/null; then
    mac_restic="$HOME/Library/Application Support/Biliup/bin/restic"
    if [[ -x "$mac_restic" ]]; then
        export BILI_RESTIC_BIN="$mac_restic"
    fi
fi

mkdir -p data/reports
test_root="$(mktemp -d "$PWD/data/reports/.core-XXXXXX")"
trap 'rm -rf -- "$test_root"' EXIT
export TMPDIR="$test_root"

if [[ -n "${BILIUP_PYTEST:-}" ]]; then
    "$BILIUP_PYTEST" -q tests --basetemp "$test_root/pytest"
else
    "${PYTHON:-$test_python}" -m pytest -q tests --basetemp "$test_root/pytest"
fi
npm --prefix web test
node --test tests/extension/*-test.mjs
