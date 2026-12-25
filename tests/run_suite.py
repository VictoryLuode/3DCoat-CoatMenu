"""Isolate every test, including subprocesses spawned by packaged-install checks."""
from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys
import tempfile


def main():
    here = Path(__file__).resolve().parent
    failed = []
    tests = sorted(here.glob("test_*.py"))
    if not tests:
        raise SystemExit("No tests found")
    for test in tests:
        print(f"\n=== {test.name} ===", flush=True)
        with tempfile.TemporaryDirectory(prefix="coatmenu-suite-") as temp:
            home = Path(temp) / "Documents"
            (home / "3DCoat" / "UserPrefs").mkdir(parents=True)
            env = {k: v for k, v in os.environ.items() if not k.startswith("COATMENU_")}
            env.update(TEMP=temp, TMP=temp, TMPDIR=temp,
                       COATMENU_DOCUMENTS=str(home), COATMENU_FOREGROUND_CHECK="0",
                       COATMENU_LOG_PATH=str(Path(temp) / "test.log"),
                       QT_QPA_PLATFORM="offscreen", PYTHONDONTWRITEBYTECODE="1",
                       PYTHONUTF8="1", PYTHONIOENCODING="utf-8")
            result = subprocess.run([sys.executable, str(test)], env=env, cwd=here.parent)
            if result.returncode or list(home.rglob("CoatMenu.py")):
                failed.append(test.name)
    if failed:
        print("SUITE FAILED:", ", ".join(failed))
        return 1
    print(f"SUITE PASSED ({len(tests)} isolated test files)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
