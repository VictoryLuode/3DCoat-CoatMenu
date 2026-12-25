"""
CoatMenu - hotkey lookup.

3DCoat stores every binding in ``UserPrefs/Preferences/Options_Hotkeys.xml``.
We only ever **read** it. It tells us which key launches a given menu, which is
what the editor shows next to each list (and how two lists bound to one key are
caught). Nothing in CoatMenu ever depends on a key being held down.

Two ids can exist for the same script:

* the menu id we register (``CoatMenu_Show``)
* ``execute:<absolute script path>`` - created when the user binds the script
  from 3DCoat's Scripts browser

They are usually bound to the same key but not guaranteed, so we prefer the
candidate whose key is *currently held*.
"""
from __future__ import annotations

import os
from functools import lru_cache

from coatmenu.core import paths, rooms
from coatmenu.core.log import log

_NAMED_VK = {
    "BACK": 0x08,
    "TAB": 0x09,
    "ENTER": 0x0D,
    "ESC": 0x1B,
    "SPACE": 0x20,
    "INS": 0x2D,
    "DELETE": 0x2E,
    "UP": 0x26,
    "DOWN": 0x28,
    "LEFT": 0x25,
    "RIGHT": 0x27,
    "HOME": 0x24,
    "END": 0x23,
    "PGUP": 0x21,
    "PGDN": 0x22,
    "NUM*": 0x6A,
    "NUM/": 0x6F,
    "NUM_MINUS": 0x6D,
    "NUM_PLUS": 0x6B,
    "NUM.": 0x6E,
}


def code_to_vk(code: str) -> int:
    """Map a 3DCoat hotkey ``<Code>`` value to a Win32 virtual key.

    Returns 0 when the code is unbound (``key_00``) or unrecognised.
    """
    if not code:
        return 0
    raw = code.strip()
    upper = raw.upper()
    if not upper.isascii():
        return 0
    if upper.startswith("KEY_"):
        tail = upper[4:]
        if not 1 <= len(tail) <= 2 or any(d not in "0123456789ABCDEF" for d in tail):
            return 0
        vk = int(tail, 16)
        return vk if 0 < vk < 255 else 0
    if upper in _NAMED_VK:
        return _NAMED_VK[upper]
    if upper.startswith("F") and len(upper) in (2, 3) and upper[1:].isdigit():
        key = int(upper[1:])
        return 0x70 + key - 1 if 1 <= key <= 24 else 0
    if upper.startswith("NUM") and len(upper) == 4 and upper[3].isdigit():
        return 0x60 + int(upper[3])
    if len(raw) == len(upper) == 1 and upper.isalnum():
        return ord(upper)
    return 0


def binding_id(command: str) -> str:
    """Match script bindings by their actual path, including escaped XML."""
    from xml.sax.saxutils import unescape
    command = unescape(command.strip())
    if command.lower().startswith(("execute:", "script:")):
        path = command.split(":", 1)[1].strip().strip('"')
        return "execute:" + os.path.normcase(os.path.normpath(path.replace("\\", os.sep)))
    return command


def scope(room: str) -> str:
    token = str(room or "").strip().casefold()
    return "" if token in ("global", "all", "*") else token


def read_bindings(path: str | None = None) -> list[dict]:
    """All bindings, as dicts: id, room, code, ctrl, alt, shift.

    Delegates to the catalog's lenient reader: 3DCoat writes un-escaped ``&``
    characters into this file, so a strict XML parser would throw the whole
    document away (which for us means losing every trigger-key lookup).
    """
    from coatmenu.core.catalog import iter_hotkey_blocks

    try:
        return iter_hotkey_blocks(path)
    except Exception as exc:
        log(f"hotkeys: cannot read {path or 'hotkeys file'}: {exc}")
        return []


@lru_cache(maxsize=1)
def _trigger_rows(stamp: tuple) -> tuple:
    """Parse once per hotkey file revision. Key state is still polled live."""
    return tuple((binding_id(row["id"]), row["code"], scope(row["room"]))
                 for row in read_bindings(stamp[0]))


def clear_cache() -> None:
    _trigger_rows.cache_clear()


def find_trigger_vk(candidates: list[str], path: str | None = None) -> int:
    """Virtual key currently used to launch us, or 0 if we cannot tell.

    ``candidates``: hotkey ids to match, plus optionally ``execute:<script>``.
    Preference order: bound *and currently held* > bound > nothing.
    """
    wanted = {binding_id(c) for c in candidates if c}
    from coatmenu.core.catalog import hotkeys_path
    stamp = paths.file_stamp(path or hotkeys_path())
    bound, fallback = [], []
    active = None
    for cid, code, room in _trigger_rows(stamp):
        if cid not in wanted:
            continue
        if room:
            if active is None:
                active = rooms.aliases()
            if active and room not in active:
                continue
        vk = code_to_vk(code)
        if vk:
            (bound if room else fallback).append(vk)
    bound.extend(fallback)

    if not bound:
        return 0

    from coatmenu.ui.popup import is_key_down

    for vk in bound:
        if is_key_down(vk):
            return vk
    return bound[0]
