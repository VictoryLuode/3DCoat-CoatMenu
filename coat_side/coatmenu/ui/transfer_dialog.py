"""Inspect the complete proposed change before importing or restoring a draft."""
from __future__ import annotations

from copy import deepcopy
from difflib import SequenceMatcher
from itertools import zip_longest
import json

from PySide6.QtCore import QAbstractTableModel, QModelIndex, Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QDialogButtonBox, QHeaderView, QLabel,
    QPlainTextEdit, QSplitter, QTableView, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget,
)

from coatmenu.core import transfer
from coatmenu.core.config import MAX_LISTS
from coatmenu.core.menu_model import EXPAND_LABELS, POSITION_LABELS, SCRIPT, SEPARATOR, flatten
from coatmenu.ui.strings import tr


def _display_rows(document):
    """Keep group headings and indent descendants. Match actions by data as well as label."""
    def rows(items, depth):
        for row in items:
            label = tr("Separator") if row.kind == SEPARATOR else row.label
            detail = " → ".join(row.cmds) or row.path or row.cid
            parts = [label]
            if row.is_branch:
                parts[0] = "▼  " + label
                parts.append(tr(EXPAND_LABELS[row.expand]))
            if row.position != "auto":
                parts.append(tr(POSITION_LABELS[row.position]))
            if detail and detail != label:
                parts.append(detail)
            yield ("    " * depth + "  ·  ".join(parts), row.kind, row.cid, row.path,
                   tuple(row.cmds), row.expand, row.position, json.dumps(row.extra, sort_keys=True))
            yield from rows(row.children, depth + 1)

    for menu in document.menus:
        yield (menu.name + "   ·   " + tr(menu.mode.title()), "menu")
        for room, target in menu.rooms.items():
            yield ("    " + room + " → " + target, "room")
        yield from rows(menu.items, 1)


class ComparisonRows(QAbstractTableModel):
    def __init__(self, right_header, parent):
        super().__init__(parent)
        self.headers = tr("Current"), right_header
        self.rows = []

    def compare(self, before, after):
        left, right = list(_display_rows(before)), list(_display_rows(after))
        rows = []
        for op, i, j, k, end in SequenceMatcher(None, left, right).get_opcodes():
            rows.extend((a, b, op != "equal") for a, b in zip_longest(left[i:j], right[k:end]))
        self.beginResetModel()
        self.rows = rows
        self.endResetModel()

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.rows)

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else 2

    def headerData(self, section, orientation, role):
        if orientation == Qt.Horizontal and role == Qt.DisplayRole:
            return self.headers[section]
        return None

    def data(self, index, role):
        if not index.isValid():
            return None
        pair, column = self.rows[index.row()], index.column()
        entry, changed = pair[column], pair[2]
        if not entry:
            return None
        if role == Qt.DisplayRole:
            prefix = ("−  ", "+  ")[column] if changed else "    "
            return prefix + entry[0]
        if role == Qt.ToolTipRole:
            return entry[0]
        if role == Qt.ForegroundRole:
            if changed:
                return QColor(("#ffc48d", "#99e5ba")[column])
            if entry[1] == "menu":
                return QColor("#93ccff")
        if role == Qt.BackgroundRole and entry[1] == "menu":
            return QColor("#303842")
        return None


class Comparison(QWidget):
    """A visual before/after list and the exact JSON diff, including metadata."""

    def __init__(self, right_header):
        super().__init__()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.table = QTableView()
        self.rows = ComparisonRows(right_header, self)
        self.table.setModel(self.rows)
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(24)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.table.setShowGrid(False)
        self.table.setWordWrap(False)
        self.table.setSelectionBehavior(QTableView.SelectRows)
        layout.addWidget(self.table, 1)
        self.raw = QPlainTextEdit()
        self.raw.setReadOnly(True)
        self.raw.setLineWrapMode(QPlainTextEdit.NoWrap)
        layout.addWidget(self.raw, 1)
        self.raw.hide()
        self.toggle = QCheckBox(tr("Show raw JSON changes"))
        self.toggle.toggled.connect(self.raw.setVisible)
        self.toggle.toggled.connect(self.table.setHidden)
        layout.addWidget(self.toggle)

    def compare(self, before, after):
        text = transfer.difference(before, after)
        self.raw.setPlainText(text or tr("No changes"))
        self.rows.compare(before, after)
        self.table.scrollToTop()
        changed = next((i for i, row in enumerate(self.rows.rows) if row[2]), None)
        if changed is not None:
            self.table.scrollTo(self.rows.index(changed, 0), QTableView.PositionAtCenter)
        elif text:
            self.toggle.setChecked(True)
        return text


class TransferDialog(QDialog):
    def __init__(self, parent, current, incoming, *, restore=False):
        super().__init__(parent)
        self.current, self.incoming = current, incoming
        self.candidate = None
        self.setWindowTitle(tr("Review menu changes"))
        area = parent.screen().availableGeometry()
        self.resize(min(800, int(area.width() * .88)), min(670, int(area.height() * .85)))
        box = QVBoxLayout(self)
        self.whole = QCheckBox(tr("Replace the entire draft, including removed-menu settings"))
        self.whole.setChecked(restore)
        box.addWidget(self.whole)
        split = QSplitter(Qt.Vertical)
        box.addWidget(split, 1)
        self.tree = QTreeWidget()
        self.tree.setRootIsDecorated(False)
        self.tree.setHeaderLabels([tr("Incoming menu"), tr("Current"), tr("Action")])
        head = self.tree.header()
        head.setSectionResizeMode(0, QHeaderView.Stretch)
        self.tree.setColumnWidth(1, 160)
        self.tree.setColumnWidth(2, 146)
        split.addWidget(self.tree)
        self.rows = []
        for menu in incoming.menus:
            old = transfer.conflict(current, menu)
            row = QTreeWidgetItem([f"{menu.name} · {len(menu.items)}", old.name if old else "—"])
            row.setCheckState(0, Qt.Unchecked if old else Qt.Checked)
            self.tree.addTopLevelItem(row)
            choice = QComboBox()
            options = ("copy", "replace") if old else ("add",)
            for action in options:
                choice.addItem(tr(action.capitalize()), action)
            self.tree.setItemWidget(row, 2, choice)
            choice.currentIndexChanged.connect(lambda _index, node=row: self._select(node))
            self.rows.append((row, choice))
        self.review = Comparison(tr("Proposed draft"))
        self.diff = self.review.raw
        split.addWidget(self.review)
        split.setSizes([200, 300])
        self.summary = QLabel()
        self.summary.setWordWrap(True)
        box.addWidget(self.summary)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        self.apply = buttons.button(QDialogButtonBox.Ok)
        self.apply.setText(tr("Apply to draft"))
        buttons.button(QDialogButtonBox.Cancel).setText(tr("Cancel"))
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        box.addWidget(buttons)
        self.tree.itemChanged.connect(self.update_preview)
        self.whole.toggled.connect(self.update_preview)
        self.update_preview()

    def _select(self, row):
        row.setCheckState(0, Qt.Checked)
        self.update_preview()

    def update_preview(self, *_args):
        whole = self.whole.isChecked()
        self.tree.setEnabled(not whole)
        self.candidate = None
        self.apply.setEnabled(False)
        try:
            actions = [choice.currentData() if row.checkState(0) == Qt.Checked else "skip"
                       for row, choice in self.rows]
            after = deepcopy(self.incoming) if whole else transfer.merge(
                self.current, self.incoming, actions)
            after.validate()
            diff = self.review.compare(self.current, after)
        except ValueError as exc:
            self.review.hide()
            self.diff.clear()
            self.summary.setText(str(exc))
            return
        self.review.show()
        scripts = sum(row.kind == SCRIPT for menu in after.menus for row in flatten(menu.items))
        note = tr("{count} / {limit} menus · Save separately to write changes",
                  count=len(after.menus), limit=MAX_LISTS)
        if scripts:
            note += "\n" + tr("Review {count} script paths before running them.", count=scripts)
        self.summary.setText(note)
        self.candidate = after
        self.apply.setEnabled(bool(diff))
