"""
CoatMenu - running one entry.

Deliberately outside the overlay: a generated shortcut script runs a row without
pulling Qt in, so clicking a row and pressing its global key go through exactly
the same code.
"""
from __future__ import annotations

from coatmenu.core.log import log
from coatmenu.core.menu_model import SCRIPT, MenuItem


def run_item(item: MenuItem) -> bool:
    """Execute one menu entry (never raises)."""
    try:
        import coat  # type: ignore
    except Exception as exc:
        log(f"run_item: coat import failed: {exc}")
        return False
    if not item.enabled:
        return False
    try:
        if item.cmds:
            # Multi-step action: same frame, same order 3DCoat's own UI uses.
            for raw in item.cmds:
                cmd = raw if raw.startswith("$") else "$" + raw
                if coat.ui.cmd(cmd) is False:
                    raise RuntimeError(f"Host rejected {cmd}")
            log(f"ran sequence: {item.cmds}")
        elif item.kind == SCRIPT:
            if coat.io.executeScript(item.path or item.cid) is False:
                raise RuntimeError("Host rejected script")
            log(f"ran script: {item.path or item.cid}")
        else:
            cmd = item.cid if item.cid.startswith("$") else "$" + item.cid
            if coat.ui.cmd(cmd) is False:
                raise RuntimeError(f"Host rejected {cmd}")
            log(f"ran command: {cmd}")
    except Exception as exc:
        log(f"run_item failed ({item.kind} {item.cid}): {exc}", exc=True)
        return False
    # A multi-step row is not the first command of the sequence. Do not
    # suggest a partial action in Recent, or let preference I/O undo success.
    if not item.cmds:
        try:
            from coatmenu.core.preferences import record_recent
            record_recent(item.path or item.cid)
        except Exception as exc:
            log(f"Could not record the recent command: {exc}")
    return True
