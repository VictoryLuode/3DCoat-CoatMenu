#!/usr/bin/env bash
# CoatMenu test suite.
#
# Every test_*.py under tests/ runs in its own process. Uses 3DCoat's bundled
# Python when present (it is the exact interpreter + PySide6 the extension runs
# against); falls back to whatever `python` is on PATH.
#
# Note: MSYS paths must be handed to the native Windows interpreter in the
# "C:/x/y" form (cygpath -m) - "//h/Dev/..." would be misread as H:\h\Dev\...
set -uo pipefail
export PYTHONUTF8=1 PYTHONDONTWRITEBYTECODE=1

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(dirname "$HERE")"

# Panels close themselves when another application takes the foreground; under
# the offscreen platform there is no meaningful foreground window, so tests turn
# that check off (the behaviour itself is covered by a mocked case in test_popup).
export COATMENU_FOREGROUND_CHECK=0

find_python() {
    local cand
    for cand in \
        "$HOME/Documents/3DCoat/python-3.11.9/python.exe" \
        "$(cygpath -u "${USERPROFILE:-$HOME}" 2>/dev/null)/Documents/3DCoat/python-3.11.9/python.exe"; do
        if [ -n "$cand" ] && [ -x "$cand" ] && "$cand" -c "import sys; import PySide6" >/dev/null 2>&1; then
            echo "$cand"
            return 0
        fi
    done
    for cand in python python3; do
        if "$cand" -c "import sys; import PySide6" >/dev/null 2>&1; then
            command -v "$cand"
            return
        fi
    done
}

PY="$(find_python)"
if [ -z "$PY" ]; then
    echo "no python found"
    exit 2
fi
echo "python: $PY"

cd "$ROOT" || exit 2
RUNNER="$(cygpath -m "$HERE/run_suite.py" 2>/dev/null || echo "$HERE/run_suite.py")"
QT_QPA_PLATFORM=offscreen "$PY" "$RUNNER"
