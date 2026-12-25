"""Profile preferences are independent of editable menu drafts and exports."""
from __future__ import annotations

import json
import os
from pathlib import Path

from coatmenu.core import paths, storage
from coatmenu.core.log import log

_CACHE = None
_DATA = {}


def filename() -> str:
    return os.path.join(paths.data_dir(), "preferences.json")


def _load() -> dict:
    global _CACHE, _DATA
    target = filename()
    stamp = paths.file_stamp(target)
    if stamp != _CACHE:
        try:
            data = json.loads(Path(target).read_text(encoding="utf-8-sig"))
            if not isinstance(data, dict):
                raise ValueError("Expected an object")
        except FileNotFoundError:
            data = {}
        except (ValueError, OSError, RecursionError) as exc:
            log(f"Preferences unavailable: {exc}")
            return {}
        _DATA, _CACHE = data, stamp
    return _DATA


def get(key: str, default=None):
    return _load().get(key, default)


def set_value(key: str, value) -> bool:
    global _CACHE
    path = filename()
    try:
        expected = storage.revision(path)
        current = _load()
        if paths.file_stamp(path) != _CACHE:
            return False  # leave unreadable settings alone
        if current.get(key) != value:
            storage.atomic_write(path, storage.json_bytes({**current, key: value}), expected)
            _CACHE = None
        return True
    except (ValueError, OSError) as exc:
        log(f"Could not save preference {key}: {exc}")
        return False


def language() -> str:
    value = get("language", "auto")
    if value in ("zh", "en"):
        return value
    try:
        import coat
        name = str(coat.ui.getCurrentLanguage()).casefold()
        if "chinese" in name or name.startswith(("zh", "中文", "简体", "繁體")):
            return "zh"
    except Exception:
        pass
    return "en"


def ids(key: str) -> list[str]:
    entries = get(key, [])
    return [cid for cid in entries if isinstance(cid, str)] if isinstance(entries, list) else []


def record_recent(cid: str) -> None:
    key = cid.lstrip("$")
    if key:
        recent = [key] + [c for c in ids("recent") if c != key][:29]
        set_value("recent", recent)
