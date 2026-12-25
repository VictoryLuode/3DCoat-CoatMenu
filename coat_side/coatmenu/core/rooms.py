"""Read-only room lookup and single-hop routing. Never changes host hotkeys."""
from __future__ import annotations

from coatmenu.core.config import Menu, MenuConfig


def current() -> str:
    try:
        import coat
        return str(coat.ui.currentRoom() or "").strip()
    except Exception:
        return ""


def choices() -> dict[str, str]:
    """Stable room id -> display name. Older versions can expose only a name."""
    rooms = {}
    try:
        import coat
        for index in range(coat.ui.roomsCount()):
            name = str(coat.ui.roomName(index) or "").strip()
            try:
                key = str(coat.ui.roomID(index) or "").strip() or name
            except Exception:
                key = name
            if key:
                rooms[key] = name or key
    except Exception:
        pass
    active = current()
    if active and active not in rooms.values():
        rooms.setdefault(active, active)
    return rooms


def aliases(room: str | None = None) -> set[str]:
    name = current() if room is None else room
    if not name:
        return set()
    keys = {name.casefold()}
    for key, label in choices().items():
        if keys.intersection((key.casefold(), label.casefold())):
            keys.update((label.casefold(), key.casefold()))
    return keys


def route(config: MenuConfig, source: Menu, room: str | None = None) -> Menu:
    if source.rooms:
        keys = aliases(room)
        for key, name in source.rooms.items():
            if key.casefold() in keys:
                return config.by_name(name) or source
    return source
