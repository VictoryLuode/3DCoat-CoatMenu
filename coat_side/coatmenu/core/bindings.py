"""
CoatMenu - which key each list is bound to.

3DCoat owns the binding UI (Preferences > Hotkeys) and CoatMenu never writes that
file - it is far too easy to corrupt. What we *can* do is read it back and report
what we see, which is how "this list has no key" or "two lists fight over one
key" gets noticed before it turns into a mystery.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field

from coatmenu.core import menus_registry, paths, rooms
from coatmenu.core.config import MenuConfig
from coatmenu.core.hotkeys import binding_id, code_to_vk, read_bindings, scope

# Names for the codes 3DCoat writes that are not a single character.
_PRETTY = {
    "BACK": "Backspace",
    "TAB": "Tab",
    "ENTER": "Enter",
    "ESC": "Esc",
    "SPACE": "Space",
    "INS": "Insert",
    "DELETE": "Delete",
    "UP": "Up",
    "DOWN": "Down",
    "LEFT": "Left",
    "RIGHT": "Right",
    "HOME": "Home",
    "END": "End",
    "PGUP": "PageUp",
    "PGDN": "PageDown",
}


def key_label(code: str) -> str:
    """Human name for one ``<Code>`` value ("" when it is unbound)."""
    raw = (code or "").strip()
    upper = raw.upper()
    if not raw or upper in ("KEY_00", "KEY_"):
        return ""
    if upper in _PRETTY:
        return _PRETTY[upper]
    return upper


@dataclass
class Bindings:
    """What 3DCoat currently has bound to our menu ids."""

    keys: dict[str, str] = field(default_factory=dict)   # list name -> "Ctrl+Q"
    conflicts: list[str] = field(default_factory=list)   # human-readable notes

    details: dict[str, list[str]] = field(default_factory=dict)
    legacy: list[str] = field(default_factory=list)

    def for_menu(self, name: str) -> str:
        return self.keys.get(name, "")


def describe(config: MenuConfig, path: str | None = None) -> Bindings:
    """Read the hotkey file once, then work out both the keys and the clashes."""
    result = Bindings()
    active = rooms.aliases()
    room_ids = {scope(label): scope(key) for key, label in rooms.choices().items()}
    wanted = {}
    for mid, _label, script in menus_registry.menu_entries(
            config, paths.extension_root(), paths.entry_scripts_dir(), include="menus"):
        name = menus_registry.find_menu(config, mid).name
        wanted[mid] = name
        wanted[binding_id("execute:" + script)] = name
    combos = defaultdict(list)
    priority = {}
    for entry in read_bindings(path):
        cid = binding_id(entry["id"])
        name = wanted.get(cid)
        label = key_label(entry["code"])
        if not label:
            continue
        modifiers = [pretty for key, pretty in (("ctrl", "Ctrl"), ("alt", "Alt"),
                                                ("shift", "Shift")) if entry.get(key)]
        combo = "+".join(modifiers + [label])
        room = scope(entry["room"])
        where = entry["room"] if room else "Global"
        if name is None:
            if cid.startswith("CoatMenu_") and cid not in (
                    menus_registry.MAIN_MENU_ID, menus_registry.EDITOR_MENU_ID,
                    menus_registry.DOCTOR_MENU_ID):
                result.legacy.append(f"{cid} · {where} · {combo}")
            continue
        rank = 0 if room in active else 1 if not room else 2
        source = "script" if cid.startswith("execute:") else "menu"
        note = f"{where} · {combo} ({source})"
        if rank == 0:
            note = "• " + note
        result.details.setdefault(name, []).append(note)
        if rank < priority.get(name, 3):
            priority[name] = rank
            result.keys[name] = combo if rank < 2 or not active else f"{combo} ({where})"
        vk = code_to_vk(entry["code"])
        if not vk:
            continue
        group = combos[(vk, *modifiers)]
        room = room_ids.get(room, room)
        for previous, other_room in group:
            if name == previous or (room and other_room and room != other_room):
                continue
            conflict = f"{combo} · {room or other_room or 'Global'} · {previous} / {name}"
            if conflict not in result.conflicts:
                result.conflicts.append(conflict)
        group.append((name, room))
    return result
