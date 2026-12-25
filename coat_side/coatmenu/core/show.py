"""
CoatMenu - entry points used by the menu items and the editor's preview.

Two shapes:

* ``show_main_menu`` - the index: one row per configured list, each row a
  submenu, so hovering it opens that list.
* ``show_list`` - one list, flat - what each generated launcher script calls.
"""
from __future__ import annotations

import os

from coatmenu.core import menus, paths, rooms
from coatmenu.core.config import MenuConfig
from coatmenu.core.hotkeys import find_trigger_vk
from coatmenu.core.menus_registry import (MAIN_MENU_ID, MAIN_MENU_LABEL, find_menu,
                                          menu_entries, menu_ids)
from coatmenu.core.log import log
from coatmenu.core.menu_model import MenuItem, header, separator, submenu
from coatmenu.ui import popup, strings

# Main entry id/label (kept as module constants for callers and tests).
MENU_HOTKEY_ID = MAIN_MENU_ID
MENU_LABEL = MAIN_MENU_LABEL


def apply_labels() -> None:
    """Give our menu items readable labels.

    3DCoat shows the raw id unless the id has a translation entry, so this is
    (re)applied at startup, when the main menu is built and on every invocation.
    """
    try:
        import coat  # type: ignore
    except Exception:
        return
    config = menus.get_config()
    strings.refresh()
    for menu_id, label, _script in menu_entries(
        config, paths.extension_root(), paths.entry_scripts_dir()
    ):
        try:
            coat.ui.addTranslation(menu_id, strings.tr(label))
        except Exception as exc:
            log(f"addTranslation({menu_id}) failed: {exc}")


def _config() -> MenuConfig:
    # ensure_config also regenerates launchers + menu XML if the config changed
    # on disk (e.g. the file was copied in by hand).
    return menus.popup_config()


def show_main_menu(script_path: str = "") -> None:
    """Show the list index at the cursor."""
    try:
        config = _config()
        strings.refresh()
        rows: list[MenuItem] = []
        for menu in config.menus:
            item = submenu(menu.name, list_rows(menu))
            item.expand = "pie" if menu.mode == "pie" else "panel"
            rows.append(item)
        if not rows:
            log("show_main_menu: no menus configured")
            return
        # The editor is one row away, so the flow is: open menu, tweak, save.
        rows.append(separator())
        rows.append(
            MenuItem(
                label=strings.tr("Edit menus\u2026"),
                kind="script",
                path=os.path.join(paths.extension_root(), "actions", "CoatMenu_Editor.py"),
            )
        )
        candidates = [MAIN_MENU_ID]
        if script_path:
            candidates.append("execute:" + script_path)
        vk = find_trigger_vk(candidates)
        log(f"show_main_menu: {len(rows)} list(s), trigger_vk={vk}")
        popup.show_menu(rows, trigger_vk=vk, title="CoatMenu")
    except Exception:
        log("show_main_menu failed", exc=True)


def list_rows(target) -> list[MenuItem]:
    """Rows to draw for one configured list.

    An empty list would open an invisible panel and look like a bug, so it gets a
    single dim hint row instead.
    """
    items = list(target.items)
    if not items:
        strings.refresh()
        items = [header(strings.tr("this menu is empty - use Edit menus to fill it"))]
    return items


def show_list(key: str, script_path: str = "") -> None:
    """Show one configured list flat (called by its generated launcher)."""
    try:
        config = _config()
        target = find_menu(config, key)
        if target is None:
            log(f"show_list: unknown list {key!r} - showing the index instead")
            show_main_menu(script_path)
            return
        # The id 3DCoat knows it by - the same one its launcher file is named after.
        candidates = [menu_id for menu_id, lst in menu_ids(config) if lst is target]
        if script_path:
            candidates.append("execute:" + script_path)
        vk = find_trigger_vk(candidates)
        target = rooms.route(config, target)
        items = list_rows(target)
        # The generated launcher already logs each call. Keep extra detail opt-in.
        if os.environ.get("COATMENU_DEBUG") == "1":
            log(f"show_list: {target.name} ({len(items)} rows), trigger_vk={vk}")
        popup.show_menu(items, trigger_vk=vk, title=target.name, mode=target.mode)
    except Exception:
        log("show_list failed", exc=True)


def hide_menu() -> None:
    popup.hide_menu()
