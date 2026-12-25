"""Validate and stage menu transfers without touching either input or the disk."""
from __future__ import annotations

from copy import deepcopy
from difflib import unified_diff
import json

from coatmenu.core.config import Menu, MenuConfig, preset_family


def read(path: str) -> MenuConfig:
    candidate, _ = MenuConfig.read_saved(path)
    candidate.validate()
    return candidate


def conflict(document: MenuConfig, candidate: Menu) -> Menu | None:
    named = document.by_name(candidate.name)
    if named is not None or not candidate.preset:
        return named
    family = preset_family(candidate.preset)
    return next((menu for menu in document.menus if preset_family(menu.preset) == family), None)


def merge(document: MenuConfig, imported: MenuConfig, actions: list[str]) -> MenuConfig:
    """Actions are by input index. Replacement retains the local launcher's identity."""
    document.validate()
    imported.validate()
    if len(actions) != len(imported.menus):
        raise ValueError("The import selection changed")
    result = deepcopy(document)
    names = {}
    staged = []
    replaced = set()
    for source, action in zip(imported.menus, actions):
        original = conflict(document, source)
        if action == "skip":
            if original:
                names[source.name] = original.name
            continue
        menu = deepcopy(source)
        menu.launcher = ""
        if action == "replace" and original:
            if original.name in replaced:
                raise ValueError(f"Two replacements for {original.name}")
            replaced.add(original.name)
            target = result.by_name(original.name)
            menu.name = target.name
            menu.preset = target.preset
            menu.launcher = target.launcher
            result.menus[result.menus.index(target)] = menu
        elif action == "copy":
            menu.name = result.unique_name(menu.name)
            menu.preset = ""
            result.menus.append(menu)
        elif action == "add" and not conflict(result, menu):
            result.menus.append(menu)
        else:
            raise ValueError(f"Choose copy, skip or replace for {source.name}")
        names[source.name] = menu.name
        staged.append(menu)

    # Only remap routes carried by imported menus. A missing destination falls
    # back to the source menu at run time, also for a single-menu export.
    for menu in staged:
        menu.rooms = {key: names.get(name, name) for key, name in menu.rooms.items()}
        if menu.preset:
            result.forget_removed(menu.preset)
            result.forget_removed(menu.name)
    result.validate()
    return result


def difference(before: MenuConfig, after: MenuConfig) -> str:
    def lines(config):
        return json.dumps(config.to_json(), indent=2, ensure_ascii=False).splitlines()
    return "\n".join(unified_diff(lines(before), lines(after), "Current", "Draft", lineterm=""))
