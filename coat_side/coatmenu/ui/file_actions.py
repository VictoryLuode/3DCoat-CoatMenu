"""Menu export, checked import and explicit recovery actions."""
from __future__ import annotations

from copy import deepcopy
from pathlib import Path

from PySide6.QtWidgets import QFileDialog

from coatmenu.core import menus, paths, storage, transfer
from coatmenu.core.config import MenuConfig, unreadable_copies
from coatmenu.ui.strings import tr
from coatmenu.ui.transfer_dialog import TransferDialog


class FileActions:
    def export_config(self, *, single=False):
        try:
            self._flush_drop()
            target = self.current_menu
            if single and (not target or self._config.dropped_entries):
                self.set_status(tr("Export the entire original to keep all rows."))
                return
            active = Path(paths.config_path())
            original = active
            if self._config.dropped_entries:
                if not active.is_file():
                    copies = unreadable_copies(str(active))
                    if not copies:
                        raise ValueError(tr("No original file found"))
                    original = Path(copies[-1])
                data = original.read_bytes()
            else:
                document = MenuConfig(menus=[deepcopy(target)]) if single else self.collect()
                document.validate()
                data = storage.json_bytes(document.to_json())
            path, _ = QFileDialog.getSaveFileName(
                self, tr("Export menus"), "coatmenu-menu.json" if single else "coatmenu-menus.json",
                "JSON (*.json)")
            if not path:
                return
            dest = Path(path).resolve()
            protected = [active, original, Path(paths.legacy_config_path()),
                         *storage.backups(str(active)), *map(Path, unreadable_copies(str(active)))]
            if any(dest == item.resolve() for item in protected):
                raise ValueError(tr("Choose a new file outside the menu history"))
            storage.atomic_write(str(dest), data)
            self.set_status(tr("Exported · {name}", name=dest.name))
        except Exception as exc:
            self.set_status(tr("Export failed · {error}", error=exc))

    def import_config(self):
        if not self._can_edit():
            return
        path, _ = QFileDialog.getOpenFileName(self, tr("Import menus"), "", "JSON (*.json)")
        if path:
            self.review_file(path)

    def review_file(self, path, restore=False):
        self._flush_drop()
        if not self._can_edit():
            return
        try:
            incoming = transfer.read(path)
            if not restore and not incoming.menus:
                raise ValueError(tr("That file has no menus"))
            dialog = TransferDialog(self, deepcopy(self.collect()), incoming, restore=restore)
        except Exception as exc:
            self.set_status(tr("Import failed · {error}", error=exc))
            return
        self._transfer_dialog = dialog
        dialog.accepted.connect(lambda: self._apply_transfer(dialog))
        dialog.finished.connect(dialog.deleteLater)
        dialog.open()

    def _apply_transfer(self, dialog):
        if dialog.candidate is None or not dialog.apply.isEnabled():
            return
        self._config = dialog.candidate
        self._index = 0
        self.reload_menus()
        self._mark_dirty()
        self.set_status(tr("Imported into draft · Save to apply"))

    def history_menu(self, menu):
        menu.clear()
        for path in storage.backups(paths.config_path()):
            date, clock = path.name.split(".bak-coatmenu-")[1].split("-")[:2]
            label = f"{date[:4]}-{date[4:6]}-{date[6:]}   {clock[:2]}:{clock[2:4]}:{clock[4:]}"
            action = menu.addAction(label)
            action.triggered.connect(lambda _=False, p=path: self.review_file(str(p), restore=True))
        if not menu.actions():
            menu.addAction(tr("No saved history yet")).setEnabled(False)

    def reload_disk(self):
        """Reload explicitly and retain the prior draft as an undo step."""
        self._flush_drop()
        try:
            path = paths.config_path()
            expected = storage.revision(path)
            current = transfer.read(path)
            storage.check_revision(path, expected)
        except Exception as exc:
            self.set_status(tr("Reload failed · {error}", error=exc))
            return
        self._config = current
        self._revision = expected
        self._baseline = self._state()
        self._push_state()
        self._dirty = False
        self._refresh_title()
        self.reload_menus()
        self.set_status(tr("Reloaded · Undo returns to your draft"))

    def retry_registration(self):
        try:
            info = menus.retry_sync()
            self._sync_pending = bool(info.get("sync_error") or info.get("unconfirmed"))
            detail = info.get("sync_error") or ", ".join(info.get("unconfirmed", []))
            if self._sync_pending:
                self.set_status(tr("Registration incomplete · {error}", error=detail))
            else:
                self.set_status(tr("Saved menus synchronized"))
        except Exception as exc:
            self.set_status(tr("Registration incomplete · {error}", error=exc))
