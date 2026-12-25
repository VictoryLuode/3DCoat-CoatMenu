"""
CoatMenu - the configuration editor.

A frameless, draggable panel (not a system window: no title bar, no taskbar
entry) that edits the same JSON the overlay reads:

* top row   - which list you are editing, plus new/rename/delete/reorder
* left      - the list's rows as a tree: drag to reorder, double-click to rename,
              submenus nest
* right     - the source catalog: 3DCoat commands, CustomMenu entries, scripts
* footer    - add submenu/header/separator, import/export, save & apply

Saving goes through ``core.menus.save_config``, which rewrites the launcher
scripts, the menu XML and (in a running 3DCoat) the menu items themselves.
"""
from __future__ import annotations

import json
from copy import deepcopy
import os
import re

from PySide6.QtCore import QEvent, QPoint, QRectF, QSize, Qt, QTimer
from PySide6.QtGui import QBrush, QColor, QGuiApplication, QPainter, QPen
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMenu,
    QPushButton,
    QSizePolicy,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from coatmenu.core import bindings as bindings_mod
from coatmenu.core import menus, menus_registry, paths, preferences, presets, storage
from coatmenu.core.config import (MAX_ITEMS_PER_LIST, MAX_LISTS, MenuConfig, Menu,
                                   item_to_json, preset_family)
from coatmenu.core.log import log
from coatmenu.core.menu_model import (
    COMMAND,
    EXPAND_AUTO,
    EXPAND_LABELS,
    EXPAND_MODES,
    EXPAND_PIE,
    HEADER,
    PIE,
    SCRIPT,
    SEPARATOR,
    SUBMENU,
    POSITION_AUTO,
    POSITION_LABELS,
    POSITION_MODES,
    MenuItem,
)
from coatmenu.ui import cursor as cursor_tool
from coatmenu.ui import system
from coatmenu.ui import strings, theme
from coatmenu.ui.file_actions import FileActions
from coatmenu.ui.library import SourcePanel
from coatmenu.ui.options import EditorOptions
from coatmenu.ui.strings import tr

ROLE_KIND = Qt.UserRole + 1
ROLE_CID = Qt.UserRole + 2
ROLE_CMDS = Qt.UserRole + 3
ROLE_EXPAND = Qt.UserRole + 5
ROLE_POSITION = Qt.UserRole + 6
ROLE_EXTRA = Qt.UserRole + 7

_TITLE_ROW_HEIGHT = 30
# Submenu labels we generate carry a row count ("Shade  (3)"); it belongs in the
# menu, not in a list name.
_COUNT_SUFFIX = re.compile(r"\s*\(\d+\)\s*$")


def _menu_name_from(label: str) -> str:
    """The menu name a promoted submenu should get: its label, minus the count."""
    name = _COUNT_SUFFIX.sub("", (label or "").strip()).strip()
    return name or "Menu"

# The editor is mostly tree + catalog list, so it wants room: twice the original
# panel, capped to whatever screen it lands on (3DCoat is usually full-screen).
EDITOR_SIZE = QSize(1240, 840)


def _pointer_area():
    """Available area of the screen the pointer is on (None when we cannot tell).

    The primary screen is not always the one 3DCoat runs on: with a second monitor
    the panel would be sized, centred and clamped for the wrong screen.
    """
    try:
        from PySide6.QtGui import QCursor

        screen = QGuiApplication.screenAt(QCursor.pos()) or QGuiApplication.primaryScreen()
        return screen.availableGeometry()
    except Exception:
        return None


def _fit_to_screen(wanted: QSize) -> QSize:
    """*wanted* shrunk to fit the available screen area, if it does not."""
    area = _pointer_area()
    if area is None:
        return wanted
    return QSize(min(wanted.width(), int(area.width() * 0.95)),
                 min(wanted.height(), int(area.height() * 0.95)))


def _css() -> str:
    """Dark styling that matches the overlay (3DCoat's chrome is dark too)."""
    # The panel's own background and border are painted in paintEvent: a plain
    # QWidget never draws a stylesheet background, which is why the panel used to
    # look transparent outside the child widgets.
    return """
    QCheckBox, QLabel { color: rgb(224, 224, 224); font-size: 9pt; }
    QLabel#coatmenuTitle { color: rgb(144, 202, 249); font-weight: bold; }
    QLabel#coatmenuHint { color: #b4bcc6; }
    QPushButton {
        color: rgb(228, 228, 228); background: rgba(64, 66, 70, 255);
        border: 1px solid rgba(96, 98, 104, 255); border-radius: 4px;
        padding: 3px 8px; font-size: 9pt;
    }
    QPushButton:hover { background: rgba(80, 84, 92, 255); }
    QPushButton:pressed { background: rgba(58, 106, 160, 255); }
    QPushButton#coatmenuPrimary {
        background: rgba(58, 106, 160, 255); border-color: rgba(96, 150, 200, 255);
        font-weight: bold;
    }
    QPushButton#coatmenuPrimary:hover { background: rgba(70, 122, 180, 255); }
    QPushButton#coatmenuClose { padding: 1px 7px; }
    QLineEdit, QComboBox, QPlainTextEdit {
        color: rgb(228, 228, 228); background: rgba(32, 32, 34, 255);
        border: 1px solid rgba(96, 98, 104, 255); border-radius: 4px; padding: 2px 5px;
        font-size: 9pt;
    }
    QDialog, QMenu { background: #2a2b2e; color: #e4e4e5; }
    QMenu::item { padding: 5px 22px; }
    QMenu::item:selected { background: #3a6aa0; }
    QMenu::item:disabled, QPushButton:disabled { color: #95979c; }
    QMenu::separator { height: 1px; background: #53565b; margin: 4px 8px; }
    QTreeWidget::item, QListView::item { padding: 3px 2px; }
    QTreeWidget::item:hover, QListView::item:hover { background: #343e4b; }
    QComboBox QAbstractItemView { background: #252629; color: #e7e8ea; }
    QScrollBar:horizontal { height: 10px; background: #27282b; }
    QScrollBar::handle:horizontal { background: #595c62; min-width: 22px; border-radius: 4px; }
    QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal { width: 0; }
    QScrollBar:vertical { width: 10px; background: #27282b; }
    QScrollBar::handle:vertical { background: #595c62; min-height: 22px; border-radius: 4px; }
    QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }
    QTreeWidget, QListView, QTableView {
        color: rgb(228, 228, 228); background: rgba(32, 32, 34, 255);
        border: 1px solid rgba(85, 85, 85, 255); border-radius: 4px;
        font-size: 9pt; outline: none;
    }
    QTreeWidget::item:selected, QListView::item:selected, QTableView::item:selected {
        background: rgba(58, 106, 160, 255); color: white;
    }
    QHeaderView::section {
        color: rgb(200, 200, 200); background: rgba(52, 52, 54, 255);
        border: none; padding: 2px 5px; font-size: 9pt;
    }
    """


class _CursorLayer(QWidget):
    """Transparent, click-through child that draws the pointer.

    The arrow cannot live in the panel's own paintEvent: Qt paints child widgets
    *after* their parent, so the tree/list widgets would cover the arrow exactly
    when the user is pointing at a row.
    """

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WA_NoSystemBackground, True)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self._position: QPoint | None = None

    def set_position(self, position: QPoint | None) -> None:
        if position == self._position:
            return
        self._position = position
        self.update()

    def paintEvent(self, _event) -> None:  # noqa: N802
        painter = QPainter(self)
        try:
            painter.setRenderHint(QPainter.Antialiasing, True)
            cursor_tool.draw(painter, self._position)
        except Exception:
            log("editor cursor layer failed", exc=True)
        finally:
            painter.end()


class CoatMenuEditor(SourcePanel, FileActions, EditorOptions, QWidget):
    """Frameless editor panel (one per process)."""

    MAX_UNDO = 30

    def __init__(self, config: MenuConfig | None = None) -> None:
        super().__init__(None)
        self._language = strings.refresh()
        self._explicit_config = config is not None
        self._revision = storage.revision(paths.config_path()) if config is not None else None
        self._config = deepcopy(config) if config is not None else MenuConfig()
        self._drop_timer = QTimer(self)
        self._drop_timer.setSingleShot(True)
        self._drop_timer.timeout.connect(self._flush_drop)
        self._pending_drop = False
        self._sync_pending = False
        self._preview_timer = QTimer(self)
        self._preview_timer.setSingleShot(True)
        self._preview_timer.timeout.connect(self._refresh_preview)
        self._index = 0
        self._source_rows = []
        self._drag_offset: QPoint | None = None
        self._dirty = False
        self._preview = None
        self._preview_links = {}
        self._selecting_preview = False
        self._title_label: QLabel | None = None
        self._undo: list[str] = []
        self._redo: list[str] = []
        self._baseline: str | None = self._state()  # what the file on disk holds
        self._push_state()  # the starting point Ctrl+Z comes back to

        self.setObjectName("coatmenuEditor")
        self.setWindowTitle("CoatMenu")
        self.setWindowFlags(
            Qt.Tool | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.NoDropShadowWindowHint
        )
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WA_ShowWithoutActivating, True)
        self.setStyleSheet(_css())
        self.resize(_fit_to_screen(EDITOR_SIZE))

        # The drawn pointer has to follow the real one even while it sits still
        # (3DCoat shows nothing at all in brush mode) - so poll for it rather than
        # relying on mouse-move events, which the child widgets swallow anyway.
        self._cursor_timer = QTimer(self)
        self._cursor_timer.setInterval(theme.CURSOR_POLL_MS)
        self._cursor_timer.timeout.connect(self._sync_cursor)

        self._outer = QVBoxLayout(self)
        self._outer.setContentsMargins(0, 0, 0, 0)
        self._build()

        # Above every child widget, click-through, so the arrow is never covered.
        self._cursor_layer = _CursorLayer(self)
        self._cursor_layer.setGeometry(self.rect())
        self._cursor_layer.raise_()

    # ------------------------------------------------------------------
    # construction
    # ------------------------------------------------------------------

    def _change_language(self, code):
        if not preferences.set_value("language", code):
            self.set_status(tr("Settings could not be saved"))
            return
        self._retranslate()

    def _retranslate(self):
        self._flush_drop()
        self._language = strings.refresh()
        query, source = self._search.text(), self._source_kind.currentIndex()
        name = self._new_name.text()
        self._content.hide()
        self._content.deleteLater()
        self._outer.removeWidget(self._content)
        self._build()
        self._cursor_layer.raise_()
        self._new_name.setText(name)
        self.reload_menus()
        self._source_kind.setCurrentIndex(source)
        self.reload_sources()
        self._search.setText(query)
        self._refresh_title()

    def _build(self) -> None:
        self._content = QWidget()
        self._outer.addWidget(self._content)
        root = QVBoxLayout(self._content)
        root.setContentsMargins(10, 8, 10, 10)
        root.setSpacing(8)

        root.addLayout(self._build_title_row())
        root.addLayout(self._build_list_row())

        body = QHBoxLayout()
        body.setSpacing(10)
        body.addWidget(self._build_items_panel(), 3)
        body.addWidget(self._build_sources_panel(), 2)
        root.addLayout(body, 1)

        root.addLayout(self._build_footer())
        self._tree.setUniformRowHeights(False)
        self._tree.setTextElideMode(Qt.ElideMiddle)

    def _mark_dirty(self) -> None:
        """Flag un-saved edits, show it in the title strip, and bank an undo point.

        Every edit already calls this, which is why the undo history is hung here
        instead of at a dozen call sites: one place to keep right.
        """
        self._drop_timer.stop()
        self._pending_drop = False
        if self._config.dropped_entries:
            self._show_issue()
            return
        self.collect()
        self._push_state()
        self._dirty = self._state() != self._baseline
        self._refresh_title()
        self._refresh_columns()
        self._update_target()
        self._update_menu_label()
        self._schedule_preview()

    def _refresh_title(self) -> None:
        label = getattr(self, "_title_label", None)
        if label is not None:
            label.setText(tr("CoatMenu \u2014 Editor") + ("  *" if self._dirty else ""))

    def _build_title_row(self) -> QHBoxLayout:
        row = QHBoxLayout()
        row.setSpacing(8)
        title = QLabel(tr("CoatMenu \u2014 Editor"))
        title.setObjectName("coatmenuTitle")
        self._title_label = title
        row.addWidget(title)
        self._status = QLabel("")
        self._status.setObjectName("coatmenuHint")
        self._status.setTextFormat(Qt.PlainText)
        self._status.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        row.addWidget(self._status, 1)
        for label, callback in (("Undo", self.undo), ("Redo", self.redo)):
            button = QPushButton(tr(label))
            button.clicked.connect(callback)
            row.addWidget(button)
        row.addWidget(self._options_button())
        close = QPushButton("×")
        close.setObjectName("coatmenuClose")
        close.setFixedHeight(_TITLE_ROW_HEIGHT - 10)
        close.clicked.connect(self.close_editor)
        row.addWidget(close)
        return row

    def _build_list_row(self) -> QHBoxLayout:
        row = QHBoxLayout()
        row.setSpacing(6)
        row.addWidget(QLabel(tr("Menu")))
        self._menu_combo = QComboBox()
        self._menu_combo.setMinimumWidth(130)
        self._menu_combo.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self._menu_combo.setMaximumWidth(340)
        self._menu_combo.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self._menu_combo.currentIndexChanged.connect(self.select_menu)
        row.addWidget(self._menu_combo, 3)

        self._new_name = QLineEdit()
        self._new_name.setPlaceholderText(tr("new menu name"))
        self._new_name.setMaximumWidth(190)
        self._new_name.returnPressed.connect(self.add_menu)
        row.addWidget(self._new_name, 2)

        # One button for "make a new menu": a blank one, or a shipped list back.
        # Two entry points side by side would just be more buttons on this row.
        self._new_button = QPushButton(tr("+ New"))
        self._new_menu = QMenu(self._new_button)
        self._new_button.setMenu(self._new_menu)
        self._new_button.setToolTip(tr("A new empty menu, or a built-in list back"))
        row.addWidget(self._new_button)

        for label, slot in (
            ("Rename", self.rename_menu),
            ("Delete", self.remove_menu),
            ("\u25b2", lambda: self.move_menu(-1)),
            ("\u25bc", lambda: self.move_menu(1)),
        ):
            button = QPushButton(tr(label).replace("&", "&&"))
            button.clicked.connect(slot)
            row.addWidget(button)

        self._mode_combo = QComboBox()
        self._mode_combo.addItems([tr("List"), tr("Pie")])
        self._mode_combo.setToolTip(tr("How this menu opens: rows (List), or a radial Pie"))
        self._mode_combo.currentIndexChanged.connect(self.set_mode_from_combo)
        row.addWidget(QLabel(tr("Mode")))
        row.addWidget(self._mode_combo)
        self._room_button = QPushButton(tr("Rooms"))
        self._room_button.clicked.connect(self.edit_rooms)
        row.addWidget(self._room_button)
        row.addStretch(1)
        return row

    def _sync_mode_combo(self) -> None:
        target = self.current_menu
        index = 1 if (target is not None and target.mode == "pie") else 0
        self._mode_combo.blockSignals(True)
        self._mode_combo.setCurrentIndex(index)
        self._mode_combo.blockSignals(False)

    def set_mode_from_combo(self, index: int) -> None:
        """Stage the layout choice as one undoable edit."""
        target = self.current_menu
        if target is None or index < 0:
            return
        mode = "pie" if index == 1 else "list"
        if mode == target.mode:
            return
        if not self._can_edit():
            self._sync_mode_combo()
            return
        self._config.set_mode(target, mode)
        self._mark_dirty()
        self.set_status(tr("{name} opens as {mode}", name=target.name, mode=tr(mode.title())))

    def _build_items_panel(self) -> QWidget:
        panel = QWidget()
        box = QVBoxLayout(panel)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(4)
        hint = QLabel(tr("Rows \u2014 drag to reorder, double-click to rename"))
        hint.setToolTip(tr("Set how a submenu opens and where a pie slot appears."))
        box.addWidget(hint)
        self._warnings = QLabel()
        self._warnings.setTextFormat(Qt.PlainText)
        self._warnings.setStyleSheet("color: #f2bc75;")
        self._warnings.hide()
        box.addWidget(self._warnings)

        self._tree = QTreeWidget()
        self._tree.setHeaderLabels([tr("Row"), tr("Expand"), tr("Position")])
        self._tree.setHeaderHidden(False)
        self._tree.setSelectionMode(QAbstractItemView.SingleSelection)
        self._tree.setDragDropMode(QAbstractItemView.InternalMove)
        self._tree.setDefaultDropAction(Qt.MoveAction)
        self._tree.setEditTriggers(QAbstractItemView.DoubleClicked | QAbstractItemView.EditKeyPressed)
        self._tree.setIndentation(14)
        # Row takes whatever is left, the two control columns keep a fixed width -
        # otherwise the tree ends mid-panel with a band of dead space to its right.
        header = self._tree.header()
        header.setStretchLastSection(False)
        header.setSectionResizeMode(0, QHeaderView.Stretch)
        header.setSectionResizeMode(1, QHeaderView.Fixed)
        header.setSectionResizeMode(2, QHeaderView.Fixed)
        self._tree.setColumnWidth(1, 88)
        self._tree.setColumnWidth(2, 108)
        self._tree.itemChanged.connect(self._on_item_changed)
        self._tree.setContextMenuPolicy(Qt.CustomContextMenu)
        self._tree.customContextMenuRequested.connect(self._show_row_menu)
        model = self._tree.model()
        for signal in (model.rowsMoved, model.rowsInserted, model.rowsRemoved):
            signal.connect(self._after_drop)
        self._tree.currentItemChanged.connect(self._selection_changed)
        box.addWidget(self._tree, 1)
        return panel

    def _after_drop(self, *_args) -> None:
        if not self._tree.signalsBlocked():
            # A Qt internal move may emit remove + insert, or a single move.
            self._pending_drop = True
            self._drop_timer.start(0)

    def _flush_drop(self) -> None:
        if not self._pending_drop:
            return
        self._pending_drop = False
        self._drop_timer.stop()
        try:
            self._check_drop(self._tree.invisibleRootItem())
        except ValueError as exc:
            self.refresh_tree()  # the previous model is still intact
            self.set_status(str(exc))
            return
        self._mark_dirty()

    def _check_drop(self, parent) -> None:
        if parent.childCount() > MAX_ITEMS_PER_LIST:
            raise ValueError(tr("Move cancelled. A level holds {limit} rows.", limit=MAX_ITEMS_PER_LIST))
        for index in range(parent.childCount()):
            node = parent.child(index)
            if node.childCount():
                if node.data(0, ROLE_KIND) != SUBMENU:
                    raise ValueError("Only groups can contain other rows")
                self._check_drop(node)

    def _show_issue(self):
        detail = self._config.load_issue
        message = tr("Read-only. Export the original file to recover every row.")
        self.set_status(f"{message} · {detail}" if detail else message)

    def _can_edit(self, *, new_menus=0) -> bool:
        if self._config.dropped_entries:
            self._show_issue()
            return False
        if len(self._config.menus) + new_menus > MAX_LISTS:
            self.set_status(tr("Menu limit {limit}. Free a menu slot or export first.", limit=MAX_LISTS))
            return False
        return True

    def _can_insert(self, parent=None, *, count=1, target=None) -> bool:
        if not self._can_edit() or self.current_menu is None:
            return False
        if target is not None:
            used = len(target.items)
        else:
            used = parent.childCount() if parent is not None else self._tree.topLevelItemCount()
        if count > MAX_ITEMS_PER_LIST - used:
            self.set_status(tr("Only {count} rows left. Split into another menu.", count=MAX_ITEMS_PER_LIST - used))
            return False
        return True

    def _build_footer(self) -> QHBoxLayout:
        row = QHBoxLayout()
        row.setSpacing(6)
        for label, slot in (
            ("+ Submenu", self.add_submenu),
            ("+ Header", self.add_header),
            ("+ Separator", self.add_separator),
            ("Remove row", self.remove_row),
            ("Promote", self.promote_submenu),
        ):
            button = QPushButton(tr(label).replace("&", "&&"))
            button.clicked.connect(slot)
            row.addWidget(button)
        row.addStretch(1)
        for label, slot in (
            ("Preview", self.preview_menu),
            ("Import", self.import_config),
            ("Export", self.export_config),
            ("Save & apply", self.save),
        ):
            button = QPushButton(tr(label).replace("&", "&&"))
            if label == "Preview":
                self._preview_button = button
                button.installEventFilter(self)
                button.setToolTip(tr("Click to preview. With this button focused, use arrows, digits and Enter. Esc closes the preview."))
            if label.startswith("Save"):
                self._save_button = button
                button.setObjectName("coatmenuPrimary")
            if label == "Export":
                file_menu = QMenu(button)
                file_menu.addAction(tr("Export current menu")).triggered.connect(
                    lambda: self.export_config(single=True))
                file_menu.addAction(tr("Export all menus")).triggered.connect(
                    lambda: self.export_config())
                button.setMenu(file_menu)
            else:
                button.clicked.connect(slot)
            row.addWidget(button)
        return row

    # ------------------------------------------------------------------
    # painting
    # ------------------------------------------------------------------

    def paintEvent(self, _event) -> None:  # noqa: N802
        """Panel chrome.

        A plain QWidget draws neither a stylesheet background nor a border, and
        3DCoat may have hidden the system cursor (that part lives in
        ``_CursorLayer`` so child widgets cannot cover it).
        """
        painter = QPainter(self)
        try:
            painter.setRenderHint(QPainter.Antialiasing, True)

            rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
            painter.setPen(QPen(QColor(*theme.BORDER), theme.BORDER_WIDTH))
            painter.setBrush(QColor(*theme.BG))
            painter.drawRoundedRect(rect, theme.CORNER_RADIUS, theme.CORNER_RADIUS)

            # a hairline under the title strip, so the panel reads as a window
            separator_y = 6 + _TITLE_ROW_HEIGHT
            painter.setPen(QPen(QColor(*theme.SEPARATOR), 1))
            painter.drawLine(int(theme.PADDING * 1.5), separator_y,
                             self.width() - int(theme.PADDING * 1.5), separator_y)
        except Exception:
            log("editor.paintEvent failed", exc=True)
        finally:
            painter.end()

    def _sync_cursor(self) -> None:
        """Keep the drawn pointer in step with the real one."""
        try:
            if not self.isVisible():
                return
            if not system.foreground_is_current_process():
                # 3DCoat is no longer in front - step aside instead of floating
                # over whatever the user switched to.
                self.close_editor()
                return
            self._cursor_layer.set_position(cursor_tool.local_position(self))
        except Exception:
            pass

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._cursor_layer.setGeometry(self.rect())
        self._cursor_layer.raise_()

    # ------------------------------------------------------------------
    # window behaviour
    # ------------------------------------------------------------------

    def show_editor(self) -> None:
        """Refresh from the config and show (idempotent)."""
        # An explicitly injected config (tests, previews) is authoritative; only
        # the singleton reads back from disk - and it keeps un-saved edits, so
        # stepping aside (switching applications) never throws work away.
        if self._language != preferences.language():
            self._retranslate()
        self._flush_drop()
        if not self._explicit_config and not self._dirty:
            try:
                self._config, self._revision = menus.open_draft()
            except (ValueError, OSError) as exc:
                self._config = MenuConfig(dropped_entries=True, load_issue=str(exc))
            if self._state() != self._baseline:
                self._baseline = self._state()
                self._undo.clear()
                self._redo.clear()
                self._push_state()
        self.reload_menus()
        if not self.isVisible():
            self.reload_sources()
        if self._config.dropped_entries:
            self._show_issue()
        elif self._dirty:
            self.set_status("un-saved edits kept - press Save & apply")
        self.resize(_fit_to_screen(EDITOR_SIZE))
        self.center_on_screen()
        self.show()
        # Qt can adjust the frame size once the window is mapped; centring again in
        # the same event-loop turn keeps it exact without a visible jump.
        QTimer.singleShot(0, self.center_on_screen)
        self.raise_()
        self.setWindowOpacity(1.0)
        self._cursor_layer.setGeometry(self.rect())
        self._cursor_layer.raise_()
        self._cursor_timer.start()

    def center_on_screen(self) -> None:
        """Put the panel in the middle of the screen.

        The editor is opened from a menu entry, so there is no cursor position to
        anchor it to - and 3DCoat hides the pointer in brush mode anyway. The
        middle of the screen is the one place that is always easy to find.
        """
        area = _pointer_area()
        if area is None:
            return
        x = int(area.left() + (area.width() - self.width()) / 2)
        y = int(area.top() + (area.height() - self.height()) / 2)
        # A panel bigger than the screen would land off the top-left corner.
        self.move(max(area.left(), x), max(area.top(), y))

    def _clamp_to_screen(self) -> None:
        """Keep the panel on screen - at 1240px it can hang off the right edge."""
        area = _pointer_area()
        if area is None:
            return
        x = min(max(self.x(), area.left()), max(area.left(), area.right() - self.width()))
        y = min(max(self.y(), area.top()), max(area.top(), area.bottom() - self.height()))
        if (x, y) != (self.x(), self.y()):
            self.move(x, y)

    def close_editor(self) -> None:
        self._flush_drop()
        self._cursor_timer.stop()
        self._cursor_layer.set_position(None)
        self.close_preview()
        self.hide()

    # ------------------------------------------------------------------
    # live preview
    # ------------------------------------------------------------------

    def keyPressEvent(self, event) -> None:  # noqa: N802 (Qt naming)
        """Delete removes the selected row, Escape closes the editor, Ctrl+Z undoes."""
        try:
            # getattr: the tests drive this with a minimal stand-in event.
            modifiers = getattr(event, "modifiers", lambda: Qt.NoModifier)()
            if modifiers & Qt.ControlModifier:
                if event.key() == Qt.Key_S:
                    self.save()
                    return
                if event.key() in (Qt.Key_Z, Qt.Key_Y):
                    if event.key() == Qt.Key_Y or modifiers & Qt.ShiftModifier:
                        self.redo()
                    else:
                        self.undo()
                    return
            if event.key() == Qt.Key_Delete:
                self.remove_row()
                return
            if event.key() == Qt.Key_Escape:
                self.close_editor()
                return
        except Exception:
            log("editor.keyPressEvent failed", exc=True)
        super().keyPressEvent(event)

    # ------------------------------------------------------------------
    # undo / redo
    # ------------------------------------------------------------------

    def _state(self) -> str | None:
        """The config as a comparable string (None when it cannot be serialised)."""
        try:
            return json.dumps([self._config.dropped_entries, self._config.load_issue,
                               self._config.to_json()],
                              ensure_ascii=False, sort_keys=True)
        except Exception:
            return None

    def _push_state(self) -> None:
        """Remember the state *after* an edit.

        Hung off :meth:`_mark_dirty`, which every edit already calls, so there is
        no per-action bookkeeping to forget. Undo then means "drop the newest state
        and go back to the one before it".
        """
        state = self._state()
        if state is None:
            return
        if self._undo and self._undo[-1] == state:
            return
        self._undo.append(state)
        del self._undo[:-self.MAX_UNDO]
        self._redo.clear()

    def _restore(self, state: str) -> None:
        truncated, reason, payload = json.loads(state)
        restored = MenuConfig.from_json(payload)
        restored.load_issue = reason or restored.load_issue
        restored.dropped_entries |= truncated
        if not restored.dropped_entries:
            restored.validate()
        self._config = restored
        self._index = min(self._index, max(0, len(self._config.menus) - 1))
        self.reload_menus()
        # * means "differs from what is on disk" - undoing every edit brings you
        # back to the loaded state, which is not an un-saved change.
        self._dirty = state != self._baseline
        self._refresh_title()

    def undo(self) -> None:
        """Step back one edit (Ctrl+Z)."""
        self._flush_drop()
        if len(self._undo) < 2:
            self.set_status("Nothing to undo")
            return
        try:
            self._redo.append(self._undo.pop())
            self._restore(self._undo[-1])
        except Exception as exc:
            self.set_status(tr("Undo failed · {error}", error=exc))
            return
        self.set_status("Undid the last edit - Save & apply to keep it")

    def redo(self) -> None:
        """Step forward again (Ctrl+Shift+Z or Ctrl+Y)."""
        self._flush_drop()
        if not self._redo:
            self.set_status("Nothing to redo")
            return
        try:
            state = self._redo.pop()
            self._undo.append(state)
            self._restore(state)
        except Exception as exc:
            self.set_status(tr("Redo failed · {error}", error=exc))
            return
        self.set_status("Redid the edit - Save & apply to keep it")

    def preview_menu(self) -> None:
        """Interactive layout preview, separate from the real popup manager."""
        if self.current_menu is None:
            return
        from coatmenu.ui.popup import MenuPopup

        if self._preview is None:
            self._preview = MenuPopup()
            self._preview.set_preview_callbacks(self._preview_selected, self._preview_pinned)
        self._refresh_preview()
        self._preview_button.setFocus()
        self.set_status("Preview only · arrows, digits, Enter and Esc · drag a pie slot to pin it")

    def _schedule_preview(self):
        if self._preview is not None and self._preview.isVisible():
            self._preview_timer.start(0)

    def _refresh_preview(self):
        self._preview_timer.stop()
        panel, target = self._preview, self.current_menu
        if panel is None or target is None:
            self.close_preview()
            return
        from coatmenu.ui.popup import title_item, header

        rows = self.tree_to_items()
        self._preview_links = {}

        def link(parent, entries):
            for i, item in enumerate(entries):
                node = parent.child(i)
                self._preview_links[id(item)] = (node, item)
                link(node, item.children)

        link(self._tree.invisibleRootItem(), rows)
        panel.set_mode(target.mode)
        panel.set_title(target.name)
        if not rows:
            rows = [header(tr("Empty menu"))]
        panel.set_items(rows if target.mode == PIE else [title_item(target.name)] + rows)
        panel.show_at(self._preview_anchor())
        self._selection_changed()

    def _selection_changed(self, *_args):
        if hasattr(self, "_target_label"):
            self._update_target()
        panel = self._preview
        if self._selecting_preview or panel is None or not panel.isVisible():
            return
        current = self._tree.currentItem()
        for node, item in self._preview_links.values():
            if current is node and current is not None:
                panel.select_preview(item)
                break

    def _preview_selected(self, item):
        pair = self._preview_links.get(id(item))
        if not pair or self._preview_timer.isActive():
            return
        self._selecting_preview = True
        try:
            self._tree.setCurrentItem(pair[0])
            self._tree.scrollToItem(pair[0])
        finally:
            self._selecting_preview = False
        self.set_status(tr("Preview") + " · " + (item.path or " → ".join(item.cmds) or item.cid or item.label))

    def _preview_pinned(self, item, position):
        pair = self._preview_links.get(id(item))
        if pair and not self._preview_timer.isActive() and self._can_edit():
            combo = self._tree.itemWidget(pair[0], 2)
            if combo is not None:
                self._preview_selected(item)
                combo.setCurrentIndex(combo.findData(position))

    def eventFilter(self, obj, event):  # noqa: N802
        if (obj is getattr(self, "_preview_button", None)
                and event.type() == QEvent.KeyPress and self._preview is not None
                and self._preview.isVisible()):
            from coatmenu.ui import popup
            keys = {Qt.Key_Up: popup.VK_UP, Qt.Key_Down: popup.VK_DOWN,
                    Qt.Key_Left: popup.VK_LEFT, Qt.Key_Right: popup.VK_RIGHT,
                    Qt.Key_Return: popup.VK_RETURN, Qt.Key_Enter: popup.VK_RETURN,
                    Qt.Key_Escape: popup.VK_ESCAPE}
            key = event.key()
            vk = key if Qt.Key_1 <= key <= Qt.Key_9 else keys.get(key)
            if vk is not None:
                if not event.isAutoRepeat():
                    self._preview._handle_key(vk)
                return True
        return super().eventFilter(obj, event)

    def _preview_anchor(self) -> QPoint:
        area = _pointer_area()
        panel = self._preview
        x, y = self.x() + self.width() + 10, self.y() + 70
        if area is not None:
            if x + panel.width() > area.right():
                x = (self.x() - panel.width() - 10 if self.x() - area.left() >= panel.width()
                     else area.right() - panel.width() + 1)
            x = max(area.left(), x)
            y = max(area.top(), min(y, area.bottom() - panel.height() + 1))
        if panel._mode == PIE:
            x += panel.width() // 2
            y += panel.height() // 2
        return QPoint(int(x), int(y))

    def close_preview(self) -> None:
        self._preview_timer.stop()
        self._preview_links.clear()
        panel, self._preview = self._preview, None
        if panel is not None:
            panel.dismiss()
            panel.deleteLater()

    def mousePressEvent(self, event) -> None:  # noqa: N802
        # drag the panel by its title strip
        if event.position().y() <= _TITLE_ROW_HEIGHT:
            self._drag_offset = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
        else:
            self._drag_offset = None

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        if self._drag_offset is not None:
            self.move(event.globalPosition().toPoint() - self._drag_offset)

    def mouseReleaseEvent(self, _event) -> None:  # noqa: N802
        self._drag_offset = None

    # ------------------------------------------------------------------
    # list level
    # ------------------------------------------------------------------

    @property
    def current_menu(self) -> Menu | None:
        if 0 <= self._index < len(self._config.menus):
            return self._config.menus[self._index]
        return None

    def _update_menu_label(self):
        target = self.current_menu
        if target is None or self._index >= self._menu_combo.count():
            return
        key = self._bindings.for_menu(target.name)
        label = f"{target.name}  ({len(target.items)})"
        self._menu_combo.setItemText(self._index, label + ("  " + tr("Pie").lower() if target.mode == PIE else "")
                                     + (f"  [{key}]" if key else ""))

    def _read_bindings(self):
        return bindings_mod.describe(self._config)

    def reload_menus(self) -> None:
        # Read the bindings first: the editor is where a missing key or two lists
        # fighting over one key should become visible.
        self._bindings = self._read_bindings()
        self._menu_combo.blockSignals(True)
        self._menu_combo.clear()
        for lst in self._config.menus:
            key = self._bindings.for_menu(lst.name)
            shape = "  " + tr("Pie").lower() if lst.mode == PIE else ""
            self._menu_combo.addItem(
                f"{lst.name}  ({len(lst.items)})" + shape + (f"  [{key}]" if key else "")
            )
        self._index = min(self._index, max(0, len(self._config.menus) - 1))
        self._menu_combo.setCurrentIndex(self._index)
        self._menu_combo.blockSignals(False)
        self._menu_combo.setToolTip(self._bindings_tooltip())
        # A read-only tree still needs scrolling, expansion and selection for recovery.
        editable = not self._config.dropped_entries
        self._tree.setEnabled(bool(self._config.menus))
        self._tree.setDragDropMode(QAbstractItemView.InternalMove if editable
                                   else QAbstractItemView.NoDragDrop)
        self._mode_combo.setEnabled(editable and self._tree.isEnabled())
        self._save_button.setEnabled(not self._config.dropped_entries)
        self._new_button.setEnabled(not self._config.dropped_entries)
        self._update_room_label()
        self.refresh_tree()
        self._sync_mode_combo()
        self._rebuild_new_menu()
        self._schedule_preview()
        self.set_status("")
        if self._bindings.conflicts:
            self.set_status(tr("Hotkey clash") + " · " + "; ".join(self._bindings.conflicts))

    def _bindings_tooltip(self) -> str:
        """Keys per menu, plus any clashes - survives later status messages."""
        lines = [
            f"{lst.name}: {self._bindings.for_menu(lst.name) or tr('unbound - bind it in Preferences > Hotkeys')}"
            for lst in self._config.menus
        ]
        for name, entries in self._bindings.details.items():
            lines.extend(f"  {name} · {entry}" for entry in entries)
        lines.extend(tr("Legacy") + f" · {entry}" for entry in self._bindings.legacy)
        if self._bindings.conflicts:
            lines.append("")
            lines.extend(self._bindings.conflicts)
        return "\n".join(lines)

    def select_menu(self, which) -> None:
        """Select by index or an exact display name."""
        self._flush_drop()
        if isinstance(which, str):
            target = self._config.by_name(which)
            which = self._config.menus.index(target) if target in self._config.menus else -1
        if not 0 <= which < len(self._config.menus):
            return
        self._index = which
        # Keep the dropdown in step: callers select by name as well as by click. The
        # combo may not know about this menu yet (it is rebuilt by reload_menus), so
        # refresh it first rather than setting an index it does not have.
        if which >= self._menu_combo.count():
            self.reload_menus()
        self._menu_combo.blockSignals(True)
        self._menu_combo.setCurrentIndex(which)
        self._menu_combo.blockSignals(False)
        self.refresh_tree()
        self._sync_mode_combo()
        self._update_room_label()
        self._schedule_preview()

    def duplicate_menu(self) -> None:
        self._flush_drop()
        if self.current_menu is None or not self._can_edit(new_menus=1):
            return
        copied = deepcopy(self.current_menu)
        copied.name = self._config.unique_name(self._new_name.text().strip() or copied.name)
        copied.preset = copied.launcher = ""
        self._config.menus.insert(self._index + 1, copied)
        self._index += 1
        self._new_name.clear()
        self.reload_menus()
        self._mark_dirty()
        self.set_status(tr("Copied menu · {name}", name=copied.name))

    def add_menu(self) -> None:
        self._flush_drop()
        if not self._can_edit(new_menus=1):
            return
        name = self._new_name.text().strip()
        if not name:
            self.set_status("Type a name first")
            return
        lst = self._config.add_menu(name)
        self._new_name.clear()
        self._index = self._config.menus.index(lst)
        self.reload_menus()
        self._mark_dirty()
        self.set_status(tr("Added menu · {name}", name=lst.name))

    def preset_in_use(self, name: str) -> bool:
        """Whether a shipped list is already in the config (by name or by marker)."""
        if self._config.by_name(name) is not None:
            return True
        family = preset_family(presets.PRESET_MARKERS.get(name, ""))
        return any(preset_family(m.preset) == family for m in self._config.menus if m.preset)

    def add_builtin_menu(self, name: str) -> None:
        """Put one of the shipped lists back, built against the running 3D-Coat.

        The way back after Delete: deleting a built-in list is remembered so an
        install does not add it again, and this is what clears that memory.
        """
        self._flush_drop()
        if not self._can_edit(new_menus=1):
            return
        if self.preset_in_use(name):
            self.set_status(tr("Already present · {name}", name=name))
            return
        fresh = presets.build(name)
        if fresh is None:
            self.set_status("No native definitions for this preset" if name in presets.BUILTIN_LISTS
                            else f"'{name}' is not a built-in list")
            return
        self._config.menus.append(fresh)
        # Both keys, so a list remembered by name comes back as readily as one
        # remembered by its preset family.
        for key in (preset_family(fresh.preset), preset_family(fresh.name)):
            self._config.forget_removed(key)
        self._index = self._config.menus.index(fresh)
        self.reload_menus()
        self._mark_dirty()
        self.set_status(tr("Added built-in menu · {name}", name=fresh.name))

    def _rebuild_new_menu(self) -> None:
        """Refresh the '+ New' menu: a blank menu, then every shipped list."""
        menu = self._new_menu
        menu.clear()
        blank = menu.addAction(tr("New empty menu"))
        blank.triggered.connect(lambda _checked=False: self.add_menu())
        duplicate = menu.addAction(tr("Duplicate current menu"))
        duplicate.triggered.connect(self.duplicate_menu)
        duplicate.setEnabled(self.current_menu is not None)
        menu.addSeparator()
        menu.addAction(tr("Compare built-in menus")).triggered.connect(self.compare_builtins)
        heading = menu.addAction(tr("Built-in lists"))
        heading.setEnabled(False)
        for name in presets.BUILTIN_LISTS:
            in_use = self.preset_in_use(name)
            action = menu.addAction(f"    {name}" + ("    " + tr("(in your menus)") if in_use else ""))
            action.setEnabled(not in_use)
            action.triggered.connect(
                lambda _checked=False, preset_name=name: self.add_builtin_menu(preset_name)
            )

    def rename_menu(self) -> None:
        self._flush_drop()
        if not self._can_edit():
            return
        target = self.current_menu
        if target is None:
            return
        new_name = self._new_name.text().strip()
        if not new_name:
            self.set_status("Type the new name in the field, then Rename")
            return
        # A menu's id (and so its hotkey id) is built from its name, and 3DCoat's
        # bindings are keyed by that id - so a rename leaves a key behind. We never
        # write 3DCoat's hotkey file, so say it instead of silently losing the key.
        bindings = getattr(self, "_bindings", None)
        old_key = bindings.for_menu(target.name) if bindings else ""
        old_id = next(k for k, row in menus_registry.menu_ids(self._config) if row is target)
        self._config.rename_menu(target, new_name)
        self._new_name.clear()
        self.reload_menus()
        self._mark_dirty()
        note = tr("Renamed to {name}", name=target.name)
        new_id = next(k for k, row in menus_registry.menu_ids(self._config) if row is target)
        if old_key and old_id != new_id:
            note += " · " + tr("{key} no longer fires it. Reassign in 3DCoat Preferences > Hotkeys", key=old_key)
        self.set_status(note)

    def remove_menu(self) -> None:
        self._flush_drop()
        if not self._can_edit():
            return
        target = self.current_menu
        if target is None:
            return
        if not self._config.remove_menu(target):
            self.set_status("A config needs at least one menu")
            return
        self._index = max(0, self._index - 1)
        self.reload_menus()
        self._mark_dirty()
        self.set_status(tr("Removed menu · {name}", name=target.name))

    def move_menu(self, delta: int) -> None:
        self._flush_drop()
        if not self._can_edit():
            return
        target = self.current_menu
        if target is None:
            return
        if self._config.move_menu(target, delta):
            self._index = self._config.menus.index(target)
            self.reload_menus()
            self._mark_dirty()

    # ------------------------------------------------------------------
    # rows
    # ------------------------------------------------------------------

    def refresh_tree(self) -> None:
        self._drop_timer.stop()
        self._pending_drop = False
        self._tree.blockSignals(True)
        self._preview_links.clear()
        self._tree.clear()
        target = self.current_menu
        if target is not None:
            for item in target.items:
                self._tree.addTopLevelItem(self._node_for(item))
        self._tree.expandAll()
        self._tree.blockSignals(False)
        self._refresh_columns()
        self._update_target()

    def _node_for(self, item: MenuItem) -> QTreeWidgetItem:
        node = QTreeWidgetItem([self._label_for(item)])
        node.setData(0, ROLE_KIND, item.kind)
        node.setData(0, ROLE_CID, item.cid or item.path)
        node.setData(0, ROLE_EXPAND, item.expand)
        node.setData(0, ROLE_POSITION, item.position)
        node.setData(0, ROLE_EXTRA, json.dumps(item.extra, ensure_ascii=False))
        if item.cmds:
            node.setData(0, ROLE_CMDS, list(item.cmds))
            node.setToolTip(0, "runs in order: " + "  ->  ".join(item.cmds))
        elif item.path:
            node.setToolTip(0, item.path)
        elif item.cid:
            node.setToolTip(0, item.cid)
        flags = (node.flags() | Qt.ItemIsEditable) & ~Qt.ItemIsDropEnabled
        if item.kind == SEPARATOR or self._config.dropped_entries:
            flags &= ~Qt.ItemIsEditable
        if item.kind == SUBMENU or item.children:
            flags |= Qt.ItemIsDropEnabled
        node.setFlags(flags)
        if item.kind != SEPARATOR:
            node.setSizeHint(0, QSize(0, 24))
        for child in item.children:
            node.addChild(self._node_for(child))
        return node

    # -- the Expand column ---------------------------------------------------

    def _is_group(self, node: QTreeWidgetItem) -> bool:
        """Rows that can unfold: a submenu, or anything holding children."""
        if (node.data(0, ROLE_KIND) or COMMAND) == SUBMENU:
            return True
        return node.childCount() > 0

    def _expand_combo(self, node: QTreeWidgetItem) -> QComboBox:
        """A fresh combo for one row, wired to write back into the node."""
        combo = QComboBox()
        combo.setEnabled(not self._config.dropped_entries)
        for mode in EXPAND_MODES:
            combo.addItem(tr(EXPAND_LABELS[mode]), mode)
        current = node.data(0, ROLE_EXPAND) or EXPAND_AUTO
        index = combo.findData(current)
        combo.setCurrentIndex(index if index >= 0 else 0)
        combo.setToolTip(tr("Small groups open inline by default. Choose Panel or Pie for a separate submenu."))
        combo.currentIndexChanged.connect(
            lambda _i, n=node, c=combo: self._on_expand_changed(n, c))
        return combo

    def _on_expand_changed(self, node: QTreeWidgetItem, combo: QComboBox) -> None:
        mode = combo.currentData() or EXPAND_AUTO
        if node.data(0, ROLE_EXPAND) == mode:
            return
        node.setData(0, ROLE_EXPAND, mode)
        self.set_status(node.text(0) + " · " + tr(EXPAND_LABELS[mode]))

    def _position_combo(self, node: QTreeWidgetItem) -> QComboBox:
        """Compass picker for a pie row."""
        combo = QComboBox()
        combo.setEnabled(not self._config.dropped_entries)
        for spot in POSITION_MODES:
            combo.addItem(tr(POSITION_LABELS[spot]), spot)
        current = node.data(0, ROLE_POSITION) or POSITION_AUTO
        index = combo.findData(current)
        combo.setCurrentIndex(index if index >= 0 else 0)
        combo.setToolTip(tr("Position applies to slots of a pie. Drag a slot in Preview to pin it."))
        combo.currentIndexChanged.connect(
            lambda _i, n=node, c=combo: self._on_position_changed(n, c))
        return combo

    def _on_position_changed(self, node: QTreeWidgetItem, combo: QComboBox) -> None:
        spot = combo.currentData() or POSITION_AUTO
        if node.data(0, ROLE_POSITION) == spot:
            return
        node.setData(0, ROLE_POSITION, spot)
        self.set_status(node.text(0) + " · " + tr(POSITION_LABELS[spot]))

    def _refresh_columns(self) -> None:
        """Keep the Expand and Where controls in step with the tree.

        Called after a drop (a row can become a group) and after a rebuild, since
        the widgets do not survive ``clear()``. Where is only meaningful for a pie,
        so the column hides itself for a list.
        """
        menu = self.current_menu
        pie = bool(menu is not None and menu.mode == PIE)
        show_position = pie

        self._tree.blockSignals(True)
        try:
            stack = [self._tree.topLevelItem(i)
                     for i in range(self._tree.topLevelItemCount())]
            while stack:
                node = stack.pop()
                if node is None:
                    continue
                stack.extend(node.child(i) for i in range(node.childCount()))
                if self._is_group(node):
                    if self._tree.itemWidget(node, 1) is None:
                        self._tree.setItemWidget(node, 1, self._expand_combo(node))
                elif self._tree.itemWidget(node, 1) is not None:
                    self._tree.removeItemWidget(node, 1)

                radial = pie if node.parent() is None else node.parent().data(0, ROLE_EXPAND) == EXPAND_PIE
                if radial and node.data(0, ROLE_KIND) not in (SEPARATOR, HEADER):
                    show_position = True
                    if self._tree.itemWidget(node, 2) is None:
                        self._tree.setItemWidget(node, 2, self._position_combo(node))
                elif self._tree.itemWidget(node, 2) is not None:
                    self._tree.removeItemWidget(node, 2)
            self._tree.setColumnHidden(2, not show_position)
            self._mark_conflicts()
        finally:
            self._tree.blockSignals(False)

    def _mark_conflicts(self):
        """Warn on both sides of collisions. Labels and ids remain editable."""
        from collections import defaultdict
        actions, pins = defaultdict(list), defaultdict(list)
        warnings = []
        missing = 0
        stack = [self._tree.invisibleRootItem()]
        while stack:
            parent = stack.pop()
            for index in range(parent.childCount()):
                node = parent.child(index)
                if node.childCount():
                    stack.append(node)
                kind = node.data(0, ROLE_KIND)
                cid = node.data(0, ROLE_CID) or ""
                steps = node.data(0, ROLE_CMDS) or []
                tooltip = " → ".join(steps) if steps else cid
                node.setForeground(0, QBrush())
                combo = self._tree.itemWidget(node, 2)
                if combo:
                    combo.setStyleSheet("")
                    spot = node.data(0, ROLE_POSITION)
                    if spot and spot != POSITION_AUTO:
                        pins[id(parent), spot].append(node)
                if kind == SCRIPT and not os.path.isfile(cid):
                    missing += 1
                    node.setForeground(0, QColor("#ff967b"))
                    tooltip = tr("Missing script · right-click to locate it") + "\n" + cid
                if kind in (COMMAND, SCRIPT) and (cid or steps):
                    actions[kind, tuple(s.lstrip("$") for s in (steps or [cid]))].append(node)
                node.setToolTip(0, tooltip)
        for (_, spot), nodes in pins.items():
            if len(nodes) > 1:
                warnings.append(tr("Repeated direction") + " · " + tr(POSITION_LABELS[spot]))
                for node in nodes:
                    self._tree.itemWidget(node, 2).setStyleSheet("QComboBox {border: 1px solid #ff967b;}")
        for nodes in actions.values():
            if len(nodes) > 1:
                warnings.append(tr("Same action") + " · " + " / ".join(n.text(0) for n in nodes))
                for node in nodes:
                    node.setForeground(0, QColor("#f2bc75"))
        if missing:
            warnings.insert(0, tr("Missing scripts") + f" · {missing}")
        self._warnings.setToolTip("\n".join(warnings))
        self._warnings.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        self._warnings.setText("   ·   ".join(warnings)[:80])
        self._warnings.setVisible(bool(warnings))

    # kept for callers that only care about the Expand side
    def _refresh_expand_column(self) -> None:
        self._refresh_columns()

    @staticmethod
    def _label_for(item: MenuItem) -> str:
        if item.kind == SEPARATOR:
            return "------------"
        if item.kind == HEADER:
            return f"[{item.label}]"
        if item.kind == SUBMENU:
            return item.label
        return item.label or item.cid or item.path

    def _on_item_changed(self, node: QTreeWidgetItem, _column: int) -> None:
        """Mark dirty when a row is renamed in place."""
        kind = node.data(0, ROLE_KIND)
        text = node.text(0).strip()
        if kind == HEADER and text.startswith("[") and text.endswith("]"):
            node.setText(0, text[1:-1])
        self._mark_dirty()
        self.set_status("edited (remember to Save & apply)")

    def tree_to_items(self) -> list[MenuItem]:
        """Rebuild the data model from the tree (drag result included)."""
        return [self._item_from_node(self._tree.topLevelItem(i))
                for i in range(self._tree.topLevelItemCount())]

    def _item_from_node(self, node: QTreeWidgetItem) -> MenuItem:
        kind = node.data(0, ROLE_KIND) or COMMAND
        text = node.text(0).strip()
        cid = node.data(0, ROLE_CID) or ""
        expand = node.data(0, ROLE_EXPAND) or EXPAND_AUTO
        position = node.data(0, ROLE_POSITION) or POSITION_AUTO

        if kind == HEADER and text.startswith("[") and text.endswith("]"):
            text = text[1:-1]
        children = [self._item_from_node(node.child(i)) for i in range(node.childCount())]
        if children:
            kind = SUBMENU
        return MenuItem(label="" if kind == SEPARATOR else text, kind=kind,
                        cid=cid or (text if kind == COMMAND else ""),
                        path=cid if kind == SCRIPT else "", children=children,
                        cmds=list(node.data(0, ROLE_CMDS) or []),
                        expand=expand, position=position,
                        extra=json.loads(node.data(0, ROLE_EXTRA) or "{}"))

    def add_submenu(self) -> None:
        parent = self._tree.currentItem()
        if parent is not None and parent.data(0, ROLE_KIND) != SUBMENU:
            parent = None
        if not self._can_insert(parent):
            return
        node = self._node_for(MenuItem(label="New submenu", kind=SUBMENU))
        if parent is not None and parent.data(0, ROLE_KIND) == SUBMENU:
            parent.addChild(node)
        else:
            self._tree.addTopLevelItem(node)
        self._tree.setCurrentItem(node)
        self._mark_dirty()
        self.set_status("Submenu added - double-click to rename")

    def _show_row_menu(self, pos: QPoint) -> None:
        """Right-click a row: move it elsewhere, or act on it."""
        node = self._tree.itemAt(pos)
        if node is None or not self._can_edit():
            return
        self._tree.setCurrentItem(node)
        self._row_menu().exec(self._tree.viewport().mapToGlobal(pos))

    def _row_menu(self) -> QMenu:
        """The row's context menu.

        Labels stay short: the right-click already says which row this is, so
        "Rename" beats "Rename this row".
        """
        node = self._tree.currentItem()
        item = self._item_from_node(node) if node is not None else MenuItem()
        menu = QMenu(self)
        menu.setStyleSheet(
            "QMenu { background: rgba(45, 46, 50, 255); color: rgb(228, 228, 228);"
            " border: 1px solid rgba(96, 98, 104, 255); padding: 2px; }"
            "QMenu::item { padding: 4px 18px; }"
            "QMenu::item:selected { background: rgba(58, 106, 160, 255); }"
            "QMenu::item:disabled { color: rgb(130, 130, 130); }")

        menu.addAction(tr("Duplicate")).triggered.connect(self.duplicate_row)
        if item.kind == SCRIPT:
            menu.addAction(tr("Locate script…")).triggered.connect(self.relink_script)

        copy_to = menu.addMenu(tr("Copy to"))
        move_to = menu.addMenu(tr("Move to"))
        targets = [lst for lst in self._config.menus if lst is not self.current_menu]
        if targets:
            for lst in targets:
                label = f"{lst.name}  ({len(lst.items)})"
                copy_to.addAction(label).triggered.connect(
                    lambda _checked=False, name=lst.name: self.copy_selected_to_list(name))
                move_to.addAction(label).triggered.connect(
                    lambda _checked=False, name=lst.name: self.move_selected_to_list(name))
        else:
            copy_to.setEnabled(False)
            move_to.setEnabled(False)

        menu.addSeparator()
        add = menu.addMenu(tr("Add below"))
        add.addAction(tr("Submenu")).triggered.connect(
            lambda: self.insert_row_after(SUBMENU))
        add.addAction(tr("Header")).triggered.connect(
            lambda: self.insert_row_after(HEADER))
        add.addAction(tr("Separator")).triggered.connect(
            lambda: self.insert_row_after(SEPARATOR))

        menu.addSeparator()
        promote = menu.addAction(tr("Promote"))
        promote.setEnabled(item.kind == SUBMENU and bool(item.children))
        promote.triggered.connect(self.promote_submenu)
        menu.addAction(tr("Rename")).triggered.connect(self.rename_row)
        menu.addAction(tr("Delete")).triggered.connect(self.remove_row)
        return menu

    def relink_script(self):
        node = self._tree.currentItem()
        if node is None or node.data(0, ROLE_KIND) != SCRIPT or not self._can_edit():
            return
        path, _ = QFileDialog.getOpenFileName(self, tr("Locate script"), "", "Python (*.py)")
        if path and os.path.isfile(path):
            node.setData(0, ROLE_CID, path)
            self.set_status("Script path updated in the draft")

    def duplicate_row(self) -> None:
        """Copy the selected row (subtree included) right below itself."""
        node = self._tree.currentItem()
        if node is None:
            return
        if not self._can_insert(node.parent()):
            return
        copy_node = self._node_for(self._item_from_node(node))
        parent = node.parent() or self._tree.invisibleRootItem()
        parent.insertChild(parent.indexOfChild(node) + 1, copy_node)
        self._tree.setCurrentItem(copy_node)
        self._mark_dirty()
        self.set_status("Row duplicated")

    def copy_selected_to_list(self, target_name: str) -> None:
        """Copy the selected row (subtree included) into another menu."""
        node = self._tree.currentItem()
        target = self._config.by_name(target_name)
        if target is None or not self._can_insert(target=target):
            return
        if node is None or target is None or target is self.current_menu:
            return
        copied = self._item_from_node(node)
        self.collect()  # pick up anything edited in the tree before we add to it
        target.items.append(copied)
        self._mark_dirty()
        self.set_status(tr("Copied {name} to {target} ({count} rows)", name=copied.label or copied.cid,
                           target=target.name, count=len(target.items)))

    def insert_row_after(self, kind: str) -> None:
        """Insert a submenu / header / separator right below the selected row."""
        current = self._tree.currentItem()
        if not self._can_insert(current.parent() if current else None):
            return
        new_item = MenuItem(label={SUBMENU: "New submenu", HEADER: "Section"}.get(kind, ""),
                            kind=kind)
        node = self._node_for(new_item)
        current = self._tree.currentItem()
        if current is None:
            self._tree.addTopLevelItem(node)
        else:
            parent = current.parent() or self._tree.invisibleRootItem()
            parent.insertChild(parent.indexOfChild(current) + 1, node)
        self._tree.setCurrentItem(node)
        self._mark_dirty()

    def move_selected_to_list(self, target_name: str) -> None:
        """Move the selected row (and anything under it) into another menu."""
        node = self._tree.currentItem()
        current = self.current_menu
        target = self._config.by_name(target_name)
        if target is None or not self._can_insert(target=target):
            return
        if node is None or current is None or target is None or target is current:
            return
        moved = self._item_from_node(node)

        # Same order as promoting: drop the row from the tree, collect, then hand
        # the row to its new list - so nothing edited in the tree is lost.
        parent = node.parent() or self._tree.invisibleRootItem()
        parent.removeChild(node)
        self.collect()
        target.items.append(moved)

        self.reload_menus()
        self.select_menu(target.name)
        self._mark_dirty()
        self.set_status(tr("Moved {name} to {target}", name=moved.label, target=target.name))

    def rename_row(self) -> None:
        """Start editing the selected row's label in place."""
        node = self._tree.currentItem()
        if node is not None and self._can_edit():
            self._tree.editItem(node, 0)

    def promote_submenu(self) -> None:
        """Move the selected submenu out into a list of its own.

        A submenu and a top-level list hold the same thing - rows - so promoting
        one is a move, not a copy: its children become the new list, the row goes
        away, and the new list appears in the picker with its own
        ``CoatMenu_<Name>`` id to bind a hotkey to.
        """
        node = self._tree.currentItem()
        if node is None or node.data(0, ROLE_KIND) != SUBMENU:
            self.set_status("Select a submenu row to promote")
            return
        if not self._can_edit(new_menus=1):
            return
        promoted = self._item_from_node(node)
        if not promoted.children:
            self.set_status(tr("No rows in {name}", name=promoted.label))
            return

        # Drop the row first, then collect: that leaves the config without it and
        # keeps anything edited in the tree on the way in.
        parent = node.parent() or self._tree.invisibleRootItem()
        parent.removeChild(node)
        self.collect()

        new_list = self._config.add_menu(_menu_name_from(promoted.label))
        new_list.items = promoted.children
        if promoted.expand == EXPAND_PIE:
            new_list.mode = PIE
        self.reload_menus()
        self.select_menu(new_list.name)
        self._mark_dirty()
        self.set_status(tr("Promoted {name} · press END on its Scripts entry to assign a shortcut",
                           name=new_list.name))

    def add_header(self) -> None:
        if not self._can_insert():
            return
        self._tree.addTopLevelItem(self._node_for(MenuItem(label="Section", kind=HEADER)))
        self._mark_dirty()

    def add_separator(self) -> None:
        if not self._can_insert():
            return
        self._tree.addTopLevelItem(self._node_for(MenuItem(kind=SEPARATOR)))
        self._mark_dirty()

    def remove_row(self) -> None:
        self._flush_drop()
        if not self._can_edit():
            return
        node = self._tree.currentItem()
        if node is None:
            self.set_status("Select a row first")
            return
        parent = node.parent()
        if parent is None:
            self._tree.takeTopLevelItem(self._tree.indexOfTopLevelItem(node))
        else:
            parent.removeChild(node)
        self._mark_dirty()

    # ------------------------------------------------------------------
    # sources
    # ------------------------------------------------------------------

    def collect(self) -> MenuConfig:
        """Write the tree back into the config object."""
        target = self.current_menu
        if target is not None and not self._config.dropped_entries:
            target.items = self.tree_to_items()
        return self._config

    def save(self) -> None:
        try:
            self._flush_drop()
            if not self._can_edit():
                return
            config = self.collect()
            info = menus.save_config(config, expected=self._revision)
            self._revision = info["revision"]
            self._config = config
            self._dirty = False
            self._baseline = self._state()
            self._refresh_title()
            self.reload_menus()
            if self._preview is not None:
                # Keep the preview honest: the rows may have just changed.
                self.preview_menu()
            self._sync_pending = bool(info.get("sync_error") or info.get("unconfirmed"))
            if self._sync_pending:
                detail = info.get("sync_error") or ", ".join(info["unconfirmed"])
                self.set_status(tr("Saved. Retry registration · {error}", error=detail))
                return
            note = tr(" · restart 3DCoat to refresh Scripts") if info["registered"] else ""
            self.set_status(tr("Saved {count} menus · {registered} new entries",
                               count=info["menus"], registered=info["registered"]) + note)
            log(f"editor: saved ({info})")
        except storage.ChangedOnDisk as exc:
            self.set_status(str(exc))
        except Exception as exc:
            self.set_status(tr("Save failed · {error}", error=exc))
            log("editor save failed", exc=True)

    def set_status(self, text: str) -> None:
        try:
            self._status.setText(tr(text))
            self._status.setToolTip(tr(text))
        except Exception:
            pass

    def describe(self) -> list[dict]:
        """Debug helper: current menus as plain dicts."""
        return [{"name": lst.name, "rows": [item_to_json(i) for i in lst.items]}
                for lst in self.collect().menus]


_editor: CoatMenuEditor | None = None


def get_editor() -> CoatMenuEditor:
    global _editor
    if _editor is None:
        from coatmenu.ui.popup import get_manager
        get_manager().ensure_app()
        _editor = CoatMenuEditor()
    return _editor


def show_editor() -> None:
    get_editor().show_editor()
