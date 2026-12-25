"""The editor's searchable catalog and capacity-aware batch review."""
from __future__ import annotations

import os
from dataclasses import dataclass

from PySide6.QtCore import QAbstractListModel, QItemSelectionModel, QModelIndex, Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QComboBox, QHBoxLayout, QLabel, QLineEdit,
    QListView, QPushButton, QSizePolicy, QVBoxLayout, QWidget,
)

from coatmenu.core import catalog, hotkeys, preferences
from coatmenu.core.config import MAX_ITEMS_PER_LIST, MAX_LISTS
from coatmenu.core.menu_model import COMMAND, SCRIPT, MenuItem, flatten
from coatmenu.ui.strings import tr


@dataclass
class Entry:
    text: str
    cid: str
    label: str
    kind: str
    source: str = ""
    room: str = ""
    category: str = ""
    original: str = ""

    def __post_init__(self):
        self.names = (self.label + " " + self.original + " " + self.cid).casefold()
        self.keywords = " ".join((self.names, self.source, tr(self.source),
                                  self.room, self.category, self.text)).casefold()
        self.key = self.cid.lstrip("$")

    @property
    def available(self):
        return self.source != "unresolved"

    def item(self):
        if not self.available:
            raise ValueError("This tool has no matching native command")
        return MenuItem(label=self.label, kind=self.kind, cid=self.cid,
                        path=self.cid if self.kind == SCRIPT else "")

    def rank(self, words):
        """Prefer a prefix and then a literal match. Allow abbreviated names."""
        score = 0
        for word in words:
            if self.names.startswith(word):
                continue
            if word in self.keywords:
                score += 1
            elif len(word) >= 3:
                chars = iter(self.names)
                if not all(c in chars for c in word):
                    return None
                score += 2
            else:
                return None
        return score


class CatalogModel(QAbstractListModel):
    """Filtering reuses Entry instances. Qt only requests text for visible rows."""
    def __init__(self, parent):
        super().__init__(parent)
        self.entries = []
        self.favorites = set()

    def replace(self, entries, favorites):
        self.beginResetModel()
        self.entries, self.favorites = entries, favorites
        self.endResetModel()

    def rowCount(self, index=QModelIndex()):  # noqa: N802
        return 0 if index.isValid() else len(self.entries)

    def flags(self, index):
        if index.isValid() and not self.entries[index.row()].available:
            return Qt.NoItemFlags
        return super().flags(index)

    def data(self, index, role=Qt.DisplayRole):
        if not index.isValid() or not 0 <= index.row() < len(self.entries):
            return None
        entry = self.entries[index.row()]
        if role == Qt.DisplayRole:
            if not entry.available:
                return entry.text + "  ·  " + tr("No matching native tool")
            return ("★  " if entry.key in self.favorites else "") + entry.text
        if role == Qt.ToolTipRole:
            return " · ".join(s for s in (entry.label, entry.cid, tr(entry.source),
                                          entry.room, entry.category) if s)
        if role == Qt.ForegroundRole and not entry.available:
            return QColor("#a6a6a9")
        if role == Qt.ForegroundRole and entry.key in self.favorites:
            return QColor("#f4cf89")
        if role == Qt.UserRole:
            return entry.cid
        return None


class CatalogList(QListView):
    def __init__(self):
        super().__init__()
        self.setModel(CatalogModel(self))
        self.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.setTextElideMode(Qt.ElideRight)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setUniformItemSizes(True)

    def count(self):
        return self.model().rowCount()

    def select_row(self, number, extend=False):
        index = self.model().index(number, 0)
        flags = QItemSelectionModel.Select if extend else QItemSelectionModel.ClearAndSelect
        self.selectionModel().setCurrentIndex(index, flags | QItemSelectionModel.Rows)

    def setCurrentRow(self, number):  # noqa: N802
        self.select_row(number)

    def selected_entries(self):
        entries = self.model().entries
        return [entries[i] for i in sorted(index.row() for index in self.selectedIndexes())
                if entries[i].available]


def _compact(combo):
    combo.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
    combo.setMinimumContentsLength(4)
    combo.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
    return combo


class SourcePanel:
    def _build_sources_panel(self) -> QWidget:
        panel = QWidget()
        box = QVBoxLayout(panel)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(5)
        top = QHBoxLayout()
        self._source_kind = _compact(QComboBox())
        self._source_kind.addItems([tr(name) for name in
                                    ("3DCoat commands", "My tools", "Scripts", "Favorites", "Recent")])
        self._source_kind.currentIndexChanged.connect(self.reload_sources)
        top.addWidget(self._source_kind, 1)
        self._favorite = QPushButton("☆")
        self._favorite.clicked.connect(self.toggle_favorite)
        self._favorite.setToolTip(tr("Add to favorites"))
        top.addWidget(self._favorite)
        refresh = QPushButton(tr("Refresh"))
        refresh.clicked.connect(self.refresh_catalog)
        top.addWidget(refresh)
        box.addLayout(top)
        self._search = QLineEdit()
        self._search.setClearButtonEnabled(True)
        self._search.setPlaceholderText(tr("Search by name, ID, room or source"))
        self._search.textChanged.connect(self._filter_sources)
        box.addWidget(self._search)
        filters = QHBoxLayout()
        self._filters = []
        for key, title in (("room", "All rooms"), ("category", "All categories"),
                           ("source", "All sources")):
            combo = _compact(QComboBox())
            combo.currentIndexChanged.connect(self._filter_sources)
            filters.addWidget(combo, 1)
            self._filters.append((combo, key, title))
        box.addLayout(filters)
        self._source_list = CatalogList()
        self._source_list.doubleClicked.connect(lambda _index: self.add_source_item())
        self._source_list.selectionModel().selectionChanged.connect(self._favorite_label)
        box.addWidget(self._source_list, 1)

        self._target_label = QLabel()
        self._target_label.setTextFormat(Qt.PlainText)
        self._target_label.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        box.addWidget(self._target_label)
        actions = QHBoxLayout()
        self._add_selected = QPushButton(tr("Add selected"))
        self._add_selected.clicked.connect(self.add_source_item)
        self._add_selected.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        actions.addWidget(self._add_selected, 1)
        self._add_all = QPushButton(tr("Add all ({count})", count=0))
        self._add_all.clicked.connect(self.add_all_sources)
        actions.addWidget(self._add_all)
        box.addLayout(actions)

        self._review = QWidget()
        review = QVBoxLayout(self._review)
        review.setContentsMargins(0, 2, 0, 0)
        self._summary = QLabel()
        self._summary.setWordWrap(True)
        self._summary.setTextFormat(Qt.PlainText)
        review.addWidget(self._summary)
        self._skip = QCheckBox(tr("Skip duplicates"))
        self._skip.toggled.connect(self._review_batch)
        review.addWidget(self._skip)
        buttons = QHBoxLayout()
        self._confirm = QPushButton(tr("Confirm"))
        self._confirm.clicked.connect(self.confirm_batch)
        buttons.addWidget(self._confirm)
        cancel = QPushButton(tr("Cancel"))
        cancel.clicked.connect(self._cancel_batch)
        buttons.addWidget(cancel)
        review.addLayout(buttons)
        box.addWidget(self._review)
        self._cancel_batch()
        return panel

    def refresh_catalog(self):
        catalog.refresh()
        hotkeys.clear_cache()
        self.reload_sources()
        self._bindings = self._read_bindings()
        self._menu_combo.setToolTip(self._bindings_tooltip())
        self._update_menu_label()

    def reload_sources(self):
        kind = self._source_kind.currentIndex()
        labels = catalog.localized_labels(preferences.language())
        if kind == 0:
            data = catalog.read_all_commands()
        elif kind == 1:
            data = catalog.read_my_tools()
        elif kind == 2:
            data = catalog.read_script_commands()
        else:
            unique = {entry.cid.lstrip("$"): entry for entry in
                      (*catalog.read_all_commands(), *catalog.read_my_tools(), *catalog.read_script_commands())
                       if entry.source != "unresolved"}
            keys = preferences.ids("favorites" if kind == 3 else "recent")
            data = [unique[key] for key in keys if key in unique]
        self._source_rows = []
        for entry in data:
            label = labels.get(entry.cid.lstrip("$")) or entry.label
            item_kind = SCRIPT if entry.source == "script" else COMMAND
            display = label if label == entry.cid or item_kind == SCRIPT else f"{label}   ·   {entry.cid}"
            self._source_rows.append(Entry(display, entry.cid, os.path.basename(entry.cid)
                                           if item_kind == SCRIPT else label, item_kind,
                                           entry.source, entry.room, entry.hint, entry.label))
        for combo, key, title in self._filters:
            old = combo.currentData()
            combo.blockSignals(True)
            combo.clear()
            combo.addItem(tr(title), "")
            for value in sorted({getattr(e, key) for e in self._source_rows} - {""}):
                combo.addItem(tr(value) if key == "source" else value, value)
            combo.setCurrentIndex(max(0, combo.findData(old)))
            combo.blockSignals(False)
        self._filter_sources()

    def _filter_sources(self):
        self._cancel_batch()
        words = self._search.text().casefold().split()
        filters = [(k, c.currentData()) for c, k, _ in self._filters if c.currentData()]
        favorites = set(preferences.ids("favorites"))
        ordered = self._source_kind.currentIndex() >= 3
        ranked = []
        for row in self._source_rows:
            if any(getattr(row, key) != val for key, val in filters):
                continue
            rank = row.rank(words)
            if rank is not None:
                ranked.append((rank, not ordered and row.key not in favorites, row))
        ranked.sort(key=lambda item: item[:2])
        self._source_list.model().replace([e for _, _, e in ranked], favorites)
        self._available_count = sum(e.available for _, _, e in ranked)
        self._add_all.setText(tr("Add all ({count})", count=self._available_count))
        self._favorite_label()
        self._update_target()

    def _favorite_label(self, *_args):
        selected = self._source_list.selected_entries()
        active = bool(selected and selected[0].key in self._source_list.model().favorites)
        self._favorite.setText("★" if active else "☆")
        self._favorite.setEnabled(bool(selected))
        self._favorite.setToolTip(tr("Remove from favorites" if active else "Add to favorites"))

    def toggle_favorite(self):
        favorites = preferences.ids("favorites")
        for entry in self._source_list.selected_entries():
            if entry.key in favorites:
                favorites.remove(entry.key)
            else:
                favorites.insert(0, entry.key)
        if not preferences.set_value("favorites", favorites):
            self.set_status(tr("Settings could not be saved"))
            return
        if self._source_kind.currentIndex() == 3:
            self.reload_sources()
        else:
            self._filter_sources()

    def _destination(self):
        current = self._tree.currentItem()
        if current is not None and self._is_group(current):
            return current
        return self._tree.invisibleRootItem()

    def _update_target(self):
        self._cancel_batch()
        menu = self.current_menu
        parent = self._destination()
        left = MAX_ITEMS_PER_LIST - parent.childCount()
        name = parent.text(0) or (menu.name if menu else tr("No menu"))
        text = tr("{target} · {left} rows left", target=name, left=left)
        self._target_label.setText(text)
        self._target_label.setToolTip(text)
        short = name if len(name) <= 18 else name[:16] + "…"
        self._add_selected.setText(tr("Add to {target}", target=short).replace("&", "&&"))
        enabled = bool(menu and not self._config.dropped_entries and getattr(self, "_available_count", 0))
        self._add_selected.setEnabled(enabled)
        self._add_all.setEnabled(enabled)

    def add_source_item(self):
        entries = self._source_list.selected_entries()
        if not entries:
            self.set_status(tr("Pick something on the right"))
            return
        if len(entries) > 1 or not self._can_insert(self._destination()):
            self._start_batch(entries)
        else:
            self._insert_entries(entries)

    def add_all_sources(self):
        self._start_batch(self._source_list.model().entries)

    def _start_batch(self, entries):
        entries = [entry for entry in entries if entry.available]
        if not entries or self.current_menu is None or not self._can_edit():
            self.set_status(tr("Nothing to add"))
            return
        self._batch = list(entries)
        self._skip.setChecked(True)
        self._review_batch()
        self._review.show()

    def _cancel_batch(self):
        self._batch = []
        self._review.hide()

    def _review_batch(self):
        if not self._batch:
            return []
        parent = self._destination()
        left = MAX_ITEMS_PER_LIST - parent.childCount()
        existing = [self._item_from_node(parent.child(i)) for i in range(parent.childCount())]
        seen = {(item.kind, item.cid.lstrip("$")) for item in flatten(existing) if not item.cmds}
        duplicate_names = []
        entries, duplicates = [], 0
        for entry in self._batch:
            if (entry.kind, entry.key) in seen:
                duplicates += 1
                duplicate_names.append(entry.label)
                if self._skip.isChecked():
                    continue
            seen.add((entry.kind, entry.key))
            entries.append(entry)
        info = tr("{count} selected · {duplicates} duplicates · {left} free",
                  count=len(self._batch), duplicates=duplicates, left=left)
        self._summary.setToolTip("\n".join(duplicate_names))
        if duplicates:
            info += "\n" + ", ".join(duplicate_names[:4]) + ("…" if duplicates > 4 else "")
        self._summary.setText(info)
        self._skip.setVisible(bool(duplicates))
        extra = max(0, len(entries) - left)
        required = (extra + MAX_ITEMS_PER_LIST - 1) // MAX_ITEMS_PER_LIST
        self._confirm.setText(tr("Split into menus" if required else "Confirm") + f" ({len(entries)})")
        self._confirm.setEnabled(bool(entries) and len(self._config.menus) + required <= MAX_LISTS)
        if required:
            slots = MAX_LISTS - len(self._config.menus)
            self._summary.setText(info + "\n" + tr("Requires {count} new menus · {slots} free",
                                                   count=required, slots=slots))
        return entries

    def confirm_batch(self):
        entries = self._review_batch()
        if not entries or not self._confirm.isEnabled():
            return
        self._cancel_batch()
        self._insert_entries(entries)

    def _insert_entries(self, entries):
        self._flush_drop()
        parent = self._destination()
        left = MAX_ITEMS_PER_LIST - parent.childCount()
        overflow = entries[left:]
        extra = (len(overflow) + MAX_ITEMS_PER_LIST - 1) // MAX_ITEMS_PER_LIST
        if not self._can_edit(new_menus=extra):
            return
        parent.addChildren([self._node_for(e.item()) for e in entries[:left]])
        parent.setExpanded(True)
        if overflow:
            self.collect()
            base = self.current_menu.name
            for i in range(0, len(overflow), MAX_ITEMS_PER_LIST):
                menu = self._config.add_menu(base)
                menu.items = [e.item() for e in overflow[i:i + MAX_ITEMS_PER_LIST]]
            self.reload_menus()
        self._mark_dirty()
        self.set_status(tr("Added {count} rows", count=len(entries)))
