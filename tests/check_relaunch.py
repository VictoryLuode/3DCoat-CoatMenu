"""Child process for the installed-copy test, with a fresh host and Python state."""
from __future__ import annotations

import os
from pathlib import Path
import runpy
import sys
import types

from fake_coat import install_fake_coat


def main():
    profile = Path(sys.argv[1])
    if not (profile / ".coatmenu-test-profile").is_file():
        raise ValueError("Use the isolated profile from test_installed_copy.py")
    ext = profile / "UserPrefs/Scripts/cExtensions/CoatMenu"
    keys = profile / "UserPrefs/Preferences/Options_Hotkeys.xml"
    menus = ext / "data/menus.json"
    original = keys.read_bytes(), menus.read_bytes()
    for key in ("COATMENU_DATA_ROOT", "COATMENU_EXTENSION_DIR", "COATMENU_DATA_DIR"):
        os.environ.pop(key, None)
    fake = install_fake_coat(str(profile.parent), str(ext))
    api = types.ModuleType("cPy")
    api.cCore = types.ModuleType("cPy.cCore")
    api.cCore.cExtension = type("Extension", (), {})
    sys.modules["cPy"] = api
    sys.modules["cPy.cCore"] = api.cCore
    module = runpy.run_path(str(ext / "CoatMenu.py"))
    module["_extension"].onStartup()

    from coatmenu.core import bindings, paths
    from coatmenu.core.config import MenuConfig
    from coatmenu.core.menu_model import flatten
    from coatmenu.core.menus_registry import menu_ids
    from coatmenu.ui import popup

    assert Path(paths.config_path()) == menus
    active = MenuConfig.load(str(menus))
    assert [menu.name for menu in active.menus] == ["QuickTool", "Add", "Shade"]
    panel_keys = bindings.describe(active)
    for (command, menu), key in zip(menu_ids(active), "QAZ"):
        assert panel_keys.for_menu(menu.name) == key
        assert command in fake.menu_items
        launch = Path(fake.menu_items[command][1])
        assert launch.parent == ext / "actions/menus"
        runpy.run_path(str(launch))
        panel = popup.get_manager().popup
        assert panel.isVisible() and panel._title == menu.name
        assert panel._requested_mode == menu.mode and panel._trigger_vk == ord(key)
        first = next(item for item in flatten(menu.items) if item.clickable)
        fake.calls.clear()
        for _ in range(6):
            panel._handle_key(popup.VK_1)
            if not panel.isVisible():
                break
        expected = ["$" + cid.lstrip("$") for cid in first.cmds or [first.cid]]
        assert fake.commands_run() == expected, (menu.name, expected, fake.calls)
        assert not panel.isVisible() and not fake.scripts_run()
        module["_extension"].postprocess()
    assert original == (keys.read_bytes(), menus.read_bytes())
    print("All three installed launchers and bindings survived a fresh process")


if __name__ == "__main__":
    main()
