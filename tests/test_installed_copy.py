"""
Installed-copy test - the closest thing to "click the menu item" without 3DCoat.

Installs into a throwaway Documents tree, then imports the *installed* entry
scripts by path with:

* a fake ``coat`` module (there is no 3DCoat here),
* stubs already occupying the generic top-level names ``ui`` and ``core``,
  standing in for whatever other cExtension got there first,
* Qt in offscreen mode.

This is the check that would have caught the first release's silent failure: it
went looking for ``ui.popup`` and found another add-on's ``ui`` package instead.

Run:  QT_QPA_PLATFORM=offscreen python tests/test_installed_copy.py
"""
from __future__ import annotations

import os
import runpy
import subprocess
import sys
import tempfile
import types
import zipfile
from pathlib import Path
import xml.etree.ElementTree as ET

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
COAT_SIDE = os.path.join(ROOT, "coat_side")
INSTALL = os.path.join(ROOT, "install", "install.py")
sys.path.insert(0, HERE)
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

DOCS = tempfile.mkdtemp(prefix="coatmenu-installed-")
LOG = os.path.join(tempfile.mkdtemp(prefix="coatmenu-log-"), "CoatMenu.log")
os.environ["COATMENU_LOG_PATH"] = LOG

# Optional packaged-build check in an isolated second profile.
artifact = os.environ.get("COATMENU_TEST_ARTIFACT")
profile = Path(DOCS) / ("3DCoat2026" if artifact else "3DCoat")
from fake_coat import fake_definitions
fake_definitions(profile)
if artifact:
    (Path(DOCS) / "3DCoat" / "UserPrefs").mkdir(parents=True)
    for key in ("COATMENU_DATA_ROOT", "COATMENU_EXTENSION_DIR", "COATMENU_DATA_DIR"):
        os.environ.pop(key, None)
menu_dir = profile / "UserPrefs" / "CustomMenu" / "VoxelsCustom"
menu_dir.mkdir(parents=True)
(menu_dir / "Resample.command").write_text("Resample\n$Resample\nhint\n", encoding="utf-8")
scripts = profile / "UserPrefs" / "Scripts"
EXT = str(scripts / "cExtensions" / "CoatMenu")
if artifact:
    pack = artifact.endswith(".3dcpack")
    with zipfile.ZipFile(artifact) as archive:
        archive.extractall(profile if pack else DOCS)
    if not pack:
        INSTALL = str(Path(DOCS) / "CoatMenu" / "install" / "install.py")
if not artifact or not pack:
    subprocess.run([sys.executable, INSTALL, "--documents", str(profile) if artifact else DOCS],
                   check=True)

failures: list[str] = []


def check(condition: bool, label: str) -> None:
    print(f"  {'ok  ' if condition else 'FAIL'} {label}")
    if not condition:
        failures.append(label)


print("== install into a throwaway tree ==")
check(os.path.isfile(os.path.join(EXT, "actions", "CoatMenu_Show.py")), "entries installed")

# --- the environment 3DCoat would provide ----------------------------------
from fake_coat import install_fake_coat  # noqa: E402

FAKE = install_fake_coat(DOCS, EXT)

cPy = types.ModuleType("cPy")
cCore = types.ModuleType("cPy.cCore")


class Base:
    def __init__(self):
        pass


cCore.cExtension = Base
cPy.cCore = cCore
sys.modules["cPy"] = cPy
sys.modules["cPy.cCore"] = cCore

# Another add-on got there first - the exact shape of the original bug.
for name in ("ui", "core"):
    stub = types.ModuleType(name)
    stub.__path__ = []
    sys.modules.setdefault(name, stub)

# 3DCoat puts the extension folder on sys.path before running an action script.
if EXT not in sys.path:
    sys.path.insert(0, EXT)

from PySide6.QtWidgets import QApplication  # noqa: E402

print("== the extension module imports ==")
module = runpy.run_path(os.path.join(EXT, "CoatMenu.py"))
check("CoatMenuExtension" in module, "extension class defined in the installed copy")
check(isinstance(module.get("_extension"), Base), "extension instance registered")

module["_extension"].onStartup()
module["_extension"].preprocess()
module["_extension"].postprocess()
xml = scripts / "ExtraMenuItems" / "CoatMenu.xml"
commands = ET.parse(xml).findall(".//Command")
check(bool(commands) and all(c.text.startswith("script:") and
      Path(c.text[7:]).is_file() and Path(EXT) in Path(c.text[7:]).parents for c in commands),
      "registered XML points into this installed copy")
check(bool(FAKE.menu_items), "startup inserts menu entries")
if artifact:
    check(not (Path(DOCS) / "3DCoat" / "UserPrefs" / "Scripts").exists(),
          "no scripts written into the older profile")

print("== Edit menus is the first action, even without a pre-created QApplication ==")
check(QApplication.instance() is None, "cold start has no Qt application")
runpy.run_path(os.path.join(EXT, "actions", "CoatMenu_Editor.py"))
app = QApplication.instance()
check(isinstance(app, QApplication), "first action bootstrapped Qt")
from coatmenu.ui.editor import get_editor  # noqa: E402
check(get_editor().isVisible(), "editor visible before first popup")
get_editor().close_editor()
app.processEvents()

print("== clicking 'Show CoatMenu' runs the installed entry script ==")
try:
    runpy.run_path(os.path.join(EXT, "actions", "CoatMenu_Show.py"))
    show_error = None
except Exception as exc:  # noqa: BLE001
    show_error = exc
check(show_error is None, f"Show entry ran without raising ({show_error})")

from coatmenu.ui import popup  # noqa: E402

manager = popup.get_manager()
check(manager.is_visible(), "the overlay actually opened")
check(manager.popup is not None and len(manager.popup._rows) >= 2,
      f"overlay has rows ({manager.popup and len(manager.popup._rows)})")
popup.hide_menu()

print("== the overlay's rows come from the installed config ==")
# Which list to click is read from the config the install just wrote, so this keeps
# working when the shipped set changes - and still fails if a launcher is missing.
from coatmenu.core import config as config_mod  # noqa: E402
from coatmenu.core import menus_registry  # noqa: E402

_installed = config_mod.MenuConfig.load(os.path.join(EXT, "data", "menus.json"))
_first = _installed.menus[0].name
launcher = menus_registry.entry_script_path(os.path.join(EXT, "actions", "menus"), _first)
check(os.path.isfile(launcher), f"per-list launcher generated for '{_first}'")
try:
    runpy.run_path(launcher)
    list_error = None
except Exception as exc:  # noqa: BLE001
    list_error = exc
check(list_error is None, f"list launcher ran without raising ({list_error})")
check(manager.is_visible(), "the list overlay opened")
popup.hide_menu()

print("== clicking 'Edit lists' opens the editor ==")
try:
    runpy.run_path(os.path.join(EXT, "actions", "CoatMenu_Editor.py"))
    editor_error = None
except Exception as exc:  # noqa: BLE001
    editor_error = exc
check(editor_error is None, f"editor entry ran without raising ({editor_error})")
check(get_editor().isVisible(), "editor panel is visible")
get_editor().close_editor()

print("== a second click runs again (3DCoat caches imports) ==")
# 3DCoat runs a menu script as exec("import <module name>"), so the module stays
# in sys.modules unless it removes itself - the bug behind "it worked once".
import importlib  # noqa: E402

actions_dir = os.path.join(EXT, "actions")
if actions_dir not in sys.path:
    sys.path.insert(0, actions_dir)


def count_in_log(needle: str) -> int:
    with open(LOG, encoding="utf-8") as fh:
        return fh.read().count(needle)


sys.modules.pop("CoatMenu_Show", None)
before = count_in_log("menu item: show")
importlib.import_module("CoatMenu_Show")
app.processEvents()
check("CoatMenu_Show" not in sys.modules,
      "the entry un-registers itself, so the import cache cannot swallow the next click")
importlib.import_module("CoatMenu_Show")
app.processEvents()
after = count_in_log("menu item: show")
check(after == before + 2, f"two consecutive clicks both ran ({before} -> {after})")
popup.hide_menu()

print("== persisted hotkeys and every menu launcher in a new process ==")
keys = profile / "UserPrefs/Preferences/Options_Hotkeys.xml"
keys.parent.mkdir(parents=True, exist_ok=True)
(profile / ".coatmenu-test-profile").touch()
keys.write_text("".join(
    f"<OneHotKey><ID>{mid}</ID><Code>{key}</Code></OneHotKey>"
    for (mid, _menu), key in zip(menus_registry.menu_ids(_installed), "QAZ")
), encoding="utf-8")
restart = subprocess.run([sys.executable, str(Path(HERE) / "check_relaunch.py"), str(profile)],
                         text=True, capture_output=True, timeout=45, check=False)
check(restart.returncode == 0, f"new process reuses all three bindings {restart.stderr[-600:]}")

print("== repeated triggers reuse only applied menus ==")
from unittest.mock import patch
from coatmenu.core import menus, hotkeys, paths
with patch.object(menus, "sync", wraps=menus.sync) as sync_call:
    menus.ensure_config()
    current = menus.popup_config()
    check(menus.popup_config() is current and sync_call.call_count == 1,
          "unchanged menu opens skip disk synchronization")
    target = Path(paths.config_path())
    external = config_mod.MenuConfig.load(str(target))
    external.menus[0].name = "Externally renamed"
    external.save(str(target))
    check(menus.popup_config().menus[0].name == "Externally renamed" and sync_call.call_count == 2,
          "external changes refresh launchers exactly once")
    menus.save_config(external, register=False)
    external.menus[0].name = "Unsaved"
    check(menus.popup_config().menus[0].name == "Externally renamed",
          "editing after saving does not mutate the live popup")
    xml.unlink()
    menus.popup_config()
    check(xml.exists(), "deleted menu XML is regenerated")
hotkey_file = profile / "test-keys.xml"
with patch.object(hotkeys, "read_bindings", wraps=hotkeys.read_bindings) as read:
    hotkey_file.write_text("<OneHotKey><ID>Test</ID><Code>Q</Code></OneHotKey>", encoding="utf-8")
    for _ in range(3):
        vk = hotkeys.find_trigger_vk(["Test"], str(hotkey_file))
    check(vk == ord("Q") and read.call_count == 1, "unchanged hotkeys parsed once")
    replacement = profile / "replacement.xml"
    replacement.write_text("<OneHotKey><ID>Test</ID><Code>W</Code></OneHotKey>", encoding="utf-8")
    replacement.replace(hotkey_file)
    check(hotkeys.find_trigger_vk(["Test"], str(hotkey_file)) == ord("W"),
          "same-size hotkey replacement is picked up immediately")
    hotkey_file.unlink()
    check(hotkeys.find_trigger_vk(["Test"], str(hotkey_file)) == 0, "deleted bindings disappear")

print("== the log tells the story ==")
with open(LOG, encoding="utf-8") as fh:
    log_text = fh.read()
check("menu item: show" in log_text, "click logged")
check(f"menu item: list {_first}" in log_text, "list click logged")
check("menu item: editor" in log_text, "editor click logged")
check("IMPORT FAILED" not in log_text and "RUN FAILED" not in log_text,
      "no import/run failures logged")

print()
if failures:
    print(f"INSTALLED FAILED ({len(failures)}): " + "; ".join(failures))
    sys.exit(1)
print("INSTALLED REGRESSION PASSED")
sys.exit(0)
