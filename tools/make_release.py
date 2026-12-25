"""Build and read back the ZIP installer and native extension package.

    python tools/make_release.py
    python tools/make_release.py --out dist/local-review

Both archives contain the same explicit runtime payload. The ZIP includes the
installer and documentation. The pack adds a short set of startup instructions.
"""

from __future__ import annotations

import argparse
import os
import sys
import tempfile
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DIST = os.path.join(ROOT, "dist")

EXTENSION_NAME = "CoatMenu"

sys.path.insert(0, os.path.join(ROOT, "install"))
import build_pack  # noqa: E402

INCLUDE_FILES = ("README.md", "LICENSE", "CHANGELOG.md",
                 "install/install.cmd", "install/install.py", "install/build_pack.py")


def version() -> str:
    return build_pack.extension_version()


def build_zip(tag: str, directory=DIST) -> tuple[str, int]:
    """Use the same explicit payload as the updater and the native pack."""
    if tag != version():
        raise ValueError("Archive version differs from __version__")
    target = os.path.join(directory, f"{EXTENSION_NAME}-v{tag}.zip")
    entries = [(src, "coat_side/" + rel) for src, rel in build_pack.installer._iter_source_files()]
    entries.extend((os.path.join(ROOT, name), name) for name in INCLUDE_FILES)
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as archive:
        for source, name in entries:
            if os.path.islink(source):
                raise ValueError(f"Redirected release input: {name}")
            with open(source, "rb") as stream:
                build_pack.add_file(archive, f"{EXTENSION_NAME}/{name}", stream.read())
    return target, len(entries)


def main() -> int:
    parser = argparse.ArgumentParser(description="Build and check both CoatMenu packages")
    parser.add_argument("version", nargs="?", help="expected version, checked against __version__")
    parser.add_argument("--out", default=DIST)
    args = parser.parse_args()
    tag = version()
    if args.version and args.version.lstrip("v") != tag:
        parser.error(f"Expected version differs from code version {tag}")
    from verify_release import verify_packages
    destination = os.path.abspath(args.out)
    os.makedirs(destination, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=destination, prefix=".coatmenu-build-") as staging:
        target, added = build_zip(tag, staging)
        pack = build_pack.build(os.path.join(staging, f"{EXTENSION_NAME}-{tag}.3dcpack"), version=tag)
        with zipfile.ZipFile(pack) as archive:
            entries = len(archive.namelist())
        verify_packages(staging, tag)
        for package, count in ((target, added), (pack, entries)):
            final = os.path.join(destination, os.path.basename(package))
            os.replace(package, final)
            print(f"{final}  ({count} files, {os.path.getsize(final) / 1024:.0f} KB)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

