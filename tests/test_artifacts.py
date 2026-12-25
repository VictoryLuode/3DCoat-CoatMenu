"""Exercise both downloadable packages, including a contaminated source tree."""
from __future__ import annotations

from contextlib import redirect_stdout
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import make_release  # noqa: E402
import verify_release  # noqa: E402
from fake_coat import fake_definitions  # noqa: E402


def run(*args, success=True):
    result = subprocess.run([sys.executable, *map(str, args)], capture_output=True, text=True)
    if (result.returncode == 0) != success:
        raise AssertionError((args, result.stdout[-700:], result.stderr[-700:]))


def should_fail(fn, *args):
    try:
        with redirect_stdout(io.StringIO()):
            fn(*args)
    except (ValueError, OSError, zipfile.BadZipFile):
        return
    raise AssertionError(f"Expected {fn.__name__} to reject this case")


def installed_copy(package):
    env = dict(os.environ, COATMENU_TEST_ARTIFACT=str(package),
               COATMENU_FOREGROUND_CHECK="0", QT_QPA_PLATFORM="offscreen")
    result = subprocess.run([sys.executable, str(ROOT / "tests/test_installed_copy.py")],
                            capture_output=True, text=True, env=env)
    if result.returncode:
        raise AssertionError((package.name, result.stdout[-800:], result.stderr[-800:]))
    print(f"  ok  {package.name} installed into isolated 2026-layout profile")


def main():
    version = make_release.version()
    draft = "# Changelog\r\n\r\n## Unreleased\r\n\r\n- Fixed it.\r\n\r\n## v0.0.0\r\n\r\n- Older."
    dated = verify_release.prepare_changelog(draft, version, "today")
    assert verify_release.release_notes(dated, version) == "- Fixed it.\n"
    assert f"## v{version} — today\r\n" in dated
    assert verify_release.prepare_changelog(dated, version, "later") == dated
    should_fail(verify_release.prepare_changelog, "## Unreleased\n", version, "today")
    should_fail(verify_release.release_notes, draft, version)
    with tempfile.TemporaryDirectory(prefix="coatmenu-build-") as temp:
        tmp = Path(temp)
        checkout, dist = tmp / "R&D 菜单", tmp / "packages"
        for filename in [*make_release.INCLUDE_FILES, ".version-bump.json",
                         "tools/make_release.py", "tools/verify_release.py"]:
            target = checkout / filename
            target.parent.mkdir(exist_ok=True, parents=True)
            shutil.copy2(ROOT / filename, target)
        for src, rel in make_release.build_pack.installer._iter_source_files():
            target = checkout / "coat_side" / rel
            target.parent.mkdir(exist_ok=True, parents=True)
            shutil.copy2(src, target)
        for rel in ("data/menus.json", "data/lists.json", "doctor.txt", "personal.py",
                    "actions/menus/CoatMenu_Test.py", "tmp.bak-1", "coatmenu/core/my.py",
                    "data/menus.json.unreadable-yesterday", "data/preferences.json"):
            target = checkout / "coat_side" / rel
            target.parent.mkdir(exist_ok=True, parents=True)
            target.write_text("PRIVATE_TEST_MARKER", encoding="utf-8")
        builder = checkout / "tools/make_release.py"
        run(builder, version, "--out", dist)
        run(builder, "1.2.3.4", "--out", dist, success=False)
        digests = verify_release.verify_packages(dist, version)
        assert len(digests) == 2
        os.utime(checkout / "README.md", (946684800, 946684800))
        run(builder, version, "--out", dist)
        assert digests == verify_release.verify_packages(dist, version)
        for name in digests:
            package = dist / name
            with zipfile.ZipFile(package) as archive:
                assert all(b"PRIVATE_TEST_MARKER" not in archive.read(f) for f in archive.namelist())
            installed_copy(package)

        # A contaminated updater is also harmless when run directly.
        profile = tmp / "Profiles & tests" / "3DCoat2026"
        (profile / "UserPrefs").mkdir(parents=True)
        fake_definitions(profile)
        ext = profile / "UserPrefs/Scripts/cExtensions/CoatMenu"
        config = ext / "data/menus.json"
        config.parent.mkdir(parents=True)
        mine = {"menus": [{"name": "Local", "items": ["Local"]}],
                "removed": ["quicktool", "prims", "shade"]}
        original = json.dumps(mine).encode()
        config.write_bytes(original)
        run(checkout / "install/install.py", "--documents", profile)
        assert config.read_bytes() == original and not (ext / "doctor.txt").exists()
        assert not (ext / "personal.py").exists() and not (ext / "coatmenu/core/my.py").exists()

        metadata = {"draft": False, "tag_name": "v" + version,
                    "assets": [{"name": key, "digest": value} for key, value in digests.items()]}
        verify = verify_release.verify_published
        verify(version, digests, "head", "head", metadata)
        should_fail(verify, version, digests, "head", "other", metadata)
        should_fail(verify, version, digests, "head", "head", dict(metadata, draft=True))
        metadata["assets"][0]["digest"] = "wrong"
        should_fail(verify, version, digests, "head", "head", metadata)
        native = next(dist.glob("*.3dcpack"))
        saved_native = native.read_bytes()
        native.unlink()
        should_fail(verify_release.verify_packages, dist, version)
        native.write_bytes(saved_native)
        with zipfile.ZipFile(next(dist.glob("*.zip")), "a") as archive:
            archive.writestr("CoatMenu/coat_side/data/menus.json", b"forbidden")
        should_fail(verify_release.verify_packages, dist, version)
        (checkout / "coat_side/coatmenu/core/menus.py").unlink()
        run(builder, version, "--out", dist, success=False)
    print("PACKAGE ISOLATION AND RELEASE CHECKS PASSED")


if __name__ == "__main__":
    main()
