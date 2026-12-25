"""Install, update or remove CoatMenu inside the selected 3DCoat profile.

The ZIP installer and the native pack share the runtime file list. The installer
also manages generated launchers, the Scripts menu XML and its startup line.
Adding a missing default must preserve existing menu entries byte for byte.
Unreadable menus are quarantined. Any incomplete recovery prevents replacement.

    python install.py
    python install.py --documents DIR
    python install.py --uninstall --documents DIR
"""
from __future__ import annotations

import argparse
import codecs
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SOURCE_DIR = os.path.join(PROJECT_ROOT, "coat_side")
EXTENSION_NAME = "CoatMenu"

# Trees inside the extension folder that belong to the extension: everything under
# them was put there by an install and may be pruned. Anything outside them (the
# user's own scripts, his data/menus.json, 3DCoat's debug stubs) is not ours.
OWNED_TREES = ("coatmenu", "actions")

# Folders a *previous* version of the extension shipped at the top level and no
# longer does. Named explicitly on purpose: an installer may only delete what it
# wrote, never "anything it does not recognise". ``ported`` is the sculpt-action
# tree that used to be a copy of another extension's code - an update removes the
# whole folder, illustrations and .env stubs included, because pruning alone would
# leave everything that is not a .py file behind.
RETIRED_TOP_LEVEL = ("core", "ui", "ported")

if SOURCE_DIR not in sys.path:
    sys.path.insert(0, SOURCE_DIR)

from coatmenu.core import menus_registry, presets, storage  # noqa: E402
from coatmenu.core.config import (  # noqa: E402
    MenuConfig, config_readable, decode_document, quarantine_unreadable, raw_menu_list, unreadable_copies,
)


def _registry_documents() -> list[str]:
    """The Documents folders Windows itself knows about (most reliable first).

    ``User Shell Folders`` is the authoritative one and its value may still
    contain ``%USERPROFILE%``-style variables, so it is expanded; ``Shell Folders``
    holds the already-expanded form and is only a fallback.
    """
    if os.name != "nt":
        return []
    try:
        import winreg
    except Exception:
        return []

    base = r"Software\Microsoft\Windows\CurrentVersion\Explorer"
    out: list[str] = []
    for sub, expand in ((r"User Shell Folders", True), (r"Shell Folders", False)):
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, base + "\\" + sub) as handle:
                value, _kind = winreg.QueryValueEx(handle, "Personal")
        except OSError:
            continue
        path = str(value or "")
        if expand:
            path = os.path.expandvars(path)
        if path:
            out.append(path)
    return out


def data_folders(documents: str) -> list[str]:
    """Accept a specific profile, including a custom doc_folder.txt location."""
    if os.path.isdir(os.path.join(documents, "UserPrefs")):
        return [documents]
    try:
        names = sorted(os.listdir(documents))
    except OSError:
        return []
    return [os.path.join(documents, name) for name in names
            if name.lower().startswith("3dcoat")
            and os.path.isdir(os.path.join(documents, name, "UserPrefs"))]


def data_folder(documents: str) -> str:
    folders = data_folders(documents)
    if len(folders) > 1:
        raise ValueError("Multiple 3DCoat profiles. Pass --documents with one of these paths:\n"
                         + "\n".join(folders))
    return folders[0] if folders else ""


def default_documents() -> str:
    """The Documents folder that holds 3DCoat's user data.

    Looked up rather than assumed. 3DCoat lets the user pick its data folder on
    first run, and Windows itself often redirects Documents into OneDrive (3DCoat's
    own API docs use ``C:/Users\\<user>\\OneDrive\\Documents/3DCoat/...`` as the
    example). The registry answers first - it is where a Documents folder that was
    moved to another drive is recorded - then the usual places, and every candidate
    is checked for 3DCoat's data folder so a Documents folder 3DCoat never touches
    is not mistaken for the real one.

    ``COATMENU_DOCUMENTS`` wins over the guess; ``--documents`` beats everything.
    """
    explicit = os.environ.get("COATMENU_DOCUMENTS")
    if explicit:
        return explicit

    home = os.path.expanduser("~")
    profile = os.environ.get("USERPROFILE") or home
    candidates = list(_registry_documents())
    candidates += [
        os.path.join(home, "Documents"),
        os.path.join(profile, "Documents"),
    ]
    try:
        for name in sorted(os.listdir(profile)):
            if name.lower().startswith("onedrive"):
                candidates.append(os.path.join(profile, name, "Documents"))
    except OSError:
        pass
    candidates += [
        os.path.join(home, "OneDrive", "Documents"),
        os.path.join(home, "OneDrive - Personal", "Documents"),
    ]

    seen: set[str] = set()
    for candidate in candidates:
        candidate = os.path.normpath(candidate)
        if candidate in seen:
            continue
        seen.add(candidate)
        if data_folders(candidate):
            return candidate
    # Nothing looked familiar: hand back the plain Documents and let install() warn.
    return os.path.normpath(candidates[0]) if candidates else os.path.join(home, "Documents")


def paths(documents: str) -> dict[str, str]:
    data = data_folder(documents) or os.path.join(documents, "3DCoat")
    scripts = os.path.join(data, "UserPrefs", "Scripts")
    return {
        "data": data,
        "scripts": scripts,
        "cExtensions": os.path.join(scripts, "cExtensions"),
        "ext": os.path.join(scripts, "cExtensions", EXTENSION_NAME),
        "extra_menu_items": os.path.join(scripts, "ExtraMenuItems"),
        "menu_xml": os.path.join(scripts, "ExtraMenuItems", f"{EXTENSION_NAME}.xml"),
        "startup": os.path.join(scripts, "cExtensions", "startup.txt"),
    }


def _owned(rel_dir: str) -> bool:
    """True for a path we may prune: inside one of the extension's own trees.

    ``rel_dir`` is relative to the extension folder and uses forward slashes;
    ``.`` is the extension root itself, which is never ours to clean.
    """
    if rel_dir in (".", ""):
        return False
    return rel_dir.split("/")[0] in OWNED_TREES


# Both package formats and the on-disk updater use this allowlist. Nothing in
# data/, generated launchers or a developer's checkout is discovered by walking.
CORE_MODULES = (
    "__init__", "bindings", "catalog", "config", "doctor", "hotkeys", "log",
    "menu_model", "menus", "menus_registry", "paths", "presets", "runner",
    "preferences", "rooms", "show", "storage", "transfer",
)
UI_MODULES = ("__init__", "cursor", "editor", "file_actions", "library", "options", "popup",
              "radial", "strings", "system", "theme", "transfer_dialog")
PAYLOAD = (
    "CoatMenu.py", "actions/CoatMenu_Show.py", "actions/CoatMenu_Editor.py",
    "actions/CoatMenu_Doctor.py", "coatmenu/__init__.py",
    *(f"coatmenu/core/{name}.py" for name in CORE_MODULES),
    *(f"coatmenu/ui/{name}.py" for name in UI_MODULES),
)


def _iter_source_files() -> list[tuple[str, str]]:
    files = []
    source = Path(SOURCE_DIR).resolve()
    for rel in PAYLOAD:
        path = source / rel
        if not path.is_file() or path.resolve() != path:
            raise ValueError(f"Missing or redirected extension file: {rel}")
        files.append((str(path), rel))
    return files


def _prune_stale(ext_dir: str, shipped: set[str]) -> list[str]:
    """Delete modules that a previous version left behind.

    Only inside the trees the extension owns (``coatmenu/`` and ``actions/``): a
    ``.py`` somewhere else in the extension folder was not put
    there by an install, so it is the user's and stays - as does ``data/`` (his
    config) and ``actions/menus/`` (generated launchers, managed elsewhere).
    """
    removed: list[str] = []
    for dirpath, dirnames, filenames in os.walk(ext_dir):
        rel_dir = os.path.relpath(dirpath, ext_dir).replace("\\", "/")
        dirnames[:] = [d for d in dirnames if d not in ("__pycache__", "data")
                       and (rel_dir != "." or d in OWNED_TREES)
                       and not _redirected(os.path.join(dirpath, d))]
        if not _owned(rel_dir):
            continue
        for name in filenames:
            if not name.endswith(".py"):
                continue
            rel = name if rel_dir == "." else f"{rel_dir}/{name}"
            if rel in shipped or rel.startswith(("actions/menus/", "actions/shortcuts/")):
                continue
            if _redirected(os.path.join(dirpath, name)):
                continue
            os.remove(os.path.join(dirpath, name))
            removed.append(rel)
    return removed


def _redirected(path) -> bool:
    """Reject links and Windows junctions, even on Python versions before isjunction."""
    return os.path.islink(path) or os.path.normcase(os.path.realpath(path)) != os.path.normcase(
        os.path.join(os.path.realpath(os.path.dirname(path)), os.path.basename(path)))


def _check_layout(p: dict) -> None:
    ext = Path(p["ext"])
    for path in (ext, ext / "data", ext / "actions", ext / "actions/menus", ext / "coatmenu",
                 ext / "coatmenu/core", ext / "coatmenu/ui", Path(p["startup"])):
        if _redirected(path):
            raise ValueError(f"Preserved redirected path. Check the selected profile: {path}")


def _remove_stale_dirs(ext_dir: str) -> list[str]:
    """Only known retired trees. Never descend through a junction to another folder."""
    removed = []
    for name in (*RETIRED_TOP_LEVEL, "actions/lists"):
        path = os.path.join(ext_dir, name)
        if os.path.isdir(path) and not _redirected(path):
            shutil.rmtree(path)
            removed.append(name + "/")
    return removed


def _needs_recovery(ext: str) -> bool:
    """Do not install, restore a backup or remove files during recovery."""
    path = os.path.join(ext, "data", "menus.json")
    if not config_readable(path):
        kept = quarantine_unreadable(path) or path
    elif not os.path.exists(path) and unreadable_copies(path):
        kept = unreadable_copies(path)[-1]
    elif not os.path.exists(path) and not config_readable(os.path.join(ext, "data", "lists.json")):
        kept = os.path.join(ext, "data", "lists.json")
    else:
        return False
    print(f"CoatMenu: unreadable menu data preserved at {kept}. Repair {path} before retrying.")
    return True


def _menus_backup_path(documents: str) -> str:
    """Where an uninstall parks the user's lists, in the selected profile."""
    return os.path.join(paths(documents)["data"], f"{EXTENSION_NAME}-menus-backup.json")


def _load_or_create_config(ext_dir: str, documents: str) -> tuple[MenuConfig, str | None]:
    folder = Path(ext_dir) / "data"
    path, legacy = folder / "menus.json", folder / "lists.json"
    if not path.exists() and legacy.exists():
        legacy.rename(path)
    if path.exists():
        # Valid empty configs, including "removed", are intentional.
        return MenuConfig.load(str(path)), None
    backup = _menus_backup_path(documents)
    if os.path.isfile(backup):
        raw = Path(backup).read_bytes()
        restored = MenuConfig.from_json(decode_document(raw))
        restored.validate()
        storage.atomic_write(str(path), raw, expected=None)
        return restored, backup
    return MenuConfig(), None


def _append_missing(path: str, config: MenuConfig, expected, count: int) -> None:
    """Insert new elements at the outer menu array's closing bracket.

    Preserve every original byte, including legacy keys, extra fields, BOM,
    whitespace and the order of the user's existing entries.
    """
    storage.check_revision(path, expected)
    original = Path(path).read_bytes()
    raw = original.decode("utf-8-sig")
    decoder = json.JSONDecoder()
    pos = len(raw) - len(raw.lstrip())
    obj = decode_document(original)
    existing = raw_menu_list(obj)
    if isinstance(obj, dict):
        key = "menus" if "menus" in obj else "lists"
        pos += 1
        while pos < len(raw):
            pos = _skip(raw, pos, " \t\r\n,")
            name, pos = decoder.raw_decode(raw, pos)
            pos = _skip(raw, pos, " \t\r\n:")
            if name == key:
                break
            _, pos = decoder.raw_decode(raw, pos)
    _, end = decoder.raw_decode(raw, pos)
    if raw[end - 1] != "]":
        raise ValueError("Could not find the menu array")
    fresh = config.to_json()["menus"][-count:]
    addition = ("," if existing else "") + "\n" + ",\n".join(
        json.dumps(row, ensure_ascii=False, indent=2, allow_nan=False) for row in fresh)
    updated = raw[:end - 1] + addition + "\n" + raw[end - 1:]
    parsed = json.loads(updated)
    if raw_menu_list(parsed) != existing + fresh or MenuConfig.from_json(parsed).to_json() != config.to_json():
        raise ValueError("Cannot add defaults without changing existing menus")
    storage.backup(path)
    data = updated.encode("utf-8-sig" if original.startswith(b"\xef\xbb\xbf") else "utf-8")
    storage.atomic_write(path, data, expected)


def _skip(raw: str, index: int, chars: str) -> int:
    while index < len(raw) and raw[index] in chars:
        index += 1
    return index


def _prepare_config(p: dict, documents: str):
    path = os.path.join(p["ext"], "data", "menus.json")
    config, restored = _load_or_create_config(p["ext"], documents)
    stamp = None
    if os.path.exists(path):
        config, stamp = MenuConfig.read_saved(path)
    if config.dropped_entries:
        return config, restored, False
    config.validate()
    if stamp is not None and not config.menus:
        return config, restored, True
    if stamp is None:
        fresh = presets.default_lists()
        if not all(map(presets.available, fresh)):
            print("  waiting for native definitions. Start CoatMenu inside 3DCoat to create defaults.")
            return config, restored, False
        config = MenuConfig(menus=fresh)
        config.save(path, expected=None)
    else:
        added = presets.install_presets(config)
        if added:
            config.validate()
            _append_missing(path, config, stamp, len(added))
        elif len(config.menus) >= 38:
            print("  menus near capacity. Missing presets can be added individually in the editor.")
    return config, restored, True


def install(documents: str) -> int:
    p = paths(documents)
    if not data_folder(documents):
        print(f"No 3DCoat profile found at {documents}. Start 3DCoat once, then "
              "pass --documents with the folder containing UserPrefs.", file=sys.stderr)
        return 2
    _check_layout(p)
    if _needs_recovery(p["ext"]):
        return 1
    files = _iter_source_files()
    menus_registry.check_main_xml(p["menu_xml"], p["ext"])
    config, restored_from, can_sync = _prepare_config(p, documents)
    for key in ("cExtensions", "extra_menu_items"):
        os.makedirs(p[key], exist_ok=True)

    # 1. extension files -------------------------------------------------
    os.makedirs(p["ext"], exist_ok=True)
    copied = 0
    for src, rel in files:
        dst = os.path.join(p["ext"], rel)
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        copied += int(storage.atomic_write(dst, Path(src).read_bytes()))
    stale = _prune_stale(p["ext"], {rel.replace("\\", "/") for _src, rel in files})
    stale += _remove_stale_dirs(p["ext"])

    # 2. launcher scripts + menu XML from the user's config ---------------
    entry_dir = os.path.join(p["ext"], "actions", "menus")
    if can_sync:
        info = menus_registry.sync(config, p["ext"], entry_dir, p["menu_xml"])
        leftovers = clean_per_entry_xml(p["extra_menu_items"], p["ext"])
    else:
        # Never reconcile generated scripts against a truncated or provisional list.
        menus_registry.write_menu_xml(MenuConfig(), p["ext"], entry_dir, p["menu_xml"])
        info, leftovers = {"menus": 0}, []
    retired = clean_retired_dirs(p["ext"])

    # 3. startup entry --------------------------------------------------
    added = _ensure_startup_entry(p["startup"])

    print(f"CoatMenu installed -> {p['ext']}")
    print(f"  files copied   : {copied}")
    if restored_from:
        print(f"  your lists     : restored from {restored_from}")
    if config.dropped_entries:
        print(f"  ! truncated    : {config.load_issue}")
        print("                   left as it is - no presets were added and nothing was rewritten")
    if stale:
        print(f"  stale removed  : {', '.join(stale)}")
    if leftovers:
        print(f"  cleaned up     : {len(leftovers)} per-entry XML file(s) left by insertInMenu")
    if retired:
        print(f"  removed        : {', '.join(retired)} (no longer used)")
    print(f"  menus          : {info['menus']} ({', '.join(lst.name for lst in config.menus)})")
    print(f"  menu items     : 3 fixed in {p['menu_xml']}, "
          f"{info['menus']} inserted at runtime")
    print(f"  startup entry  : {'added' if added else 'already present'} in {p['startup']}")
    print("Restart 3DCoat (or restart the extension from Windows > Panels > Extensions),")
    print("then use Scripts > CoatMenu > Show CoatMenu. To give a menu its own key,")
    print("hover that entry in Scripts > CoatMenu and press END, then press the keys")
    print("you want - that is 3DCoat's own way of assigning a hotkey. The menu stays")
    print("open when you release the key: pick an entry, click away, or press Esc.")
    return 0


def clean_retired_dirs(ext_dir: str) -> list[str]:
    """Delete folders an earlier version generated and this one has no use for.

    ``actions/shortcuts/`` held one launcher per keyed row, from when the plugin
    tried to hand out hotkeys itself. It does not any more - binding is done in
    3DCoat (hover an entry, press END) - so the folder would only linger.
    """
    retired = ["shortcuts"]
    removed: list[str] = []
    for name in retired:
        path = os.path.join(ext_dir, "actions", name)
        if os.path.isdir(path) and not _redirected(path):
            shutil.rmtree(path)
            removed.append(f"actions/{name}/")
    return removed


def clean_per_entry_xml(extra_menu_items_dir: str, ext_dir: str) -> list[str]:
    xml = os.path.join(extra_menu_items_dir, "CoatMenu.xml")
    removed = []
    for _mid, path in menus_registry.persisted_menu_items(xml, ext_dir):
        os.remove(path)
        removed.append(path)
    return removed


def _edit_startup(startup_path: str, *, remove: bool) -> bool:
    """Edit our line only. Retain the BOM, byte encoding and other plugins' line endings."""
    stamp = storage.revision(startup_path)
    original = Path(startup_path).read_bytes() if stamp is not None else b""
    if original.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        raise ValueError("Unexpected startup.txt encoding. Preserved the original.")
    bom = codecs.BOM_UTF8 if original.startswith(codecs.BOM_UTF8) else b""
    text = original[len(bom):]
    name = EXTENSION_NAME.encode("ascii")
    lines = text.splitlines(keepends=True)
    kept = [ln for ln in lines if ln.strip() != name]
    if remove:
        updated = b"".join(kept)
    elif len(kept) != len(lines):
        return False
    else:
        newline = b"\r\n" if b"\r\n" in text else b"\n"
        if text and not text.endswith((b"\r", b"\n")):
            text += newline
        updated = text + name + newline
    if bom + updated == original:
        return False
    if original:
        storage.backup(startup_path, keep=3)
    return storage.atomic_write(startup_path, bom + updated, expected=stamp)


def _ensure_startup_entry(startup_path: str) -> bool:
    return _edit_startup(startup_path, remove=False)


def _verified_backup(source: Path, target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    before = storage.revision(str(target))
    with tempfile.TemporaryDirectory(dir=target.parent, prefix=".coatmenu-") as staging:
        copy = Path(staging) / target.name
        shutil.copy2(source, copy)
        if source.read_bytes() != copy.read_bytes():
            raise OSError(f"Backup verification failed for {source.name}")
        if target.exists() and target.read_bytes() != copy.read_bytes():
            storage.backup(str(target))
        storage.check_revision(str(target), before)
        os.replace(copy, target)
        if source.read_bytes() != target.read_bytes():
            raise OSError(f"Backup changed during removal of {source.name}")


def uninstall(documents: str) -> int:
    p = paths(documents)
    _check_layout(p)
    if _needs_recovery(p["ext"]):
        return 1
    ext = Path(p["ext"])
    active = ext / "data" / "menus.json"
    legacy = active.with_name("lists.json")
    backup = Path(_menus_backup_path(documents))
    copies = [(active, backup), (legacy, backup.with_name("CoatMenu-lists-backup.json")
                              if active.exists() else backup)]
    try:
        for source, _ in copies:
            if source.is_file():
                MenuConfig.load(str(source)).validate()
        for source, target in copies:
            if source.is_file():
                _verified_backup(source, target)
                print(f"  backed up {source.name} to {target}")
    except (OSError, ValueError) as exc:
        print(f"Could not verify the menu backup. Nothing removed. {exc}", file=sys.stderr)
        return 1

    # Remove package files and generated launchers only. Leave personal scripts,
    # quarantines, history, settings and any unknown directories in place.
    try:
        xml_rev = menus_registry.check_main_xml(p["menu_xml"], p["ext"])
    except ValueError as exc:
        print(f"  {exc}")
        xml_rev = None
    _edit_startup(p["startup"], remove=True)
    if ext.is_dir():
        clean_per_entry_xml(p["extra_menu_items"], p["ext"])
        scripts = ext / "actions" / "menus"
        if scripts.is_dir():
            menus_registry.write_entry_scripts(MenuConfig(), str(scripts))
        for rel in (*PAYLOAD, "CoatMenu-README.txt"):
            (ext / rel).unlink(missing_ok=True)
        for source, target in copies:
            if source.exists():
                if source.read_bytes() != target.read_bytes():
                    raise OSError(f"Menu changed during uninstall. Preserved {source}")
                source.unlink()
        for name in ("actions/menus", "actions", "coatmenu/ui", "coatmenu/core", "coatmenu",
                     "data", ""):
            folder = ext / name
            if folder.is_dir() and not any(folder.iterdir()):
                folder.rmdir()
    if xml_rev is not None:
        storage.check_revision(p["menu_xml"], xml_rev)
        Path(p["menu_xml"]).unlink()
    print("CoatMenu removed.")
    if ext.is_dir():
        print(f"Preserved remaining files in {ext}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Install or remove the CoatMenu 3DCoat extension.")
    parser.add_argument("--uninstall", action="store_true", help="remove CoatMenu files")
    parser.add_argument("--documents", default=None, help="Documents or the exact folder containing UserPrefs")
    args = parser.parse_args(argv)

    documents = args.documents or default_documents()
    if not os.path.isdir(documents):
        print(f"error: Documents folder not found: {documents}", file=sys.stderr)
        return 2
    try:
        root = data_folder(os.path.abspath(documents))
    except ValueError as exc:
        parser.error(str(exc))
    if not root:
        parser.error("Start 3DCoat once and pass --documents with the folder containing UserPrefs.")
    # Read executable.txt and command definitions from the selected build.
    previous = os.environ.get("COATMENU_DATA_ROOT")
    os.environ["COATMENU_DATA_ROOT"] = root
    try:
        return uninstall(root) if args.uninstall else install(root)
    except (ValueError, OSError, RecursionError) as exc:
        print(f"CoatMenu could not complete the operation: {exc}", file=sys.stderr)
        return 1
    finally:
        if previous is None:
            os.environ.pop("COATMENU_DATA_ROOT", None)
        else:
            os.environ["COATMENU_DATA_ROOT"] = previous


if __name__ == "__main__":
    sys.exit(main())
