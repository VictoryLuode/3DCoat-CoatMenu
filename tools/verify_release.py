"""Check exact package contents, version, tag target and published digests."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "install"))
import build_pack  # noqa: E402


def _section(text, heading):
    match = re.search(r"^##[ \t]+" + heading + r"(?=[ \t\r\n]|$)[^\r\n]*", text, re.M)
    if not match:
        return None, ""
    section = re.split(r"^##[ \t]", text[match.end():], maxsplit=1, flags=re.M)[0].strip()
    if not section or section.startswith("- TODO"):
        raise ValueError("Complete the changelog before releasing")
    return match, section


def release_notes(text, version):
    match, notes = _section(text, "v" + re.escape(version))
    if not match:
        raise ValueError("No notes for this version")
    return notes + "\n"


def prepare_changelog(text, version, today):
    """Use authored release notes, keeping previous dates and line endings intact."""
    existing, _ = _section(text, "v" + re.escape(version))
    if existing:
        return text
    draft, _ = _section(text, "Unreleased")
    if not draft:
        raise ValueError("Add notes under ## Unreleased first")
    return text[:draft.start()] + f"## v{version} — {today}" + text[draft.end():]


def digest(path: Path) -> str:
    return "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest()


def verify_packages(directory, version: str) -> dict[str, str]:
    """Reject missing, duplicate, additional, corrupted or outdated payloads."""
    from make_release import INCLUDE_FILES

    if version != build_pack.extension_version():
        raise ValueError("Version differs from the package source")
    config = json.loads((ROOT / ".version-bump.json").read_text(encoding="utf-8"))
    release_notes((ROOT / "CHANGELOG.md").read_text(encoding="utf-8"), version)
    artifacts = [path.format(version=version) for path in config["artifacts"]]
    names = [f"CoatMenu-v{version}.zip", f"CoatMenu-{version}.3dcpack"]
    if artifacts != ["dist/" + name for name in names]:
        raise ValueError("The release manifest must list both exact artifact paths")
    sources = {rel: Path(src).read_bytes() for src, rel in build_pack.installer._iter_source_files()}
    zip_data = {"CoatMenu/coat_side/" + name: data for name, data in sources.items()}
    zip_data.update({"CoatMenu/" + name: (ROOT / name).read_bytes() for name in INCLUDE_FILES})
    base = "UserPrefs/Scripts/cExtensions/CoatMenu/"
    pack_data = {base + name: data for name, data in sources.items()}
    pack_data[base + "CoatMenu-README.txt"] = build_pack._readme("CoatMenu", version).encode()
    digests = {}
    for name, expected in zip(names, (zip_data, pack_data)):
        path = Path(directory) / name
        with zipfile.ZipFile(path) as archive:
            if sorted(archive.namelist()) != sorted(expected):
                raise ValueError(f"{name}: unexpected, duplicate or missing files")
            for member, data in expected.items():
                if archive.read(member) != data:
                    raise ValueError(f"{name}: content mismatch for {member}")
        digests[name] = digest(path)
        print(f"{name}  {digests[name]}")
    return digests


def verify_published(version, expected, commit, remote_tag, release):
    if remote_tag != commit:
        raise ValueError("Published tag does not point to the release commit")
    if release["tag_name"] != "v" + version or release["draft"]:
        raise ValueError("Wrong release tag or unpublished draft")
    assets = release["assets"]
    if len(assets) != len(expected) or {a["name"]: a.get("digest") for a in assets} != expected:
        raise ValueError("Published files or SHA-256 digests do not match the build")


def _read(*args):
    return subprocess.check_output(args, cwd=ROOT, encoding="utf-8").strip()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("version")
    parser.add_argument("--out", type=Path, default=ROOT / "dist")
    parser.add_argument("--published", action="store_true")
    args = parser.parse_args()
    digests = verify_packages(args.out, args.version)
    if args.published:
        tag = "v" + args.version
        commit = _read("git", "rev-parse", "HEAD")
        if _read("git", "rev-parse", tag + "^{commit}") != commit:
            raise ValueError("Local tag and HEAD disagree")
        ref = "refs/tags/" + tag + "^{}"
        remote = _read("git", "ls-remote", "--exit-code", "origin", ref).split()
        if len(remote) != 2 or remote[1] != ref:
            raise ValueError("Annotated tag missing on origin")
        release = json.loads(_read("gh", "api", "repos/{owner}/{repo}/releases/tags/" + tag))
        verify_published(args.version, digests, commit, remote[0], release)
        print(f"Verified {tag} at {commit} with both assets · {release['html_url']}")


if __name__ == "__main__":
    main()
