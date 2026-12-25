"""Read-only diagnostics, opt-in behavior and per-menu room routing."""
from __future__ import annotations

from copy import deepcopy

from PySide6.QtCore import Qt
from PySide6.QtGui import QActionGroup
from PySide6.QtWidgets import (
    QApplication, QComboBox, QDialog, QDialogButtonBox, QHBoxLayout, QHeaderView,
    QLabel, QMenu, QMessageBox, QPlainTextEdit, QPushButton, QTreeWidget,
    QTreeWidgetItem, QVBoxLayout,
)

from coatmenu.core import doctor, preferences, presets, rooms, transfer
from coatmenu.core.config import MAX_LISTS, MenuConfig
from coatmenu.ui.strings import tr
from coatmenu.ui.transfer_dialog import Comparison


class PreviewDialog(QDialog):
    """Secondary dialogs can inspect rows but never dispatch commands."""

    def __init__(self, parent):
        super().__init__(parent)
        self.editor = parent
        self.preview = None
        self.finished.connect(self.close_preview)

    def show_menu_preview(self, target):
        from coatmenu.ui.popup import MenuPopup
        from coatmenu.core.show import list_rows
        self.close_preview()
        self.preview = MenuPopup(mode=target.mode)
        self.preview.set_transient(False)
        self.preview.set_title(target.name)
        self.preview.set_items(list_rows(target))
        self.preview.show_at(self.frameGeometry().topRight())

    def close_preview(self, *_args):
        if self.preview is not None:
            self.preview.dismiss()
            self.preview.deleteLater()
            self.preview = None


class BuiltinDialog(PreviewDialog):
    """Compare the actual host definitions with one draft menu. Only add copies."""

    def __init__(self, parent):
        super().__init__(parent)
        self.setWindowTitle(tr("Compare built-in menus"))
        self.fresh = presets.default_lists()
        area = parent.screen().availableGeometry()
        self.resize(min(710, int(area.width() * .88)), min(500, int(area.height() * .85)))
        box = QVBoxLayout(self)
        hint = QLabel(tr("Compare your rows with this build of 3DCoat. A copy leaves your menu unchanged."))
        hint.setWordWrap(True)
        box.addWidget(hint)
        self.choice = QComboBox()
        for i, menu in enumerate(self.fresh):
            self.choice.addItem(menu.name)
            if parent.current_menu is not None and transfer.conflict(parent._config, menu) is parent.current_menu:
                self.choice.setCurrentIndex(i)
        box.addWidget(self.choice)
        self.review = Comparison(tr("Built-in menu"))
        self.diff = self.review.raw
        box.addWidget(self.review)
        self.missing = QLabel(tr("No native definitions for this preset"))
        box.addWidget(self.missing)
        buttons = QDialogButtonBox(QDialogButtonBox.Cancel)
        buttons.button(QDialogButtonBox.Cancel).setText(tr("Close"))
        self.copy = buttons.addButton(tr("Add a separate copy"), QDialogButtonBox.AcceptRole)
        self.inspect = buttons.addButton(tr("Preview"), QDialogButtonBox.ActionRole)
        self.inspect.clicked.connect(lambda: self.show_menu_preview(self.selected()))
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        box.addWidget(buttons)
        self.choice.currentIndexChanged.connect(self.compare)
        self.compare()

    def selected(self):
        return self.fresh[self.choice.currentIndex()]

    def compare(self, *_args):
        self.close_preview()
        fresh = self.selected()
        available = presets.available(fresh)
        self.inspect.setEnabled(available)
        space = len(self.editor._config.menus) < MAX_LISTS
        self.copy.setEnabled(available and space and not self.editor._config.dropped_entries)
        self.copy.setToolTip("" if space else tr("Menu limit {limit}. Free a menu slot or export first.",
                                                limit=MAX_LISTS))
        self.missing.setVisible(not available)
        self.review.setVisible(available)
        if available:
            current = transfer.conflict(self.editor._config, fresh)
            before = MenuConfig([deepcopy(current)] if current else [])
            self.review.compare(before, MenuConfig([fresh]))


class RoomDialog(PreviewDialog):
    """One shortcut may choose one target in each room. No recursive redirects."""
    def __init__(self, parent, source):
        super().__init__(parent)
        self.source = source
        self.setWindowTitle(tr("Room assignments") + " · " + source.name)
        self.resize(510, 380)
        box = QVBoxLayout(self)
        hint = QLabel(tr("Keep the host shortcut. Choose the menu it opens in each room."))
        hint.setWordWrap(True)
        box.addWidget(hint)
        self.table = QTreeWidget()
        self.table.setRootIsDecorated(False)
        self.table.setHeaderLabels([tr("Room"), tr("Open menu")])
        self.table.header().setSectionResizeMode(0, QHeaderView.Stretch)
        self.table.setColumnWidth(1, 210)
        box.addWidget(self.table)
        active = rooms.aliases()
        choices = rooms.choices()
        for key in source.rooms:
            choices.setdefault(key, key)
        self.combos = {}
        for key, label in choices.items():
            name = label if key == label else f"{label} · {key}"
            row = QTreeWidgetItem([("• " if key.casefold() in active else "") + name])
            row.setData(0, Qt.UserRole, key)
            self.table.addTopLevelItem(row)
            combo = QComboBox()
            combo.addItem(tr("Default") + " · " + source.name, "")
            for target in parent._config.menus:
                if target is not source:
                    combo.addItem(target.name, target.name)
            saved = source.rooms.get(key, "")
            if saved and combo.findData(saved) == -1:
                combo.addItem(tr("Missing") + " · " + saved, saved)
            combo.setCurrentIndex(max(0, combo.findData(saved)))
            self.table.setItemWidget(row, 1, combo)
            self.combos[key] = combo
            combo.currentIndexChanged.connect(lambda _i, r=row: self.table.setCurrentItem(r))
            if key.casefold() in active:
                self.table.setCurrentItem(row)
        if not choices:
            box.addWidget(QLabel(tr("Room information is unavailable in this host.")))
        if self.table.currentItem() is None and choices:
            self.table.setCurrentItem(self.table.topLevelItem(0))
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.button(QDialogButtonBox.Ok).setText(tr("Apply to draft"))
        buttons.button(QDialogButtonBox.Cancel).setText(tr("Cancel"))
        preview = buttons.addButton(tr("Preview"), QDialogButtonBox.ActionRole)
        preview.setEnabled(bool(choices))
        preview.clicked.connect(self.preview_selected)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        box.addWidget(buttons)

    def assignments(self):
        return {key: combo.currentData() for key, combo in self.combos.items() if combo.currentData()}

    def preview_selected(self):
        key = self.table.currentItem().data(0, Qt.UserRole)
        name = self.combos[key].currentData() or self.source.name
        self.show_menu_preview(self.editor._config.by_name(name) or self.source)


class Diagnostics(QDialog):
    def __init__(self, parent):
        super().__init__(parent)
        self.setWindowTitle(tr("Diagnostics"))
        self.resize(690, 510)
        box = QVBoxLayout(self)
        self.text = QPlainTextEdit()
        self.text.setReadOnly(True)
        self.text.setPlainText(doctor.report())
        box.addWidget(self.text)
        buttons = QHBoxLayout()
        copy = QPushButton(tr("Copy without paths or logs"))
        copy.clicked.connect(lambda: QApplication.clipboard().setText(
            doctor.shareable(self.text.toPlainText())))
        buttons.addWidget(copy)
        probe = QPushButton(tr("Test tool switching…"))
        probe.clicked.connect(self.test_tools)
        buttons.addWidget(probe)
        buttons.addStretch(1)
        close = QPushButton(tr("Close"))
        close.clicked.connect(self.close)
        buttons.addWidget(close)
        box.addLayout(buttons)

    def test_tools(self):
        question = tr("Switch tools temporarily? CoatMenu will try to restore the active tool.")
        if QMessageBox.question(self, tr("Test tool switching"), question,
                                QMessageBox.Yes | QMessageBox.No, QMessageBox.No) == QMessageBox.Yes:
            self.text.appendPlainText("\n".join(doctor.tool_probe()))


class EditorOptions:
    def _options_button(self):
        button = QPushButton(tr("Options"))
        options = QMenu(button)
        button.setMenu(options)
        language = options.addMenu(tr("Language"))
        group = QActionGroup(language)
        language.group = group
        for key, label in (("auto", tr("Follow 3DCoat")), ("en", "English"), ("zh", "简体中文")):
            action = language.addAction(label)
            action.setCheckable(True)
            group.addAction(action)
            action.setChecked(preferences.get("language", "auto") == key)
            action.triggered.connect(lambda _=False, code=key: self._change_language(code))
        release = options.addAction(tr("Select on hotkey release"))
        release.setCheckable(True)
        release.setChecked(preferences.get("release_to_run") is True)
        release.triggered.connect(self._set_release)
        options.addSeparator()
        options.addAction(tr("Reload from disk")).triggered.connect(self.reload_disk)
        history = options.addMenu(tr("Restore saved version"))
        history.aboutToShow.connect(lambda: self.history_menu(history))
        options.addAction(tr("Retry registration")).triggered.connect(self.retry_registration)
        options.addAction(tr("Diagnostics")).triggered.connect(self.open_diagnostics)
        return button

    def _set_release(self, enabled):
        if not preferences.set_value("release_to_run", bool(enabled)):
            self.set_status(tr("Settings could not be saved"))
        else:
            self.set_status(tr("Release over a command to run it." if enabled
                               else "Click to select. Releasing the hotkey keeps the menu open."))

    def open_diagnostics(self):
        self._diagnostics = Diagnostics(self)
        self._diagnostics.setAttribute(Qt.WA_DeleteOnClose)
        self._diagnostics.open()

    def compare_builtins(self):
        self._flush_drop()
        self.close_preview()
        dialog = BuiltinDialog(self)
        self._builtin_dialog = dialog

        def add_copy():
            if not dialog.copy.isEnabled() or not self._can_edit(new_menus=1):
                return
            fresh = deepcopy(dialog.selected())
            fresh.name = self._config.unique_name(tr("{name} copy", name=fresh.name))
            fresh.preset = fresh.launcher = ""
            self._config.menus.append(fresh)
            self._index = len(self._config.menus) - 1
            self.reload_menus()
            self._mark_dirty()
            self.set_status(tr("Copied menu · {name}", name=fresh.name))

        dialog.accepted.connect(add_copy)
        dialog.finished.connect(dialog.deleteLater)
        dialog.open()

    def edit_rooms(self):
        self._flush_drop()
        target = self.current_menu
        if target is None or not self._can_edit():
            return
        self.close_preview()
        dialog = RoomDialog(self, target)
        self._rooms_dialog = dialog

        def apply():
            target.rooms = dialog.assignments()
            self._mark_dirty()
            self._update_room_label()
            self.set_status(tr("Room assignments updated in draft"))

        dialog.accepted.connect(apply)
        dialog.finished.connect(dialog.deleteLater)
        dialog.open()

    def _update_room_label(self):
        menu = self.current_menu
        count = len(menu.rooms) if menu else 0
        self._room_button.setEnabled(bool(menu and not self._config.dropped_entries))
        self._room_button.setText(tr("Rooms") + (f" ({count})" if count else ""))
        self._room_button.setToolTip("\n".join(
            f"{key} → {name}" for key, name in menu.rooms.items()) if count else tr("Room assignments"))
