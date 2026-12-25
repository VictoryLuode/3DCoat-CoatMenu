"""Run the actual batch entry point against temporary product and profile paths."""
from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

from fake_coat import fake_definitions

ROOT = Path(__file__).resolve().parents[1]


def interpreter(target):
    # The embedded 3DCoat distribution lacks venv. Use the same interpreter
    # with its existing read-only standard library for both discovery layouts.
    source = Path(getattr(sys, "_base_executable", None) or sys.executable)
    target.mkdir(parents=True)
    shutil.copy2(source, target / "python.exe")
    for dll in source.parent.glob("*.dll"):
        if dll.name.lower().startswith(("python", "vcruntime")):
            shutil.copy2(dll, target / dll.name)


def main():
    if os.name != "nt":
        print("Windows batch entry skipped on this platform")
        return
    with tempfile.TemporaryDirectory(prefix="coatmenu-batch-") as folder:
        temp = Path(folder)
        product = temp / "ProgramData"
        home = temp / "R&D 菜单"
        old, profile = home / "3DCoat", home / "3DCoat2026"
        (old / "UserPrefs").mkdir(parents=True)
        (profile / "UserPrefs").mkdir(parents=True)
        fake_definitions(profile)
        # An executable with a failing probe may not become the installer.
        unusable = product / "3DCoat" / "python-broken"
        unusable.mkdir(parents=True)
        shutil.copy2(Path(os.environ["SystemRoot"]) / "System32/where.exe", unusable / "python.exe")
        interpreter(product / "Pilgway/3DCoat 2026/python-test/Scripts")
        interpreter(profile / "python-local")
        env = dict(os.environ, ProgramData=str(product), PYTHONHOME=sys.base_prefix,
                   COATMENU_NO_PAUSE="1", COATMENU_DOCUMENTS=str(home))

        def invoke(*args, ok=True):
            result = subprocess.run(
                ["cmd.exe", "/d", "/c", r".\install.cmd", *args], cwd=ROOT / "install",
                capture_output=True, env=env, timeout=45)
            assert (result.returncode == 0) == ok, (result.stdout, result.stderr)
            assert not (old / "UserPrefs/Scripts").exists()
            return result.stdout

        # Ambiguous profile selection must fail, with no default destination.
        invoke(ok=False)
        assert not (profile / "UserPrefs/Scripts").exists()
        out = invoke("--documents", str(profile))
        assert b"3DCoat 2026\\python-test\\Scripts\\python.exe" in out, out
        active = profile / "UserPrefs/Scripts/cExtensions/CoatMenu/data/menus.json"
        original = active.read_bytes()
        env["ProgramData"] = str(temp / "empty")
        out = invoke("--documents", str(profile))
        assert b"3DCoat2026\\python-local\\python.exe" in out, out
        assert active.read_bytes() == original
        invoke("--uninstall", "--documents", str(profile))
        assert (profile / "CoatMenu-menus-backup.json").read_bytes() == original
        assert not active.exists()
    print("WINDOWS INSTALLER CHECKS PASSED")


if __name__ == "__main__":
    main()
