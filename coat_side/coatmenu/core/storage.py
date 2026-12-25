"""Small atomic, UTF-8 file operations shared by the installer and editor."""
from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
import time
from pathlib import Path

ANY_REVISION = object()


class ChangedOnDisk(ValueError):
    """The saved configuration no longer matches the editor's starting point."""


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def revision(path: str) -> str | None:
    try:
        return digest(Path(path).read_bytes())
    except FileNotFoundError:
        return None


def check_revision(path: str, expected) -> None:
    if expected is not ANY_REVISION and revision(path) != expected:
        raise ChangedOnDisk("Menus changed on disk. Reload or export this draft before saving.")


def atomic_write(path: str, data: bytes, expected=ANY_REVISION) -> bool:
    """Write on the same volume. An unchanged file keeps its timestamps."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    check_revision(path, expected)
    if target.is_file() and target.read_bytes() == data:
        return False
    handle, tmp = tempfile.mkstemp(prefix="." + target.name + ".", dir=str(target.parent))
    try:
        with os.fdopen(handle, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        check_revision(path, expected)
        os.replace(tmp, path)
    finally:
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass
    return True


def json_bytes(data) -> bytes:
    return json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False).encode("utf-8")


def backups(path: str) -> list[Path]:
    target = Path(path)
    prefix = target.name + ".bak-coatmenu-"
    return sorted((item for item in target.parent.glob(prefix + "*")
                   if item.is_file() and re.fullmatch(r"\d{8}-\d{6}-\d{15,22}",
                                                      item.name[len(prefix):])), reverse=True)


def backup(path: str, keep: int = 10) -> Path | None:
    target = Path(path)
    if not target.is_file():
        return None
    history = backups(path)
    original = target.read_bytes()
    if history and history[0].read_bytes() == original:
        return history[0]
    stamp = time.strftime("%Y%m%d-%H%M%S") + "-" + str(time.time_ns())
    copy = target.with_name(target.name + ".bak-coatmenu-" + stamp)
    atomic_write(str(copy), original, expected=None)
    if copy.read_bytes() != original:
        raise OSError("Could not verify the menu backup")
    for stale in history[keep - 1:]:
        try:
            stale.unlink()
        except OSError:
            pass
    return copy
