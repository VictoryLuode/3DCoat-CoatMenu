"""
CoatMenu - list configuration.

The JSON shape is deliberately the same one Krita MenuBelt uses, so a list can
be moved between the two add-ons:

```json
{
  "version": 1,
  "menus": [
    {
      "name": "Sculpt",
      "items": [
        "Resample",
        { "id": "VIEW_WIREFRAME", "label": "Wireframe" },
        { "script": "C:/.../speedup.py", "label": "Speed up" },
        { "name": "Booleans", "items": ["SubtractVolume"] },
        { "header": "Shading" },
        { "separator": true }
      ]
    }
  ]
}
```

Item forms (identical to MenuBelt): a bare string is a command id; a dict with
``id`` is a command with optional renamed label; ``script`` is a python file;
``name`` + ``items`` is a submenu; ``separator``/``header`` are decoration.

Missing file -> a starter config holding the lists we ship, each one built against
the 3DCoat that is running so a first run already has entries that work.
"""
from __future__ import annotations

import json
import os
import re
import time
import unicodedata
import zlib
from dataclasses import dataclass, field
from pathlib import Path

from coatmenu.core import storage
from coatmenu.core.menu_model import (
    EXPAND_AUTO,
    EXPAND_MODES,
    POSITION_AUTO,
    POSITION_MODES,
    MenuItem,
    header as header_item,
    separator as separator_item,
    submenu as submenu_item,
)

CONFIG_VERSION = 1
MAX_LISTS = 40
MAX_ITEMS_PER_LIST = 200


def slugify(name: str) -> str:
    """ASCII slug used for hotkey ids and generated entry scripts.

    A pure function of the name, so a list keeps its slug - and the hotkey bound
    to it - from one session to the next.

    A name that is not ASCII cannot be carried by the slug on its own. Every such
    name used to come back as ``menu``, which meant two Chinese (or Japanese, or
    Russian) lists shared one launcher file and one hotkey id, and the second one
    was unreachable. Those get a short hash of the name appended instead, so two
    different names only collide if the hashes do. ASCII names are untouched -
    the same slugs as before, so existing bindings and script names do not move.
    """
    original = str(name or "")
    text = unicodedata.normalize("NFKD", original).encode("ascii", "ignore").decode()
    text = re.sub(r"[^A-Za-z0-9]+", "_", text).strip("_")
    if any(ord(char) > 127 for char in original):
        digest = f"{zlib.crc32(original.encode('utf-8')) % 0x10000:04x}"
        return f"{text}_{digest}" if text else f"menu_{digest}"
    return text or "menu"


@dataclass
class Menu:
    """One menu - a named set of rows.

    ``mode`` is how it opens: ``list`` (rows) or ``pie`` (radial).
    """

    name: str
    items: list[MenuItem] = field(default_factory=list)
    mode: str = "list"
    preset: str = ""
    launcher: str = ""  # reserved suffix for a collision, assigned by menus_registry
    rooms: dict[str, str] = field(default_factory=dict)
    extra: dict = field(default_factory=dict, repr=False)

    @property
    def slug(self) -> str:
        return slugify(self.name)

    @property
    def hotkey_id(self) -> str:
        """Id registered in 3DCoat's menu (bindable in Preferences > Hotkeys).

        The plain form, for a name that does not collide. The id a menu is
        *actually* known by - and the one the launcher file is named after - comes
        from ``menus_registry.menu_ids()``, which makes two names that slugify
        alike distinct; use that when resolving a menu from a key or an id.
        """
        return f"CoatMenu_{self.slug}"


def item_from_json(raw) -> MenuItem | None:
    """Build a :class:`MenuItem` from one JSON entry (never raises)."""
    item = _item_body_from_json(raw)
    if item is not None and isinstance(raw, dict):
        item.extra = {k: v for k, v in raw.items() if k not in (
            "id", "label", "script", "cmds", "name", "items", "separator",
            "header", "expand", "position", "where")}
        mode = str(raw.get("expand") or "").strip().lower()
        if mode in EXPAND_MODES:
            item.expand = mode
        spot = str(raw.get("position") or raw.get("where") or "").strip().lower()
        if spot in POSITION_MODES:
            item.position = spot
    return item


def _item_body_from_json(raw) -> MenuItem | None:
    if isinstance(raw, str):
        return MenuItem(label=raw, kind="command", cid=raw) if raw else None

    if not isinstance(raw, dict):
        return None

    if raw.get("separator"):
        return separator_item()

    if "header" in raw:
        text = str(raw.get("header") or "").strip()
        return header_item(text) if text else None

    if "name" in raw:
        children = [i for i in (item_from_json(c) for c in raw.get("items") or []) if i]
        label = str(raw.get("name") or "").strip()
        if not label:
            return None
        return submenu_item(label, children)

    if "preset" in raw:
        # Tool presets are no longer supported: the documented activation API does
        # not exist on this build, so a preset row could never work. Skip it rather
        # than let the loader turn it into a $command that cannot resolve.
        return None

    if "script" in raw:
        path = str(raw.get("script") or "").strip()
        if not path:
            return None
        label = str(raw.get("label") or os.path.basename(path) or path).strip()
        return MenuItem(label=label, kind="script", path=path, cid=path)

    if "cmds" in raw:
        # Multi-step action: a list of command ids fired in order.
        cmds = [str(c).strip() for c in raw.get("cmds") or [] if str(c).strip()]
        if not cmds:
            return None
        label = str(raw.get("label") or cmds[-1]).strip()
        return MenuItem(label=label, kind="command", cid=cmds[0], cmds=cmds)

    if "id" in raw:
        cid = str(raw.get("id") or "").strip()
        if not cid:
            return None
        return MenuItem(label=str(raw.get("label") or cid).strip(), kind="command", cid=cid)

    return None


def item_to_json(item: MenuItem):
    """Serialise one entry back to the compact shared form."""
    body = _item_body(item)
    # Only mention how it unfolds / where it sits when that is not the default -
    # the config stays as short as it was.
    if item.extra or item.expand != EXPAND_AUTO or item.position != POSITION_AUTO:
        body = {**item.extra, **(body if isinstance(body, dict) else {"id": body})}
        if item.expand != EXPAND_AUTO:
            body["expand"] = item.expand
        if item.position != POSITION_AUTO:
            body["position"] = item.position
    return body


def _item_body(item: MenuItem):
    """The entry's own shape, without the global key."""
    if item.kind == "separator":
        return {"separator": True}
    if item.kind == "header":
        return {"header": item.label}
    if item.kind in ("submenu",) or item.children:
        return {"name": item.label, "items": [item_to_json(c) for c in item.children]}
    if item.kind == "script":
        return {"script": item.path or item.cid, "label": item.label}
    if item.kind == "preset":
        return {"preset": item.cid, "label": item.label}
    if item.cmds:
        return {"cmds": list(item.cmds), "label": item.label}
    cid = item.cid or item.label
    if item.label and item.label != cid:
        return {"id": cid, "label": item.label}
    return cid


def preset_family(marker: str) -> str:
    """``prims/2`` -> ``prims``: which preset a marker belongs to, version aside."""
    return str(marker or "").split("/")[0].strip().lower()


def _unique_keys(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError(f"Duplicate field {key!r}. Resolve the two values before loading.")
        obj[key] = value
    return obj


def _invalid_number(token):
    raise ValueError(f"Invalid JSON number {token}")


def decode_document(raw: bytes):
    return json.loads(raw.decode("utf-8-sig"), object_pairs_hook=_unique_keys,
                      parse_constant=_invalid_number)


def raw_menu_list(data) -> list:
    """Accept legacy bare arrays and the pre-rename 'lists' key, never invent data."""
    if isinstance(data, dict):
        if "menus" in data and "lists" in data:
            raise ValueError("Ambiguous document containing both menus and lists")
        data = data.get("menus", data.get("lists"))
    if not isinstance(data, list):
        raise ValueError("Expected an array of menus")
    return data


def _check_shape(rows, where: str) -> None:
    if not isinstance(rows, list):
        raise ValueError(f"{where}: expected a list of rows")
    for index, row in enumerate(rows):
        if not isinstance(row, dict):
            continue
        at = f"{where}/{index + 1}"
        forms = [key for key in ("name", "header", "id", "script", "cmds") if key in row]
        if len(forms) + bool(row.get("separator")) > 1 or ("items" in row and "name" not in row):
            raise ValueError(f"{at}: ambiguous row type")
        for key in ("label", "name", "header", "id", "script", "position", "where", "expand"):
            if key in row and not isinstance(row[key], str):
                raise ValueError(f"{at}: expected text for {key}")
        if "name" in row:
            _check_shape(row.get("items", []), f"{where}/{index + 1}")
        if "cmds" in row and (not isinstance(row["cmds"], list) or
                              not all(isinstance(c, str) and c.strip() for c in row["cmds"])):
            raise ValueError(f"{where}/{index + 1}: expected a list of commands")


def _validate_rows(rows, where: str) -> None:
    if len(rows) > MAX_ITEMS_PER_LIST:
        raise ValueError(f"{where}: {len(rows)} rows, maximum {MAX_ITEMS_PER_LIST} per level")
    for i, item in enumerate(rows):
        if item.children:
            _validate_rows(item.children, f"{where}/{item.label or i + 1}")


def _clean_items(items: list[MenuItem], depth: int = 0) -> list[MenuItem]:
    out: list[MenuItem] = []
    for item in items:
        if item.children:
            item.children = _clean_items(item.children, depth + 1)
        out.append(item)
        if len(out) >= MAX_ITEMS_PER_LIST:
            break
    return out


def _rows_issue(raw_items, items: list[MenuItem], where: str) -> str:
    """Explain why an incomplete document must stay read-only."""
    if len(raw_items) > MAX_ITEMS_PER_LIST:
        return f"{where}: {len(raw_items)} rows, maximum {MAX_ITEMS_PER_LIST} per level"
    if len(raw_items) != len(items):
        invalid = next((i for i, raw in enumerate(raw_items, 1) if item_from_json(raw) is None), 1)
        return f"{where}/{invalid}: unsupported or empty row"
    for index, (raw, item) in enumerate(zip(raw_items, items), 1):
        if isinstance(raw, dict) and "name" in raw:
            issue = _rows_issue(raw.get("items", []), item.children, f"{where}/{index} {item.label}")
            if issue:
                return issue
    return ""


# ---------------------------------------------------------------------------
# config
# ---------------------------------------------------------------------------


@dataclass
class MenuConfig:
    """The whole user configuration."""

    menus: list[Menu] = field(default_factory=list)
    # Presets the user deleted on purpose. Without this, the next install would put
    # a deleted built-in menu straight back: a list it cannot find counts as
    # "missing", and missing is what it adds. Remembered per *family*
    # (``prims``), so renaming the menu does not defeat it.
    removed_presets: list[str] = field(default_factory=list)
    dropped_entries: bool = field(default=False, repr=False, compare=False)

    extra: dict = field(default_factory=dict, repr=False)
    load_issue: str = field(default="", repr=False, compare=False)

    def remember_removed(self, family: str) -> None:
        """Note that a shipped preset was deleted, so it is not added back."""
        family = preset_family(family)
        if family and family not in self.removed_presets:
            self.removed_presets.append(family)

    def forget_removed(self, family: str) -> None:
        """Stop holding a deletion against a preset (he wants it back)."""
        family = preset_family(family)
        if family in self.removed_presets:
            self.removed_presets.remove(family)

    # -- lookup ----------------------------------------------------------

    def find(self, key: str | Menu) -> Menu | None:
        """Editor operations use object identity or exact names before aliases."""
        if isinstance(key, Menu):
            return next((m for m in self.menus if m is key), None)
        from coatmenu.core.menus_registry import find_menu
        return find_menu(self, key, prefer_name=True)

    def by_name(self, name: str) -> Menu | None:
        return next((m for m in self.menus if m.name.casefold() == name.casefold()), None)

    def validate(self) -> None:
        if self.dropped_entries:
            raise ValueError("Loading truncated or discarded menus or rows. " +
                             (self.load_issue or "Recover the original file."))
        if len(self.menus) > MAX_LISTS:
            raise ValueError(f"Maximum {MAX_LISTS} menus. Export or split the selection first.")
        seen = set()
        for menu in self.menus:
            if not menu.name.strip() or menu.name.casefold() in seen:
                raise ValueError(f"Missing or duplicate menu name: {menu.name!r}")
            seen.add(menu.name.casefold())
            _validate_rows(menu.items, menu.name)
        # Every edit must survive a save/reopen before it can replace a file.
        data = self.to_json()
        restored = self.from_json(data)
        if restored.dropped_entries or restored.to_json() != data:
            raise ValueError("This menu cannot be saved without losing data.")

    def unique_name(self, base: str) -> str:
        """A menu name not yet used (appends 2, 3, ...)."""
        existing = {lst.name.casefold() for lst in self.menus}
        if base.casefold() not in existing:
            return base
        index = 2
        while f"{base} {index}".casefold() in existing:
            index += 1
        return f"{base} {index}"

    # -- io --------------------------------------------------------------

    @classmethod
    def from_json(cls, data) -> "MenuConfig":
        menus: list[Menu] = []
        raw_menus = raw_menu_list(data)
        issue = (f"{len(raw_menus)} menus, maximum {MAX_LISTS}" if len(raw_menus) > MAX_LISTS else "")
        seen = set()
        extra = {}
        if isinstance(data, dict):
            extra = {k: v for k, v in data.items() if k not in ("version", "menus", "lists", "removed")}
            if not isinstance(data.get("removed", []), list) or not all(
                    isinstance(entry, str) for entry in data.get("removed", [])):
                raise ValueError("Expected an array of removed menu families")
        for number, raw in enumerate(raw_menus, 1):
            if not isinstance(raw, dict):
                issue = issue or f"Menu {number}: expected a menu object"
                continue
            for key in ("name", "mode", "preset", "launcher"):
                if key in raw and not isinstance(raw[key], str):
                    raise ValueError(f"Menu {number}: expected text for {key}")
            name = raw.get("name", "").strip()
            if not name:
                issue = issue or f"Menu {number}: missing name"
                continue
            if name.casefold() in seen:
                issue = issue or f"Menu {number}: duplicate name {name!r}"
            seen.add(name.casefold())
            raw_items = raw.get("items", [])
            _check_shape(raw_items, name)
            routes = raw.get("rooms", {})
            if not isinstance(routes, dict) or not all(
                    isinstance(k, str) and isinstance(v, str) for k, v in routes.items()):
                raise ValueError(f"{name}: invalid room assignments")
            items = _clean_items([i for i in (item_from_json(r) for r in raw_items) if i])
            issue = issue or _rows_issue(raw_items, items, name)
            menus.append(Menu(name=name, items=items, mode=str(raw.get("mode") or "list"),
                              preset=str(raw.get("preset") or ""),
                              launcher=str(raw.get("launcher") or ""), rooms=dict(routes),
                              extra={k: v for k, v in raw.items() if k not in (
                                  "name", "items", "mode", "preset", "rooms", "launcher")}))
            if len(menus) >= MAX_LISTS:
                break
        removed: list[str] = []
        if isinstance(data, dict):
            for entry in data.get("removed") or []:
                family = preset_family(entry)
                if family and family not in removed:
                    removed.append(family)
        cfg = cls(menus=menus, removed_presets=removed, dropped_entries=bool(issue),
                  extra=extra, load_issue=issue)
        from coatmenu.core.menus_registry import menu_ids
        menu_ids(cfg)  # remember the existing collision order before an editor move
        return cfg

    def to_json(self) -> dict:
        from coatmenu.core.menus_registry import menu_ids
        menu_ids(self)
        out: list[dict] = []
        for lst in self.menus:
            data = {
                **lst.extra,
                "name": lst.name,
                "mode": lst.mode,
                "items": [item_to_json(i) for i in lst.items],
            }
            if lst.preset:
                # A family marker protects a renamed user menu from reinstallation.
                data["preset"] = lst.preset
            if lst.launcher:
                data["launcher"] = lst.launcher
            if lst.rooms:
                data["rooms"] = dict(lst.rooms)
            out.append(data)
        payload: dict = {
            **self.extra,
            "version": CONFIG_VERSION,
            "menus": out,
        }
        if self.removed_presets:
            # Only written when there is something to remember: a deleted built-in
            # menu must not come back on the next update.
            payload["removed"] = list(self.removed_presets)
        return payload

    @classmethod
    def read_saved(cls, path: str) -> tuple["MenuConfig", str]:
        """The revision and the editor state always refer to the same bytes."""
        raw = Path(path).read_bytes()
        return cls.from_json(decode_document(raw)), storage.digest(raw)

    @classmethod
    def load(cls, path: str) -> "MenuConfig":
        """Only a genuinely missing file may fall back to first-run defaults."""
        try:
            return cls.read_saved(path)[0]
        except FileNotFoundError:
            if unreadable_copies(path):
                raise ValueError("Restore the quarantined menus.json before loading")
            return starter_config()

    def save(self, path: str, *, expected=storage.ANY_REVISION, backup=False) -> str:
        if expected is storage.ANY_REVISION:
            expected = storage.revision(path)
        storage.check_revision(path, expected)
        self.validate()
        if os.path.isfile(path):
            if not config_readable(path):
                raise ValueError("Cannot save menus.json: existing file is unreadable")
            if self.load(path).dropped_entries:
                raise ValueError("Cannot save menus.json: existing file has truncated or discarded menus or rows")
        elif unreadable_copies(path):
            raise ValueError("Restore the quarantined menus.json before saving")
        data = storage.json_bytes(self.to_json())
        if backup and os.path.isfile(path):
            with open(path, "rb") as stream:
                if stream.read() != data:
                    storage.backup(path)
        storage.atomic_write(path, data, expected)
        return storage.digest(data)

    # -- editing helpers (used by the editor and the tests) ---------------

    def add_menu(self, name: str) -> Menu:
        if len(self.menus) >= MAX_LISTS:
            raise ValueError(f"Maximum {MAX_LISTS} menus")
        lst = Menu(name=self.unique_name(name or "New menu"))
        self.menus.append(lst)
        return lst

    def remove_menu(self, name: str) -> bool:
        target = self.find(name)
        if target is None or len(self.menus) <= 1:
            return False
        self.menus.pop(next(i for i, menu in enumerate(self.menus) if menu is target))
        for other in self.menus:
            other.rooms = {room: name for room, name in other.rooms.items() if name.casefold() != target.name.casefold()}
        # A menu we shipped, deleted on purpose: without remembering that, the next
        # install sees a missing list and adds it straight back. The marker is the
        # better key (it survives a rename); a menu of his own copy of a shipped
        # list has no marker, and then the name is what we have.
        self.remember_removed(target.preset or target.name)
        return True

    def set_mode(self, key: str, mode: str) -> bool:
        """Pick how a list renders: ``list`` (rows) or ``pie`` (radial)."""
        target = self.find(key)
        if target is None:
            return False
        target.mode = "pie" if str(mode).lower() == "pie" else "list"
        return True

    def rename_menu(self, old: str, new: str) -> Menu | None:
        target = self.find(old)
        new_name = (new or "").strip()
        if target is None or not new_name:
            return None
        if new_name != target.name:
            previous = target.name
            target.name = new_name if previous.casefold() == new_name.casefold() else self.unique_name(new_name)
            target.launcher = ""
            for other in self.menus:
                other.rooms = {room: target.name if name.casefold() == previous.casefold() else name
                               for room, name in other.rooms.items()}
        return target

    def move_menu(self, name: str, delta: int) -> bool:
        target = self.find(name)
        if target is None:
            return False
        from coatmenu.core.menus_registry import menu_ids
        menu_ids(self)
        index = next(i for i, menu in enumerate(self.menus) if menu is target)
        new_index = max(0, min(len(self.menus) - 1, index + delta))
        if new_index == index:
            return False
        self.menus.insert(new_index, self.menus.pop(index))
        return True


# ---------------------------------------------------------------------------
# starter config
# ---------------------------------------------------------------------------


def starter_config(documents: str | None = None) -> MenuConfig:
    """First-run config: the lists we ship, built for this build of 3DCoat.

    Each list is built against the 3DCoat that is running (``presets.default_lists``),
    so a first run starts with rows that work rather than with an empty editor.

    When not one of them can find a command this build defines - no program folder
    to read, or a 3DCoat whose ids we do not know - the config says so instead of
    filling up with rows that would do nothing.

    *documents* is accepted for backwards compatibility: the lists no longer come
    from the user's ``CustomMenu`` folder.
    """
    from coatmenu.core import presets

    menus = presets.default_lists()
    return MenuConfig(menus=menus if all(map(presets.available, menus)) else [])


# ---------------------------------------------------------------------------
# a config we cannot read
# ---------------------------------------------------------------------------

# Suffix for a config we could not parse and moved aside instead of replacing.
# The installer uses the same one, so both paths leave the same mark.
UNREADABLE_TAG = ".unreadable-"


def config_readable(path: str) -> bool:
    """Check both JSON syntax and the structure required for loading menus."""
    try:
        MenuConfig.read_saved(path)
    except FileNotFoundError:
        return True
    except (ValueError, RecursionError):
        return False
    return True


def quarantine_unreadable(path: str, stamp: str | None = None) -> str:
    """Move a config we cannot parse aside; returns its new path ("" if none).

    Writing a starter over his file would be data loss on a file that is usually
    repairable by hand, so the panel does not take that route: the unreadable file
    is *renamed*. Loading and saving stay blocked until a valid menus.json is
    restored, so the original bytes remain available for recovery.
    """
    if not os.path.isfile(path) or config_readable(path):
        return ""
    base = f"{path}{UNREADABLE_TAG}{stamp or time.strftime('%Y%m%d-%H%M%S')}"
    target = base
    index = 0
    while os.path.lexists(target):
        index += 1
        target = f"{base}-{index}"
    try:
        os.replace(path, target)
    except OSError:
        return ""
    return target


def unreadable_copies(config_path: str) -> list[str]:
    """Configs moved aside next to ``config_path`` (oldest first) - for the doctor."""
    folder, name = os.path.split(config_path)
    prefix = f"{name}{UNREADABLE_TAG}"
    try:
        names = os.listdir(folder)
    except OSError:
        return []
    return sorted(os.path.join(folder, n) for n in names if n.startswith(prefix))
