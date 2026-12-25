"""
CoatMenu - the popup itself.

A frameless, always-on-top overlay showing a linear list of actions at the
cursor, with submenus opening as further panels beside the hovered row.
Deliberately *not* a normal window:

* ``Qt.ToolTip | FramelessWindowHint | WindowStaysOnTopHint`` - no title bar, no
  taskbar entry, never steals activation from 3DCoat.
* Keyboard is read by polling ``GetAsyncKeyState`` (Win32) instead of
  ``grabKeyboard()``. Grabbing the keyboard from inside 3DCoat swallows the
  user's keys (3DCoat misses the OS key-up), so polling is the only safe way to
  support "press the hotkey once, then click an entry".

Everything is wrapped in try/except: this code runs inside 3DCoat's process, so
a raised exception here is a crash there.
"""
from __future__ import annotations

import ctypes
import math

from PySide6.QtCore import QPoint, QPointF, QRectF, Qt, QTimer
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontMetrics,
    QGuiApplication,
    QPainter,
    QPainterPath,
    QPen,
)
from PySide6.QtWidgets import QApplication, QWidget

from coatmenu.core import preferences, runner
from coatmenu.core.log import log
from coatmenu.core.menu_model import (  # noqa: F401  (re-exported for callers/tests)
    COMMAND,
    EXPAND_INLINE,
    EXPAND_PANEL,
    EXPAND_PIE,
    HEADER,
    LIST,
    PIE,
    PRESET,
    SCRIPT,
    POSITION_ANGLES,
    SEPARATOR,
    SUBMENU,
    TITLE,
    MenuItem,
    header,
    separator,
    submenu,
    title_item,
)
from coatmenu.ui import cursor as cursor_tool
from coatmenu.ui import radial, system
from coatmenu.ui import theme

# ---------------------------------------------------------------------------
# Win32 key polling
# ---------------------------------------------------------------------------

VK_ESCAPE = 0x1B
VK_LBUTTON = 0x01
VK_RETURN = 0x0D
VK_UP = 0x26
VK_DOWN = 0x28
VK_LEFT = 0x25
VK_RIGHT = 0x27
VK_1 = 0x31  # .. VK_9 = 0x39, the digit row (Blender's pie shortcut keys)


def _user32():
    try:
        return ctypes.windll.user32
    except Exception:
        return None


def is_key_down(vk: int) -> bool:
    """True while the given virtual key is held."""
    u = _user32()
    if u is None or not vk:
        return False
    try:
        return bool(u.GetAsyncKeyState(int(vk)) & 0x8000)
    except Exception:
        return False


# ---------------------------------------------------------------------------
# Is the real mouse pointer even visible? (see coatmenu/ui/cursor.py)
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# The widget
# ---------------------------------------------------------------------------


class MenuPopup(QWidget):
    """Frameless overlay drawing a vertical list of :class:`MenuItem`."""

    def __init__(self, parent_popup: "MenuPopup | None" = None, mode: str = LIST) -> None:
        super().__init__(None)
        self._mode = mode if mode in (LIST, PIE) else LIST
        self._requested_mode = self._mode
        self._angles: list[float] = []
        self._items: list[MenuItem] = []
        self._pie_items: list[MenuItem] = []
        self._pie_rects: list[list[QRectF]] = []      # one list of buttons per slot
        self._pie_targets: list[list[MenuItem]] = []  # parallel to _pie_rects
        self._pie_expanded: list[bool] = []           # slot draws its children in place
        self._slot_distance: float = float(theme.PIE_SLOT_DISTANCE)
        self._rows: list[tuple[int, MenuItem, int]] = []  # (y, item, height)
        self._title: str = ""
        self._hover: int = -1
        # Which button inside the hovered slot (a small group stacks several); a
        # one-button slot ignores it.
        self._hover_button: int = 0
        self._trigger_vk: int = 0
        self._transient = parent_popup._transient if parent_popup else True
        self._selection_callback = None
        self._position_callback = None
        self._release_armed = False
        self._child_item = None
        self._drag_slot = -1
        self._anchor: "QPoint | None" = None
        self._parent = parent_popup
        self._child: "MenuPopup | None" = None
        self._child_index: int = -1
        self._cursor_local: QPoint | None = None
        self._scroll = 0
        self._scroll_max = 0
        self._content_height = 0
        self._keys_down: dict[int, bool] = {}
        self._press_pos: QPoint | None = None
        self._dwell = QTimer(self)
        self._dwell.setSingleShot(True)
        self._dwell.setInterval(theme.PIE_DWELL_MS)
        self._dwell.timeout.connect(self._on_dwell)

        self.setWindowFlags(
            Qt.ToolTip | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.NoDropShadowWindowHint
        )
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WA_ShowWithoutActivating, True)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.NoFocus)

        self._font = QFont(theme.FONT_FAMILY, theme.FONT_SIZE) if theme.FONT_FAMILY else QFont()
        self._fm = QFontMetrics(self._font)
        self._bold = QFont(self._font)
        self._bold.setBold(True)
        self._bold_fm = QFontMetrics(self._bold)

        self._poll = QTimer(self)
        self._poll.setInterval(theme.POLL_MS)
        self._poll.timeout.connect(self._on_poll)

        self._grace = QTimer(self)
        self._grace.setSingleShot(True)
        self._grace.setInterval(theme.SUBMENU_GRACE_MS)
        self._grace.timeout.connect(self._maybe_close_child)

    # -- tree bookkeeping -------------------------------------------------

    @property
    def is_child(self) -> bool:
        return self._parent is not None

    def _root(self) -> "MenuPopup":
        node = self
        while node._parent is not None:
            node = node._parent
        return node

    def _cancel_grace(self) -> None:
        self._root()._grace.stop()

    def _start_grace(self) -> None:
        root = self._root()
        if root._child is not None:
            root._grace.start()

    def child_panels(self) -> list["MenuPopup"]:
        """This panel plus every open panel below it."""
        out = [self]
        node = self._child
        while node is not None:
            out.append(node)
            node = node._child
        return out

    # -- geometry ---------------------------------------------------------

    def set_items(self, items: list[MenuItem]) -> None:
        self._dwell.stop()
        self._close_child()
        self._items = list(items)
        self._mode = self._requested_mode
        self._hover_button = 0
        self._drag_slot = -1
        self._press_pos = None
        self._scroll = 0
        if self._mode == PIE:
            self._rebuild_pie()
        else:
            self._rebuild_rows()
        self._hover = self._first_interactive()

    def set_title(self, text: str) -> None:
        """List name.

        A list draws it as its first row; a pie has no centre caption (Blender
        does not draw one either) - the title is kept for tooltips and callers.
        """
        self._title = text or ""

    def set_transient(self, transient: bool) -> None:
        """A preview panel never closes itself - the editor owns its lifetime."""
        self._transient = bool(transient)
        if not self._transient:
            self._poll.stop()
            self._release_armed = False

    def set_preview_callbacks(self, select, position=None) -> None:
        self.set_transient(False)
        self._selection_callback = select
        self._position_callback = position

    def _available(self) -> tuple[int, int]:
        try:
            area = self._screen_for(self._anchor).availableGeometry()
            return area.width(), area.height()
        except AttributeError:
            return 1920, 1080

    def _rebuild_rows(self) -> None:
        """Lay out every row (the geometry the painter and the hit test share)."""
        rows: list[tuple[int, MenuItem, int]] = []
        y = theme.PADDING
        width = 120
        for item in self._items:
            if item.kind == SEPARATOR:
                h = theme.SEPARATOR_HEIGHT
            elif item.kind == HEADER:
                h = theme.HEADER_HEIGHT
                width = max(width, self._fm.horizontalAdvance(item.label) + theme.ROW_PADDING_H * 2)
            elif item.kind == TITLE:
                h = theme.TITLE_HEIGHT
                width = max(width, self._bold_fm.horizontalAdvance(item.label) + theme.ROW_PADDING_H * 2)
            else:
                h = theme.ROW_HEIGHT
                text = item.label
                width = max(width, self._fm.horizontalAdvance(text) + theme.ROW_PADDING_H * 2
                            + (theme.ARROW_WIDTH + theme.ROW_PADDING_H if item.is_branch else 0))
            rows.append((y, item, h))
            y += h
        self._rows = rows
        self._content_height = y + theme.PADDING
        # Cap the panel: a list longer than the screen scrolls (see wheelEvent and
        # the arrow keys) instead of pushing its last rows out of reach.
        limit = self._viewport_limit()
        available, height = self._available()
        self.setFixedSize(min(available, width + theme.PADDING * 2),
                          min(self._content_height, limit, height))
        self._scroll_max = max(0, self._content_height - self.height())
        self._scroll = max(0, min(self._scroll, self._scroll_max))

    def _screen_for(self, anchor: "QPoint | None" = None):
        """The screen a panel anchored at *anchor* belongs on (primary if unknown)."""
        try:
            if anchor is not None:
                screen = QGuiApplication.screenAt(anchor)
                if screen is not None:
                    return screen
            return QGuiApplication.primaryScreen()
        except Exception:
            return None

    def _viewport_limit(self, screen=None) -> int:
        """Tallest the panel may get - whichever is smaller, our cap or the screen.

        The screen is the one the panel opens *on*, not the primary: a second
        monitor is often a different height, and a list sized for the wrong one
        either runs off the bottom or scrolls for no reason.
        """
        if screen is None:
            screen = self._screen_for(getattr(self, "_anchor", None))
        try:
            area = screen.availableGeometry()
            return max(160, min(theme.MAX_MENU_HEIGHT, int(area.height() * 0.85)))
        except Exception:
            return theme.MAX_MENU_HEIGHT

    def _fit_height(self) -> None:
        """Re-apply the height cap once the screen this panel opens on is known."""
        if self._mode == PIE or not self._rows:
            return
        limit = self._viewport_limit()
        if self.height() == limit or self._content_height <= limit:
            return
        self.setFixedSize(self.width(), limit)
        self._scroll_max = max(0, self._content_height - limit)
        self._scroll = max(0, min(self._scroll, self._scroll_max))

    def _first_interactive(self) -> int:
        """First row the user can act on (a command *or* a submenu).

        The index menu consists only of submenu rows, so "first clickable" would
        leave nothing highlighted and the overlay would look inert. A pie has no
        pre-selection at all: you point at the segment you want.
        """
        if self._mode == PIE:
            return -1
        for idx, (_y, item, _h) in enumerate(self._rows):
            if item.enabled and (item.clickable or item.is_branch):
                return idx
        return -1

    # -- pie geometry -----------------------------------------------------

    def _as_list(self) -> None:
        self._mode = LIST
        self._angles = []
        self._pie_items = []
        self._pie_rects = []
        self._pie_targets = []
        self._pie_expanded = []
        if not self._items:
            self._items = [header("Empty menu")]
        self._rebuild_rows()

    def _rebuild_pie(self, panels_only=False) -> None:
        """Lay out measured rectangles or use a scrollable, temporary fallback."""
        self._pie_items = [i for i in self._items if i.clickable or i.is_branch]
        self._rows = []
        self._pie_rects = []
        self._pie_targets = []
        self._pie_expanded = []
        self._scroll_max = 0
        count = len(self._pie_items)
        max_w, max_h = self._available()
        if not count or count * theme.PIE_BUTTON_MIN_W * theme.PIE_SLOT_HEIGHT > max_w * max_h:
            self._as_list()
            return
        self._angles = radial.directions(self._pie_items)
        label_font = QFont(self._font)
        label_font.setPointSize(theme.PIE_LABEL_SIZE)
        metrics = QFontMetrics(label_font)
        slot_buttons: list[list[MenuItem]] = []
        widths: list[float] = []
        room = theme.PIE_DIGIT_HINT_W + theme.PADDING * 3
        for item in self._pie_items:
            children = list(item.children)
            inline = (
                item.is_branch
                and 0 < len(children) <= theme.PIE_INLINE_MAX
            )
            if item.expand == EXPAND_INLINE and item.is_branch and children:
                inline = True          # pinned open, however many there are
            if panels_only or item.expand in (EXPAND_PANEL, EXPAND_PIE):
                inline = False
            if inline:
                buttons = children
                self._pie_expanded.append(True)
            else:
                buttons = [item]
                self._pie_expanded.append(False)
            slot_buttons.append(buttons)
            widest = max(metrics.horizontalAdvance(b.label or b.cid or "") for b in buttons)
            widths.append(max(theme.PIE_BUTTON_MIN_W,
                              min(theme.PIE_BUTTON_MAX_W, float(widest + room))))

        step = theme.PIE_SLOT_HEIGHT + theme.PIE_BUTTON_GAP
        heights = [len(buttons) * step - theme.PIE_BUTTON_GAP for buttons in slot_buttons]
        self._slot_distance, total_w, total_h = radial.geometry(
            self._angles, widths, heights, float(theme.PIE_SLOT_DISTANCE),
            theme.PIE_CENTRE_RING * 2, theme.PADDING)
        if total_w > max_w or total_h > max_h:
            if not panels_only and any(self._pie_expanded):
                self._rebuild_pie(panels_only=True)
            else:
                self._as_list()
            return
        self.setFixedSize(total_w, total_h)
        cx, cy = total_w / 2, total_h / 2
        for index, buttons in enumerate(slot_buttons):
            angle = math.radians(self._slot_angle(index))
            bx = cx + math.sin(angle) * self._slot_distance
            by = cy - math.cos(angle) * self._slot_distance
            width = widths[index]
            top = by - heights[index] / 2.0
            rects = []
            for row_index, _button in enumerate(buttons):
                rects.append(QRectF(bx - width / 2.0, top + row_index * step,
                                    width, float(theme.PIE_SLOT_HEIGHT)))
            self._pie_rects.append(rects)
            self._pie_targets.append(list(buttons))

    def _centre_point(self) -> QPointF:
        return QPointF(self.width() / 2.0, self.height() / 2.0)

    def _slot_angle(self, index: int) -> float:
        return self._angles[index] if 0 <= index < len(self._angles) else 0.0

    def _slot_rects(self, index: int) -> list[QRectF]:
        """Every button rect of one slot (a slot may stack several)."""
        if 0 <= index < len(self._pie_rects):
            return self._pie_rects[index]
        return []

    def _slot_targets(self, index: int) -> list[MenuItem]:
        if 0 <= index < len(self._pie_targets):
            return self._pie_targets[index]
        return []

    def _slot_rect(self, index: int) -> QRectF:
        """Bounding box of a slot - used for placement and for the tests."""
        rects = self._slot_rects(index)
        if not rects:
            return QRectF()
        box = QRectF(rects[0])
        for rect in rects[1:]:
            box = box.united(rect)
        return box

    def _slot_centre(self, index: int) -> QPoint:
        rect = self._slot_rect(index)
        return QPoint(int(rect.center().x()), int(rect.center().y()))

    def _slot_expanded(self, index: int) -> bool:
        return 0 <= index < len(self._pie_expanded) and self._pie_expanded[index]

    def _pie_hit(self, pos: QPoint) -> tuple[int, int] | None:
        """``(slot, button)`` under the point, or None."""
        point = QPointF(pos)
        for slot, rects in enumerate(self._pie_rects):
            for button, rect in enumerate(rects):
                if rect.contains(point):
                    return slot, button
        return None

    def _pie_index_at(self, pos: QPoint) -> int:
        hit = self._pie_hit(pos)
        return hit[0] if hit is not None else -1

    def _pie_click_item(self, pos: QPoint) -> tuple[int, MenuItem] | None:
        """The item a click at *pos* should act on (slot index + item)."""
        hit = self._pie_hit(pos)
        if hit is None:
            return None
        slot, button = hit
        targets = self._slot_targets(slot)
        if not (0 <= button < len(targets)):
            return None
        return slot, targets[button]

    def _item_at_index(self, index: int) -> MenuItem | None:
        if self._mode == PIE:
            return self._pie_items[index] if 0 <= index < len(self._pie_items) else None
        return self._rows[index][1] if 0 <= index < len(self._rows) else None

    def _index_at_pos(self, pos: QPoint) -> int:
        if self._mode == PIE:
            return self._pie_index_at(pos)
        return self._row_at(pos)

    def _count_items(self) -> int:
        return len(self._pie_items) if self._mode == PIE else len(self._rows)

    def _first_branch(self) -> int:
        if self._mode == PIE:
            for idx, item in enumerate(self._pie_items):
                if item.is_branch:
                    return idx
            return -1
        for idx, (_y, item, _h) in enumerate(self._rows):
            if item.is_branch:
                return idx
        return -1

    def set_mode(self, mode: str) -> None:
        """Switch list <-> pie (the widget survives, its layout is rebuilt)."""
        mode = mode if mode in (LIST, PIE) else LIST
        self._requested_mode = mode
        if mode != self._mode:
            self._dwell.stop()
            self._close_child()
            self._mode = mode

    def _row_at(self, pos: QPoint) -> int:
        if not self.rect().contains(pos):
            return -1
        y_pos = pos.y() + self._scroll
        for idx, (y, _item, h) in enumerate(self._rows):
            if y <= y_pos < y + h:
                return idx
        return -1

    def _ensure_visible(self, index: int) -> None:
        """Scroll so the given row is inside the panel (keyboard navigation)."""
        if not self._scroll_max or not (0 <= index < len(self._rows)):
            return
        y, _item, h = self._rows[index]
        top = theme.PADDING
        bottom = self.height() - theme.PADDING
        if y < self._scroll + top:
            self._scroll = max(0, y - top)
        elif y + h > self._scroll + bottom:
            self._scroll = min(self._scroll_max, y + h - bottom)

    @staticmethod
    def _event_pos(event) -> QPoint:
        """Cursor position of a Qt mouse event (QPointF on Qt6)."""
        point = event.position()
        if hasattr(point, "toPoint"):
            return point.toPoint()
        return QPoint(int(point.x()), int(point.y()))

    # -- submenus ---------------------------------------------------------

    def _open_child(self, index: int, item: MenuItem | None = None) -> None:
        """Open (or re-target) the child panel for a branch row/segment."""
        try:
            if not self.isVisible() or not self._root().isVisible():
                return
            self._dwell.stop()
            item = item or self._item_at_index(index)
            if item is None or not item.is_branch or not item.enabled:
                self._close_child()
                return
            if self._child is not None and self._child_item is item and self._child.isVisible():
                return
            self._close_child()
            if not item.children:
                return

            child = MenuPopup(parent_popup=self, mode=PIE if item.expand == EXPAND_PIE else LIST)
            child._anchor = self.mapToGlobal(self.rect().center())
            child.set_items(item.children)
            # Nothing is highlighted until the cursor actually enters the child,
            # otherwise it would look like release-to-run would fire that row.
            child._hover = -1
            child.setWindowOpacity(1.0)
            child.move(self._child_position(index, child))
            child.show()
            child.update()
            self._child = child
            self._child_index = index
            self._child_item = item
            self._cancel_grace()
            self.update()
        except Exception:
            log("popup._open_child failed", exc=True)

    def _on_dwell(self) -> None:
        """Open the hovered group once the cursor has settled on it.

        Blender waits a beat before unfolding a submenu, so sweeping the cursor
        across a menu towards your target does not flash panels open.
        """
        try:
            if self._hover < 0 or not self.isVisible() or not self._root().isVisible():
                return
            item = self._hover_item()
            if item is not None and item.is_branch:
                self._open_child(self._hover, item)
        except Exception:
            log("popup dwell failed", exc=True)

    def _child_position(self, index: int, child: "MenuPopup") -> QPoint:
        screen = self._screen_for(self.mapToGlobal(self.rect().center()))
        try:
            area = screen.availableGeometry()
        except AttributeError:
            area = screen.geometry()

        if self._mode == PIE:
            # Next to its button, on the side pointing away from the centre.
            anchor = self._slot_centre(index)
            outward = 26
            if anchor.x() >= self.width() / 2.0:
                x = self.x() + anchor.x() + outward
            else:
                x = self.x() + anchor.x() - outward - child.width()
            y = self.y() + anchor.y() - child.height() / 2.0
        else:
            row_y = self._rows[index][0] - self._scroll
            x = self.x() + self.width() - theme.SUBMENU_OVERLAP
            if x + child.width() > area.right():
                x = self.x() - child.width() + theme.SUBMENU_OVERLAP
            # Align the child's first row with the parent row it belongs to, so the
            # two panels read as one menu (PADDING is the panel's inner margin).
            y = self.y() + row_y - theme.PADDING
        # A wide child under a parent near an edge would otherwise run off the
        # screen - where the rows are unreachable, however loudly it is drawn.
        x = min(max(x, area.left()), max(area.left(), area.right() - child.width() + 1))
        y = min(max(y, area.top()), max(area.top(), area.bottom() - child.height() + 1))
        return QPoint(int(x), int(y))

    def _close_child(self) -> None:
        child = self._child
        self._child = None
        self._child_item = None
        self._child_index = -1
        if child is not None:
            child.dismiss()
            child.deleteLater()
            self.update()

    def _maybe_close_child(self) -> None:
        child = self._child
        if child is None:
            return
        try:
            if any(p.underMouse() for p in child.child_panels()):
                return
        except Exception:
            pass
        self._close_child()

    def _deepest_hover(self) -> MenuItem | None:
        """Row the user is really pointing at, following visible child panels."""
        popup: MenuPopup | None = self
        found: MenuItem | None = None
        while popup is not None:
            candidate = popup._hover_item()
            if candidate is not None and candidate.clickable:
                found = candidate
            child = popup._child
            if child is None or not child.isVisible():
                break
            try:
                if not child.underMouse():
                    break
            except Exception:
                break
            popup = child
        return found

    # -- painting ---------------------------------------------------------

    def _draw_cursor(self, painter: QPainter) -> None:
        """Draw our own pointer when 3DCoat has hidden the system one."""
        cursor_tool.draw(painter, self._cursor_local)

    def _sync_cursor(self) -> None:
        """Follow the real pointer position (driven by the poll timer).

        Needed because a hidden system cursor gives no feedback at all: the mouse
        can sit still, and the overlay still has to show where it is.
        """
        for panel in self.child_panels():
            value = cursor_tool.local_position(panel)
            if value != panel._cursor_local:
                panel._cursor_local = value
                panel.update()

    def _draw_arrow(self, painter: QPainter, centre_y: float, colour: QColor) -> None:
        """Right-pointing triangle for submenu rows.

        Drawn rather than typed: Unicode ▸ is missing from plenty of fonts and
        would show up as a tofu box.
        """
        tip_x = self.width() - theme.ROW_PADDING_H - 3
        path = QPainterPath()
        path.moveTo(tip_x - theme.ARROW_WIDTH, centre_y - theme.ARROW_HEIGHT / 2.0)
        path.lineTo(tip_x, centre_y)
        path.lineTo(tip_x - theme.ARROW_WIDTH, centre_y + theme.ARROW_HEIGHT / 2.0)
        path.closeSubpath()
        painter.fillPath(path, colour)

    def _draw_pie(self, painter: QPainter) -> None:
        """Blender-style pie: rounded buttons around a small centre ring.

        Not a wheel of wedges - Blender lays ordinary buttons out radially and
        paints a ring where the cursor sits, with the shortcut digit on each
        button. Same rects the hit test uses.
        """
        ring_radius = theme.PIE_CENTRE_RING / 2.0
        painter.setPen(QPen(QColor(*theme.BORDER), 2))
        painter.setBrush(QColor(*theme.BG))
        painter.drawEllipse(self._centre_point(), ring_radius, ring_radius)

        label_font = QFont(self._font)
        label_font.setPointSize(theme.PIE_LABEL_SIZE)
        metrics = QFontMetrics(label_font)
        hint_font = QFont(self._font)
        hint_font.setPointSize(max(6, theme.PIE_LABEL_SIZE - 3))

        for index, item in enumerate(self._pie_items):
            slot_rects = self._slot_rects(index)
            targets = self._slot_targets(index)
            slot_hot = index == self._hover
            digit_button = self._digit_button(index) if index < 9 else -1
            for button_index, rect in enumerate(slot_rects):
                target = targets[button_index] if button_index < len(targets) else item
                # Only the button under the cursor lights up: a slot that stacks a
                # small group draws several buttons, and lighting all of them (what
                # one highlight flag per slot did) makes the group look like one big
                # button.
                highlighted = (slot_hot
                               and (len(slot_rects) == 1 or button_index == self._hover_button)
                               and (target.clickable or target.is_branch))
                enabled = target.enabled and (target.clickable or target.is_branch)
                painter.setPen(Qt.NoPen)
                painter.setBrush(QColor(*(theme.HOVER_BG if highlighted else theme.SEGMENT_BG)))
                painter.drawRoundedRect(rect, theme.PIE_BUTTON_RADIUS, theme.PIE_BUTTON_RADIUS)

                painter.setFont(label_font)
                if highlighted:
                    painter.setPen(QColor(*theme.HOVER_TEXT))
                elif enabled:
                    painter.setPen(QColor(*theme.TEXT))
                else:
                    painter.setPen(QColor(*theme.TEXT_DIM))
                # The hint and the target always identify the same active button.
                hint = str(index + 1) if button_index == digit_button else ""
                room = float(theme.PIE_DIGIT_HINT_W) if hint else 0.0
                text_box = QRectF(rect.left() + theme.PADDING, rect.top(),
                                  max(10.0, rect.width() - room - theme.PADDING * 2),
                                  rect.height())
                text = metrics.elidedText(target.label or target.cid, Qt.ElideMiddle,
                                          int(text_box.width()))
                painter.drawText(text_box, Qt.AlignCenter, text)

                if hint:
                    # Blender prints the shortcut digit on the button; here it is
                    # the 1..9 key that runs this slot while the menu is open.
                    painter.setFont(hint_font)
                    painter.setPen(QColor(*(theme.HOVER_TEXT if highlighted else theme.TEXT_DIM)))
                    hint_box = QRectF(rect.right() - theme.PADDING - room, rect.top(),
                                      room, rect.height())
                    painter.drawText(hint_box, Qt.AlignCenter, hint)

                if target.is_branch:
                    # A dot in the accent colour instead of a glyph: no font
                    # dependency, and it reads as "there is more this way".
                    painter.setPen(Qt.NoPen)
                    painter.setBrush(QColor(*theme.ACCENT))
                    painter.drawEllipse(QPointF(rect.left() + 4.0, rect.top() + 4.0),
                                        2.5, 2.5)

    def paintEvent(self, _event) -> None:  # noqa: N802 (Qt naming)
        painter = QPainter(self)
        try:
            painter.setRenderHint(QPainter.Antialiasing, True)
            painter.setRenderHint(QPainter.TextAntialiasing, True)

            if self._mode == PIE:
                self._draw_pie(painter)
                self._draw_cursor(painter)
                return

            rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
            painter.setPen(QPen(QColor(*theme.BORDER), theme.BORDER_WIDTH))
            painter.setBrush(QColor(*theme.BG))
            painter.drawRoundedRect(rect, theme.CORNER_RADIUS, theme.CORNER_RADIUS)

            # A scrolling list: rows are drawn at their unscrolled y, shifted here.
            clipped = self._scroll_max > 0
            if clipped:
                painter.save()
                painter.setClipRect(QRectF(0, theme.PADDING, self.width(),
                                           self.height() - theme.PADDING * 2))
                painter.translate(0, -self._scroll)

            for idx, (y, item, h) in enumerate(self._rows):
                if item.kind == SEPARATOR:
                    painter.setPen(QPen(QColor(*theme.SEPARATOR), 1))
                    painter.drawLine(
                        theme.PADDING, y + h // 2, self.width() - theme.PADDING, y + h // 2
                    )
                    continue

                if item.kind == HEADER:
                    painter.setFont(self._bold)
                    painter.setPen(QColor(*theme.TEXT_DIM))
                    painter.drawText(
                        theme.ROW_PADDING_H,
                        y,
                        self.width() - theme.ROW_PADDING_H * 2,
                        h,
                        Qt.AlignVCenter | Qt.AlignLeft,
                        self._bold_fm.elidedText(item.label, Qt.ElideRight,
                                                 max(1, self.width() - theme.ROW_PADDING_H * 2)),
                    )
                    continue

                if item.kind == TITLE:
                    painter.setFont(self._bold)
                    painter.setPen(QColor(*theme.ACCENT))
                    painter.drawText(
                        theme.ROW_PADDING_H,
                        y,
                        self.width() - theme.ROW_PADDING_H * 2,
                        h,
                        Qt.AlignVCenter | Qt.AlignLeft,
                        self._bold_fm.elidedText(item.label, Qt.ElideRight,
                                                 max(1, self.width() - theme.ROW_PADDING_H * 2)),
                    )
                    painter.setPen(QPen(QColor(*theme.SEPARATOR), 1))
                    painter.drawLine(
                        theme.PADDING,
                        y + h - 2,
                        self.width() - theme.PADDING,
                        y + h - 2,
                    )
                    continue

                highlighted = idx == self._hover and (item.clickable or item.is_branch)
                if highlighted:
                    painter.setPen(Qt.NoPen)
                    painter.setBrush(QColor(*theme.HOVER_BG))
                    painter.drawRoundedRect(
                        QRectF(
                            theme.PADDING * 0.5,
                            y,
                            self.width() - theme.PADDING,
                            h,
                        ),
                        theme.ROW_CORNER_RADIUS,
                        theme.ROW_CORNER_RADIUS,
                    )

                painter.setFont(self._font)
                if highlighted:
                    painter.setPen(QColor(*theme.HOVER_TEXT))
                elif item.enabled:
                    painter.setPen(QColor(*theme.TEXT))
                else:
                    painter.setPen(QColor(*theme.TEXT_DIM))

                available = self.width() - theme.ROW_PADDING_H * 2 - theme.SCROLLBAR_W
                if item.is_branch:
                    available -= theme.ARROW_WIDTH
                text = self._fm.elidedText(item.label, Qt.ElideMiddle, max(1, available))
                painter.drawText(
                    theme.ROW_PADDING_H,
                    y,
                    self.width() - theme.ROW_PADDING_H * 2,
                    h,
                    Qt.AlignVCenter | Qt.AlignLeft,
                    text,
                )
                if item.is_branch:
                    self._draw_arrow(
                        painter,
                        y + h / 2.0,
                        QColor(*theme.HOVER_TEXT) if highlighted else QColor(*theme.TEXT_DIM),
                    )

            if clipped:
                painter.restore()
                self._draw_scrollbar(painter)

            self._draw_cursor(painter)
        except Exception:
            log("popup.paintEvent failed", exc=True)
        finally:
            painter.end()

    # -- input ------------------------------------------------------------

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        self._cancel_grace()
        pos = self._event_pos(event)
        self._cursor_local = pos
        if self._mode == PIE:
            idx, button = self._pie_hit(pos) or (-1, 0)
        else:
            idx, button = self._row_at(pos), 0
        changed = idx != self._hover or button != self._hover_button
        if changed:
            self._hover = idx
            self._hover_button = button
            self.update()
        item = self._hover_item()
        if item is not None and item.is_branch and self._child_item is not item:
            if self._drag_slot < 0 and (changed or not self._dwell.isActive()):
                self._dwell.start()
        else:
            self._dwell.stop()
            if self._child is not None and self._child_item is not item:
                if item is None:
                    self._start_grace()
                else:
                    self._close_child()

    def mousePressEvent(self, event) -> None:  # noqa: N802
        # Blender semantics: a right click cancels, a left click only arms the
        # selection - the entry fires on release (see mouseReleaseEvent), so
        # pressing, dragging onto a target and letting go works too.
        if event.button() == Qt.RightButton:
            self._root().dismiss()
            return
        if event.button() == Qt.LeftButton:
            self._press_pos = self._event_pos(event)
            if self._mode == PIE and self._position_callback and not self._root()._transient:
                self._drag_slot = self._pie_index_at(self._press_pos)
                self._dwell.stop()

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if event.button() != Qt.LeftButton or self._press_pos is None:
            return
        pos = self._event_pos(event)
        start, self._press_pos = self._press_pos, None
        slot, self._drag_slot = self._drag_slot, -1
        if (0 <= slot < len(self._pie_items) and self._position_callback
                and not self._root()._transient
                and (pos - start).manhattanLength() >= QApplication.startDragDistance()):
            delta = QPointF(pos) - self._centre_point()
            direction = "auto"
            if math.hypot(delta.x(), delta.y()) > theme.PIE_CENTRE_RING:
                angle = math.degrees(math.atan2(delta.x(), -delta.y())) % 360
                direction = min(POSITION_ANGLES,
                                key=lambda d: abs((POSITION_ANGLES[d] - angle + 180) % 360 - 180))
            self._position_callback(self._pie_items[slot], direction)
            return
        self._activate_at(pos)

    def _target_at(self, pos: QPoint):
        if self._mode == PIE:
            return self._pie_click_item(pos) or (-1, None)
        index = self._row_at(pos)
        return index, self._item_at_index(index)

    def _activate_at(self, pos: QPoint) -> None:
        index, item = self._target_at(pos)
        if self._mode == PIE:
            self._hover_button = (self._pie_hit(pos) or (-1, 0))[1]
        self._hover = index
        self._dispatch(index, item)

    def _dispatch(self, index: int, item: MenuItem | None) -> None:
        """All input paths, including child panels, pass the root preview guard."""
        root = self._root()
        if not root.isVisible() or not self.isVisible() or self not in root.child_panels():
            return
        if item is None or not item.enabled or not (item.clickable or item.is_branch):
            if root._transient:
                root.dismiss()
            return
        self._dwell.stop()
        if item.is_branch:
            self._open_child(index, item)
        if not root._transient:
            if root._selection_callback:
                root._selection_callback(item)
            self.update()
            return
        if item.clickable and not item.is_branch:
            root.dismiss()
            run_item(item)

    def select_preview(self, item: MenuItem) -> bool:
        """Highlight the matching object; expand the path to a nested row."""
        if self._root()._transient:
            return False

        def contains(row):
            return row is item or any(contains(c) for c in row.children)

        for index in range(self._count_items()):
            row = self._item_at_index(index)
            if not contains(row):
                continue
            self._hover = index
            self._hover_button = 0
            self._ensure_visible(index)
            self.update()
            if self._mode == PIE and self._slot_expanded(index):
                for i, target in enumerate(self._slot_targets(index)):
                    if contains(target):
                        self._hover_button = i
                        row = target
                        break
            if row is item:
                if self._child_item is not row:
                    self._close_child()
                return True
            self._open_child(index, row)
            return self._child is not None and self._child.select_preview(item)
        return False

    def leaveEvent(self, _event) -> None:  # noqa: N802
        self._dwell.stop()
        if not self._child:
            self._hover = -1
        self._cursor_local = None
        self.update()
        self._start_grace()

    def enterEvent(self, _event) -> None:  # noqa: N802
        self._cancel_grace()
        try:
            from PySide6.QtGui import QCursor
            local = self.mapFromGlobal(QCursor.pos())
            self._cursor_local = local if self.rect().contains(local) else None
        except Exception:
            self._cursor_local = None

    # -- lifecycle --------------------------------------------------------

    def show_at(self, anchor: QPoint, trigger_vk: int = 0) -> None:
        """Show at *anchor* (screen coords), clamped to the screen."""
        self.set_trigger_vk(trigger_vk)
        self._close_child()
        previous = self._available()
        self._anchor = anchor
        if previous != self._available():
            self.set_items(self._items)
        self._fit_height()
        pos = self._clamped_position(anchor)
        self.move(pos)
        self.setWindowOpacity(0.0 if theme.FADE_IN else 1.0)
        self.show()
        self.update()
        if theme.FADE_IN:
            self._fade_tick()
        if not self.is_child and self._transient:
            self._poll.start()

    def _clamped_position(self, anchor: QPoint) -> QPoint:
        """Where the panel's top-left goes, for that trigger point.

        A **list** hangs from the cursor - top-left on the anchor, the way every
        context menu behaves. A **pie** is centred on the cursor instead: that is
        what makes a Blender pie feel right, the pointer stays in the middle and
        every slot is the same distance away.

        Either way a panel that would run off the screen is moved back on.
        """
        screen = self._screen_for(anchor)
        try:
            area = screen.availableGeometry()
        except AttributeError:
            area = screen.geometry()

        if self._mode == PIE:
            # Centred, and slid just far enough to fit near an edge - a pie must
            # stay wrapped around the cursor, so it never flips to the other side.
            x = anchor.x() - self.width() // 2
            y = anchor.y() - self.height() // 2
            x = min(max(x, area.left()), max(area.left(), area.right() - self.width() + 1))
            y = min(max(y, area.top()), max(area.top(), area.bottom() - self.height() + 1))
            return QPoint(int(x), int(y))

        x, y = anchor.x(), anchor.y()
        if x + self.width() > area.right():
            x = anchor.x() - self.width()
        if y + self.height() > area.bottom():
            y = anchor.y() - self.height()
        # A cursor can sit where no screen is: the gap in an L-shaped desktop, or a
        # display that has just gone away. The panel still has to land on the screen
        # we picked, so clamp to it instead of trusting the anchor.
        x = min(max(x, area.left()), max(area.left(), area.right() - self.width() + 1))
        y = min(max(y, area.top()), max(area.top(), area.bottom() - self.height() + 1))
        return QPoint(int(x), int(y))

    def _fade_tick(self) -> None:
        step = 0.22
        value = min(1.0, self.windowOpacity() + step)
        self.setWindowOpacity(value)
        if value < 1.0 and self.isVisible():
            QTimer.singleShot(theme.FADE_MS // 5, self._fade_tick)

    def _click_outside(self, pos: QPoint | None = None) -> bool:
        """True when the left button is down somewhere outside our panels.

        The overlay never grabs the mouse (that would stop 3DCoat seeing clicks),
        so a click away from the menu has to be noticed by polling - that click
        still reaches 3DCoat and the menu simply closes, as in Blender.
        """
        if not is_key_down(VK_LBUTTON):
            return False
        if pos is None:
            try:
                from PySide6.QtGui import QCursor

                pos = QCursor.pos()
            except Exception:
                return False
        for panel in self.child_panels():
            if panel.isVisible() and panel.frameGeometry().contains(pos):
                return False
        return True

    def _escape(self) -> None:
        """Escape steps back out one level: the innermost panel first.

        Only the last panel goes, so a three-deep chain takes three presses - and
        its parent stays put, which is what "one level" means here.
        """
        panels = self.child_panels()
        if len(panels) > 1:
            panels[-2]._close_child()
            return
        self.dismiss()

    def _handle_key(self, vk: int) -> bool:
        """One key press is consumed by one visible panel."""
        panel = self.child_panels()[-1]
        self._cancel_grace()
        for visible in self.child_panels():
            visible._dwell.stop()
        if vk == VK_ESCAPE or (vk == VK_LEFT and panel.is_child):
            self._escape()
        elif vk in (VK_DOWN, VK_UP):
            panel._move_hover(1 if vk == VK_DOWN else -1)
        elif vk == VK_RETURN:
            panel._activate_hover()
        elif vk == VK_RIGHT:
            item = panel._hover_item()
            if item is not None and item.is_branch:
                panel._open_child(panel._hover, item)
        elif VK_1 <= vk < VK_1 + 9:
            index = vk - VK_1
            item = panel._digit_target(index)
            if item is not None:
                if panel._mode != PIE:
                    index = next(i for i, (_, row, _) in enumerate(panel._rows) if row is item)
                panel._hover = index
                panel._hover_button = panel._digit_button(index) if panel._mode == PIE else 0
                panel._ensure_visible(index)
                panel._dispatch(index, item)
        else:
            return False
        return True

    def _poll_keys(self) -> bool:
        # Snapshot every edge before acting. Enter and a digit in the same
        # frame cannot execute two actions or leak into a newly opened child.
        down = {key: is_key_down(key) for key in self._navigation_keys()}
        old, self._keys_down = self._keys_down, down
        for key, pressed in down.items():
            if pressed and not old.get(key):
                return self._handle_key(key)
        return False

    @staticmethod
    def _navigation_keys():
        return (VK_ESCAPE, VK_LEFT, VK_RIGHT, VK_RETURN, VK_UP, VK_DOWN,
                *range(VK_1, VK_1 + 9))

    def _move_hover(self, delta: int) -> None:
        """Visit every actionable button, including the rows of an inline stack."""
        if self._mode == PIE:
            targets = [(i, b) for i, slot in enumerate(self._pie_targets)
                       for b, row in enumerate(slot) if row.enabled and (row.clickable or row.is_branch)]
        else:
            targets = [(i, 0) for i in range(len(self._rows)) if self._is_actionable(i)]
        if not targets:
            return
        current = (self._hover, self._hover_button)
        index = targets.index(current) if current in targets else (-1 if delta > 0 else 0)
        self._hover, self._hover_button = targets[(index + delta) % len(targets)]
        self._ensure_visible(self._hover)
        self.update()

    def _hover_item(self) -> MenuItem | None:
        """The entry the cursor is on.

        In a pie a slot can stack several buttons (a small group), so the hovered
        slot alone is not the answer - the button inside it is.
        """
        if self._mode == PIE:
            targets = self._slot_targets(self._hover)
            if not targets:
                return None
            return targets[min(max(self._hover_button, 0), len(targets) - 1)]
        return self._item_at_index(self._hover)

    def _activate_hover(self) -> None:
        """Enter: unfold a group, otherwise run the highlighted entry."""
        item = self._hover_item()
        if item is not None:
            self._dispatch(self._hover, item)

    def _is_actionable(self, index: int) -> bool:
        item = self._item_at_index(index)
        return item is not None and item.enabled and (item.clickable or item.is_branch)

    def _digit_button(self, index: int) -> int:
        return next((i for i, row in enumerate(self._slot_targets(index))
                     if row.enabled and (row.clickable or row.is_branch)), -1)

    def _digit_target(self, index: int) -> MenuItem | None:
        """The entry the N-th digit points at (slot in a pie, row in a list)."""
        if self._mode == PIE:
            button = self._digit_button(index)
            return self._slot_targets(index)[button] if button >= 0 else None
        actionable = [i for i in range(len(self._rows)) if self._is_actionable(i)]
        if index >= len(actionable):
            return None
        return self._item_at_index(actionable[index])

    def _check_digits(self) -> bool:
        return self._poll_keys()

    def _draw_scrollbar(self, painter: QPainter) -> None:
        """Thin indicator on the right: this panel holds more than it shows."""
        track_h = self.height() - theme.PADDING * 2
        if track_h <= 0 or self._content_height <= 0 or not self._scroll_max:
            return
        thumb_h = max(24.0, track_h * self.height() / self._content_height)
        travel = max(0.0, track_h - thumb_h)
        top = theme.PADDING + travel * (self._scroll / self._scroll_max)
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor(*theme.BORDER))
        painter.drawRoundedRect(
            QRectF(self.width() - theme.PADDING - theme.SCROLLBAR_W + 1, top,
                   float(theme.SCROLLBAR_W), thumb_h),
            1.5, 1.5,
        )

    def wheelEvent(self, event) -> None:  # noqa: N802 (Qt naming)
        """Mouse wheel scrolls a long list (a pie never scrolls)."""
        if self._mode == PIE or not self._scroll_max:
            return
        self._dwell.stop()
        self._close_child()
        steps = event.angleDelta().y() / 120.0
        self._scroll = max(0, min(self._scroll_max,
                                  int(self._scroll - steps * theme.ROW_HEIGHT * 2)))
        self.update()

    def _on_poll(self) -> None:
        try:
            if self.is_child or not self.isVisible():
                return
            if not self._transient:
                # Preview keyboard input is explicitly forwarded by the editor.
                return
            if not system.foreground_is_current_process():
                self.dismiss()
                return
            self._sync_cursor()
            if self._click_outside():
                self.dismiss()
                return
            if self._poll_keys():
                self._release_armed = False
                return
            if self._release_armed and not is_key_down(self._trigger_vk):
                self._release_armed = False
                self._release_selection(_cursor_pos())
        except Exception:
            log("popup.poll failed", exc=True)
            self.dismiss()

    def _release_selection(self, pos: QPoint) -> None:
        """A tap, centre release or gap never runs the initial keyboard hover."""
        if (self._anchor is not None and
                (pos - self._anchor).manhattanLength() >= QApplication.startDragDistance()):
            for panel in reversed(self.child_panels()):
                if panel.isVisible() and panel.frameGeometry().contains(pos):
                    index, item = panel._target_at(panel.mapFromGlobal(pos))
                    if item is not None and item.clickable:
                        panel._dispatch(index, item)
                        return
                    break
        self.dismiss()

    def set_trigger_vk(self, vk: int) -> None:
        self._trigger_vk = int(vk or 0)
        self._keys_down = {key: is_key_down(key) for key in self._navigation_keys()}
        if self._trigger_vk:
            self._keys_down[self._trigger_vk] = True
        self._release_armed = bool(self._transient and self._trigger_vk
                                   and preferences.get("release_to_run") is True
                                   and is_key_down(self._trigger_vk))

    def dismiss(self) -> None:
        """Close this panel and every panel below it, running nothing."""
        try:
            self._poll.stop()
            self._dwell.stop()
            self._grace.stop()
            self._press_pos = None
            self._drag_slot = -1
            self._keys_down.clear()
            self._release_armed = False
            self._hover = -1
            self._hover_button = 0
            self._close_child()
            self.hide()
            self._trigger_vk = 0
            self.setWindowOpacity(1.0)
        except Exception:
            pass


# ---------------------------------------------------------------------------
# Action execution
# ---------------------------------------------------------------------------


def run_item(item: MenuItem) -> None:
    """Execute one menu entry (the implementation lives in ``core.runner``)."""
    runner.run_item(item)


# ---------------------------------------------------------------------------
# Manager (singleton - one overlay per process)
# ---------------------------------------------------------------------------


class PopupManager:
    """Owns the top-level overlay instance and its Qt bootstrap."""

    def __init__(self) -> None:
        self._popup: MenuPopup | None = None
        self._app = None

    def ensure_app(self):
        app = QApplication.instance()
        if app is None:
            app = QApplication([])
        if not isinstance(app, QApplication):
            raise RuntimeError("A running Qt Widgets application is required")
        self._app = app
        return app

    @property
    def popup(self) -> MenuPopup | None:
        return self._popup

    def set_transient(self, transient: bool) -> None:
        """Forward to the overlay (a preview panel never closes itself)."""
        if self._popup is not None:
            self._popup.set_transient(transient)

    def is_visible(self) -> bool:
        try:
            return bool(self._popup and self._popup.isVisible())
        except Exception:
            return False

    def show_menu(
        self,
        items: list[MenuItem],
        anchor: QPoint | None = None,
        trigger_vk: int = 0,
        title: str = "",
        mode: str = LIST,
        transient: bool = True,
    ) -> None:
        """Show (or refresh) the overlay at *anchor* (defaults to the cursor).

        *mode* picks the layout: ``LIST`` (vertical rows) or ``PIE`` (radial).
        ``transient=False`` is for the editor's preview: such a panel stays put
        until it is dismissed explicitly and never runs anything.
        """
        try:
            self.ensure_app()
            if self._popup is None:
                self._popup = MenuPopup()

            popup = self._popup
            popup.set_mode(mode)
            popup.set_transient(transient)

            show_items = list(items)
            if title and mode != PIE:
                # A list shows its name as a title row; a pie paints it in the hole.
                show_items = [title_item(title)] + show_items

            popup.set_items(show_items)
            popup.set_title(title)
            if anchor is None:
                anchor = _cursor_pos()
            popup.show_at(anchor, trigger_vk=trigger_vk)
        except Exception:
            log("show_menu failed", exc=True)

    def hide(self) -> None:
        if self._popup is not None:
            self._popup.dismiss()


def _cursor_pos() -> QPoint:
    """Cursor position in screen coordinates, via 3DCoat when available."""
    try:
        from PySide6.QtGui import QCursor
        return QCursor.pos()
    except Exception:
        return QPoint(200, 200)


_manager: PopupManager | None = None


def get_manager() -> PopupManager:
    global _manager
    if _manager is None:
        _manager = PopupManager()
    return _manager


def show_menu(items: list[MenuItem], anchor: QPoint | None = None,
              trigger_vk: int = 0, title: str = "", mode: str = LIST) -> None:
    get_manager().show_menu(items, anchor=anchor, trigger_vk=trigger_vk, title=title, mode=mode)


def hide_menu() -> None:
    get_manager().hide()


def tick() -> None:
    """Pump Qt events - call this once per frame from the cExtension hook."""
    try:
        app = QApplication.instance()
        if app is not None:
            app.processEvents()
    except Exception:
        pass
