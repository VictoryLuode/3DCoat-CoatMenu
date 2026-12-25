"""
CoatMenu - one-shot status report ("doctor").

Everything that decides whether CoatMenu works sits either in the user folder or
in 3DCoat's own files, so when something looks wrong the fastest path is to dump
all of it in one place: the lists, their bindings and clashes, how big the command
catalog is, whether the extension is listed in ``startup.txt``, and the tail of
our log. It is the first thing to read before guessing.
"""
from __future__ import annotations

import os
import re
import sys
import time

from coatmenu import __version__
from coatmenu.core import bindings as bindings_mod
from coatmenu.core import catalog, menus, menus_registry, paths, rooms
from coatmenu.core.config import MenuConfig, unreadable_copies
from coatmenu.core.hotkeys import read_bindings
from coatmenu.core.log import log, log_path

REPORT_NAME = "doctor.txt"
STARTUP_NAME = "startup.txt"
LOG_TAIL_LINES = 30


def startup_path() -> str:
    return os.path.join(paths.scripts_dir(), "cExtensions", STARTUP_NAME)


def _tail(path: str, count: int) -> list[str]:
    try:
        with open(path, "rb") as fh:
            fh.seek(0, os.SEEK_END)
            fh.seek(max(0, fh.tell() - 65536))
            return fh.read().decode("utf-8", errors="replace").splitlines()[-count:]
    except OSError:
        return []


def _startup_lists_us(path: str) -> bool:
    try:
        with open(path, encoding="utf-8-sig", errors="replace") as fh:
            return any(line.strip() == "CoatMenu" for line in fh)
    except OSError:
        return False


PROBE_LIMIT = 2


def tool_probe(limit: int = PROBE_LIMIT) -> list[str]:
    """Do the tool commands really switch tools? Ask 3DCoat itself.

    ``CMD.GetCurrentToolID()`` is the one honest answer to that question, so the
    doctor switches a couple of the user's tools, reads the active id back, and
    puts the tool they started on back. Nothing else about the scene is touched.
    """
    try:
        import coat  # type: ignore
    except Exception as exc:  # pragma: no cover - only outside 3DCoat
        return [f"  tool probe    : no coat module ({exc})"]
    try:
        active = str(coat.GetCurrentToolID())
    except Exception as exc:  # pragma: no cover
        return [f"  tool probe    : GetCurrentToolID failed ({exc})"]

    if not active or active == "None":
        return ["  tool probe skipped: cannot determine the current tool"]
    lines = [f"  active tool   : {active}"]
    probes = [entry.cid for entry in catalog.read_my_tools()
              if getattr(entry, "source", "toolpanel") == "toolpanel"][:limit]
    if not probes:
        return lines + ["  tool probe skipped: no verified native tools"]
    for cid in probes:
        cmd = cid if cid.startswith("$") else "$" + cid
        try:
            if coat.ui.cmd(cmd) is False:
                raise RuntimeError("tool selection rejected")
            now = str(coat.GetCurrentToolID())
        except Exception as exc:
            lines.append(f"    {cmd}  ->  error: {exc}")
            continue
        verdict = "" if now != active else "   (no change)"
        lines.append(f"    {cmd}  ->  {now}{verdict}")
    if probes:
        cmd = active if active.startswith("$") else "$" + active
        try:
            if coat.ui.cmd(cmd) is False:
                raise RuntimeError("tool restoration rejected")
            final = str(coat.GetCurrentToolID())
            if final.lstrip("$") != active.lstrip("$"):
                lines.append(f"    restore FAILED: expected {active}, got {final}")
            else:
                lines.append(f"    restored      ->  {final}")
        except Exception as exc:
            lines.append(f"    restore failed: {exc}")
    return lines


def config_line() -> str:
    """One line about the config file: present, readable, anything kept aside.

    A config that cannot be parsed is the one thing that makes "my menus are gone"
    look true, so the doctor says it outright instead of reporting "ok".
    """
    path = paths.config_path()
    copies = unreadable_copies(path)
    if not os.path.exists(path):
        if copies:
            return f"MISSING / QUARANTINED - repair {os.path.basename(copies[-1])} as menus.json"
        return "MISSING - defaults require native definitions at startup"
    try:
        config = MenuConfig.load(path)
        if config.dropped_entries:
            return f"TRUNCATED / READ-ONLY - {config.load_issue}. Export the original for recovery."
        config.validate()
    except Exception as exc:
        return f"UNREADABLE - repair the original ({exc})"
    if copies:
        return f"ok, but {len(copies)} unreadable copy kept: {os.path.basename(copies[-1])}"
    return "ok"


def _menu_items_line(config: MenuConfig) -> str:
    """What 3DCoat's Scripts list knows about our per-menu entries, right now.

    Each menu's own entry is inserted through 3DCoat's menu API, and 3DCoat only
    rebuilds its Scripts list at startup - which is why a menu created in the
    editor can be missing from the list until 3DCoat is restarted (or CoatMenu is
    Stopped and Started in Windows > Panels > Extensions). This line is how that
    gets told apart from an entry that never got registered at all.
    """
    ids = [menu_id for menu_id, _label, _script in menus_registry.menu_entries(
        config, paths.extension_root(), paths.entry_scripts_dir(), include="menus")]
    if not ids:
        return "  menu items    : (no menus)"
    try:
        import coat  # type: ignore
        check = coat.ui.checkIfMenuItemInserted
    except Exception:
        return "  menu items    : ? (this 3DCoat cannot be asked)"
    missing: list[str] = []
    unknown: list[str] = []
    for menu_id in ids:
        try:
            if not check(menu_id):
                missing.append(menu_id)
        except Exception:
            unknown.append(menu_id)
    line = f"  menu items    : 3DCoat has {len(ids) - len(missing) - len(unknown)} of {len(ids)}"
    if missing:
        line += (f" (missing: {', '.join(missing)}) - a menu created in the editor shows "
                 "up in Scripts after a restart, or Stop/Start in Windows > Panels > "
                 "Extensions")
    if unknown:
        line += f" (could not ask about: {', '.join(unknown)})"
    return line


def _old_ids_line(config: MenuConfig) -> str:
    """Our ids 3DCoat still carries that no menu uses any more - reported, not removed.

    These come from earlier id schemes (``CoatMenu_List_<Name>``, or the plain
    ``CoatMenu_<Name>`` of a menu that has since been deleted or renamed). They can
    sit in the Scripts list as entries that do nothing. The file they live in is
    3DCoat's hotkey file, which CoatMenu never writes - so this is a report, and the
    cleanup happens in 3DCoat (or by taking them out of the running menu).
    """
    try:
        seen = [str(entry.get("id") or "") for entry in read_bindings()]
    except Exception:
        return "  old ids       : ? (hotkey file unreadable)"
    stale = menus_registry.stale_menu_ids(config, seen)
    return f"  old ids       : {', '.join(stale) if stale else 'none'}"


def report(config=None, *, probe: bool = False) -> str:
    """Passive by default. Never reconcile a partial file during diagnostics."""
    try:
        cfg = config if config is not None else MenuConfig.load(paths.config_path())
    except Exception:
        cfg = MenuConfig()
    binds = bindings_mod.describe(cfg)
    startup = startup_path()

    out: list[str] = [
        "CoatMenu doctor",
        f"  version       : {__version__}",
        f"  time          : {time.strftime('%Y-%m-%d %H:%M:%S')}",
        f"  Python        : {sys.version.split()[0]} ({sys.executable})",
        f"  Qt            : {getattr(sys.modules.get('PySide6.QtCore'), 'qVersion', lambda: 'not loaded')()}",
        f"  room          : {rooms.current() or 'unknown'}",
        f"  registration  : {menus.registration or 'no runtime results'}",
        f"  PySide6       : {getattr(sys.modules.get('PySide6'), '__version__', 'not loaded')}",
        f"  program       : {catalog.install_root() or 'unknown'}",
        f"  profile       : {paths.data_root()}",
        f"  extension     : {paths.extension_root()}",
        f"  data          : {paths.data_dir()}",
        f"  menus.json    : {config_line()}",
        f"  startup.txt   : {'CoatMenu listed' if _startup_lists_us(startup) else 'CoatMenu NOT listed'}"
        f"  ({startup})",
        f"  command source: {catalog.describe_counts()}",
        f"  menus         : {len(cfg.menus)}",
    ]
    if cfg.removed_presets:
        # Built-in lists he deleted on purpose: an install will not add these back,
        # and "+ New ▸ Built-in lists" in the editor is how they come back.
        out.append(f"  deleted built-ins: {', '.join(cfg.removed_presets)} "
                   f"(not re-added by an install)")
    for lst in cfg.menus:
        out.append(
            f"    - {lst.name}  mode={lst.mode}  rows={len(lst.items)}"
            f"  key={binds.for_menu(lst.name) or 'unbound'}"
        )
        out.extend(f"      {entry}" for entry in binds.details.get(lst.name, []))
    out.extend(f"  legacy key    : {entry}" for entry in binds.legacy)
    out.append(f"  hotkey clashes: {'; '.join(binds.conflicts) or 'none'}")
    out.append(_menu_items_line(cfg))
    out.append(_old_ids_line(cfg))
    out.append("  keys          : bind them in 3DCoat - hover the entry in "
               "Scripts > CoatMenu and press END")
    # Leftovers from the old insertInMenu path would list every menu twice.
    leftovers = menus_registry.persisted_menu_items(paths.menu_xml_path(), paths.extension_root())
    out.append("  persisted ids : " + (", ".join(mid for mid, _ in leftovers) or "none"))
    if probe:
        out.extend(tool_probe())

    path = log_path()
    out.append(f"  log           : {path}")
    out.extend(f"    | {line}" for line in _tail(path, LOG_TAIL_LINES))
    return "\n".join(out)


def shareable(text: str) -> str:
    """Remove all log payloads and absolute paths, including embedded traceback paths."""
    private = ("program", "profile", "extension", "data", "log", "startup.txt")
    lines = []
    for line in text.splitlines():
        if line.startswith("    | "):
            continue
        if line.strip().split(":", 1)[0].strip() in private:
            continue
        lines.append(re.sub(r"(?i)(?:[a-z]:[\\/]|\\\\|/(?:home|Users|tmp)/).*", "<path>", line))
    return "\n".join(lines)


def run(config=None) -> str:
    """Write the report next to the user's data, and return it."""
    text = report(config)
    target = os.path.join(paths.data_dir(), REPORT_NAME)
    try:
        os.makedirs(os.path.dirname(target), exist_ok=True)
        with open(target, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text + "\n")
        log(f"doctor: report written to {target}")
    except OSError as exc:
        log(f"doctor: cannot write {target}: {exc}")
    return text
