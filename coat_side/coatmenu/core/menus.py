"""
CoatMenu - runtime list service.

Single owner of the in-memory config and of the two things that keep 3DCoat's
menus in sync with it:

* generated launcher scripts + ``ExtraMenuItems/CoatMenu.xml`` (loaded at startup)
* runtime ``coat.ui.insertInMenu`` calls - the entry is in 3DCoat straight away, but
  3DCoat builds its ``Scripts`` list at startup, so a list added in the editor shows
  up in that list after a restart (or Stop/Start in Windows > Panels > Extensions)
"""
from __future__ import annotations

import os
from copy import deepcopy

from coatmenu.core import paths, storage
from coatmenu.core.config import (
    MenuConfig,
    quarantine_unreadable,
    unreadable_copies,
)
from coatmenu.core.hotkeys import read_bindings
from coatmenu.core.menus_registry import (
    legacy_hotkey_ids,
    menu_entries,
    stale_menu_ids,
    sync,
    write_menu_xml,
)
from coatmenu.core.log import log

# Where our menu items appear in 3DCoat's main menu (see menu_sections.txt).
MENU_NAME = "Scripts"

_config: MenuConfig | None = None
_synced = None


def _stamp():
    return tuple(paths.file_stamp(path) for path in
                 (paths.config_path(), paths.entry_scripts_dir(), paths.menu_xml_path()))


def popup_config() -> MenuConfig:
    """Reuse the last applied menus until their files change."""
    if _config is not None and _synced is not None and _stamp() == _synced:
        return _config
    return ensure_config()


# ---------------------------------------------------------------------------
# load / save
# ---------------------------------------------------------------------------


def get_config(reload: bool = False) -> MenuConfig:
    """Current config (starts from the starter config when there is no file)."""
    global _config, _synced
    if _config is None or reload:
        _synced = None
        _config = MenuConfig.load(paths.config_path())
    return _config


def _migrate_config_name() -> None:
    """Rename a pre-terminology ``lists.json`` to ``menus.json`` (once).

    A rename rather than a copy: the config then exists under exactly one name, so
    there is no chance of two files drifting apart. If the rename fails the old
    file is untouched and the next start tries again.
    """
    new = paths.config_path()
    old = paths.legacy_config_path()
    if not os.path.exists(old) or os.path.exists(new):
        return
    try:
        os.replace(old, new)
        log("migrated lists.json -> menus.json")
    except OSError as exc:
        log(f"could not rename {old} -> {new}: {exc}")
        raise


def _read_existing(path: str) -> tuple[MenuConfig, str]:
    try:
        return MenuConfig.read_saved(path)
    except (ValueError, RecursionError) as exc:
        moved = quarantine_unreadable(path)
        raise ValueError(f"Unreadable menus.json ({exc}). Preserved at {moved or path}") from exc


def open_draft() -> tuple[MenuConfig, str | None]:
    """Read the editor snapshot separately from the popup cache, even on equal timestamps."""
    path = paths.config_path()
    if not os.path.isfile(path):
        initial = ensure_config()
        if not os.path.isfile(path):
            return deepcopy(initial), None
    return _read_existing(path)


def ensure_config() -> MenuConfig:
    """Load the config, materialise it on first run, and sync menus.

    Called at startup and after the editor saves.
    """
    global _config, _synced
    _synced = _config = None
    path = paths.config_path()
    if not os.path.exists(path) and unreadable_copies(path):
        raise ValueError("Restore the quarantined menus.json before restarting CoatMenu")
    _migrate_config_name()
    existed = os.path.exists(path)
    if existed:
        _config, revision = _read_existing(path)
    else:
        _config = MenuConfig.load(path)
    if _config.dropped_entries:
        log("Truncated menu config. Preserving launchers and opening read-only.")
        return _config
    if not existed and not _config.menus:
        write_menu_xml(_config, paths.extension_root(), paths.entry_scripts_dir(), paths.menu_xml_path())
        log("Native menu definitions unavailable. Default menus deferred.")
        return _config
    if not existed:
        save_config(_config, register=False, expected=None)
    else:
        storage.check_revision(path, revision)
        sync_config(_config, register=False)
        stamp = _stamp()
        storage.check_revision(path, revision)
        _synced = stamp
    return _config


def save_config(config: MenuConfig, register: bool = True, *, expected=storage.ANY_REVISION) -> dict:
    """After a successful write a launch/registration failure is retryable."""
    global _config, _synced
    saved = config.save(paths.config_path(), expected=expected, backup=True)
    _synced = None
    _config = deepcopy(config)
    try:
        return {**retry_sync(register), "revision": saved}
    except Exception as exc:
        log("Saved menu data but registration needs a retry", exc=True)
        return {"menus": len(config.menus), "sync_error": str(exc) or type(exc).__name__,
                "revision": saved}


def retry_sync(register: bool = True) -> dict:
    """Sync exactly what is saved. Never rewrite menus or save the editor draft."""
    global _config, _synced
    path = paths.config_path()
    if not os.path.isfile(path):
        raise ValueError("No saved menu configuration")
    _synced = None
    _config, revision = _read_existing(path)
    info = sync_config(_config, register=register)
    if not info.get("sync_error"):
        stamp = _stamp()
        storage.check_revision(path, revision)
        _synced = stamp
    return info


def sync_config(config: MenuConfig, register: bool = True) -> dict:
    info = sync(
        config,
        paths.extension_root(),
        paths.entry_scripts_dir(),
        paths.menu_xml_path(),
    )
    if register:
        # Menus that are gone have to leave the *running* 3DCoat too: deleting the
        # file only takes effect at the next start, and he should not have to
        # restart to be rid of a menu he just deleted.
        info["unregistered"] = drop_menu_items(info.get("extra_ids_removed", []))
        info["registered"] = register_menu_items(config)
        failures = [mid for mid, status in registration.items() if status == "failed"]
        if failures:
            info["sync_error"] = "Registration failed: " + ", ".join(failures)
        info["unconfirmed"] = [mid for mid, status in registration.items() if status == "unconfirmed"]
    log(
        f"sync: {info['menus']} menu(s), wrote {len(info['scripts_written'])} launcher(s), "
        f"removed {len(info['scripts_removed'])}, "
        f"cleaned {len(info.get('extra_items_removed', []))} stale entry file(s), "
        f"registered {info.get('registered', '-')}"
    )
    return info


# ---------------------------------------------------------------------------
# 3DCoat menu registration
# ---------------------------------------------------------------------------


def _ids_3dcoat_knows() -> list[str]:
    """Every id 3DCoat's hotkey file holds - read-only, that file is 3DCoat's.

    It is how the dead entries are found (``menus_registry.stale_menu_ids``): an
    entry stays in that file for good, so a menu deleted long ago is still in it.
    """
    try:
        return [str(entry.get("id") or "") for entry in read_bindings()]
    except Exception:
        return []


registration: dict[str, str] = {}
_unconfirmed: set[tuple] = set()


def _is_menu_item_inserted(coat, menu_id: str) -> bool | None:
    try:
        response = coat.ui.checkIfMenuItemInserted(menu_id)
        return None if response is None else bool(response)
    except Exception as exc:
        log(f"Could not query {menu_id}: {exc}")
        return None


def drop_menu_items(menu_ids: list[str]) -> int:
    """Take menu items out of the running 3DCoat; returns how many went.

    The files are pruned separately (``menus_registry.prune_persisted_menu_items``).
    An id that is not in the menu is a no-op, so this is safe to call with ids
    that were only ever written to disk.
    """
    if not menu_ids:
        return 0
    try:
        import coat  # type: ignore
    except Exception:
        return 0
    dropped = 0
    for menu_id in menu_ids:
        try:
            if coat.ui.removeCommandFromMenu(menu_id) is False:
                raise RuntimeError("host returned False")
            _unconfirmed.discard((id(coat.ui), menu_id))
            dropped += 1
            log(f"removed menu item {menu_id}")
        except Exception as exc:
            log(f"menu item {menu_id} not removed: {exc}")
    return dropped


def register_menu_items(config: MenuConfig) -> int:
    """Insert/refresh every menu item in the running 3DCoat instance.

    Runtime insertion via ``coat.ui.insertInMenu`` is the path that is known to
    work here: it is how these entries get into the Scripts menu. Keys are not
    touched - binding one is 3D-Coat's own job (hover the entry, press END).

    Returns how many new insertions were confirmed.
    """
    registration.clear()
    if config.dropped_entries or (not config.menus and not os.path.exists(paths.config_path())):
        return 0
    try:
        import coat  # type: ignore
    except Exception:
        return 0

    inserted = 0
    # Dead entries first: the ids earlier versions registered for these menus, and
    # the ids of menus that have since been deleted or renamed. 3DCoat keeps every
    # entry it was ever given (in a file we only read), so without this they sit in
    # the Scripts list for the rest of the session doing nothing.
    stale = stale_menu_ids(config, _ids_3dcoat_knows() + legacy_hotkey_ids(config))
    drop_menu_items([menu_id for menu_id in stale
                     if _is_menu_item_inserted(coat, menu_id)])

    # The three fixed entries are carried by ``ExtraMenuItems/CoatMenu.xml``, which
    # 3DCoat reads whether or not this extension loads: they are *not* inserted at
    # runtime. 3DCoat persists every insertion as its own file, and an id living in
    # both that file and CoatMenu.xml is listed twice (which is exactly what used to
    # happen). Their translation still goes in, so they show their readable name.
    fixed_ids = [menu_id for menu_id, _label, _script in menu_entries(
        config, paths.extension_root(), paths.entry_scripts_dir(), include="fixed")]
    drop_menu_items([menu_id for menu_id in fixed_ids
                     if _is_menu_item_inserted(coat, menu_id)])
    from coatmenu.ui import strings
    strings.refresh()
    for menu_id, label, _script in menu_entries(
        config, paths.extension_root(), paths.entry_scripts_dir(), include="fixed"
    ):
        try:
            coat.ui.addTranslation(menu_id, strings.tr(label))
        except Exception as exc:
            log(f"translation for {menu_id} failed: {exc}")

    for menu_id, label, script in menu_entries(
        config, paths.extension_root(), paths.entry_scripts_dir(), include="menus"
    ):
        try:
            if coat.ui.addTranslation(menu_id, label) is False:
                log(f"translation for {menu_id} rejected")
        except Exception as exc:
            log(f"translation for {menu_id} failed: {exc}")
        key = (id(coat.ui), menu_id)
        present = _is_menu_item_inserted(coat, menu_id)
        if present:
            _unconfirmed.discard(key)
            registration[menu_id] = "present"
            continue
        if present is None and key in _unconfirmed:
            registration[menu_id] = "unconfirmed"
            continue
        try:
            result = coat.ui.insertInMenu(MENU_NAME, menu_id, script)
            if result is False:
                raise RuntimeError("host returned False")
            confirmed = _is_menu_item_inserted(coat, menu_id)
            if confirmed is True or (result is True and confirmed is None):
                registration[menu_id] = "inserted"
                inserted += 1
            else:
                registration[menu_id] = "unconfirmed"
                log(f"menu item {menu_id}: insertion unconfirmed")
            if confirmed is None:
                _unconfirmed.add(key)
        except Exception as exc:
            registration[menu_id] = "failed"
            log(f"menu item {menu_id} failed: {exc}")
    # CoatMenu deliberately does not touch hotkeys: binding is done in 3DCoat -
    # hover the entry and press END. Attaching a key from here was measured to be
    # impossible on this build (entries added at runtime never reach the hotkey
    # system) and actively harmful (3DCoat rewrites them with an empty <Code>).
    log(f"menu items: inserted={inserted}, results={registration}")
    return inserted
