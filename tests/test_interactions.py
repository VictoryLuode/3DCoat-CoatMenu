"""Qt mouse, keyboard, timer and layout checks. No native command or script runs."""
from __future__ import annotations

import unittest
from unittest.mock import patch

from harness import ProfileCase

from PySide6.QtCore import QPoint, QRect, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from coatmenu.core import preferences, show
from coatmenu.core.config import Menu
from coatmenu.core.menu_model import (
    EXPAND_PIE, LIST, PIE, POSITION_ANGLES, SCRIPT, MenuItem, header, sequence, submenu,
)
from coatmenu.ui import popup

APP = QApplication.instance() or QApplication([])


def cmd(name, position="auto"):
    return MenuItem(label=name, cid=name, position=position)


def click(panel, index, button=0):
    if panel._mode == PIE:
        pos = panel._slot_rects(index)[button].center().toPoint()
    else:
        y, _, h = panel._rows[index]
        pos = QPoint(panel.width() // 2, y + h // 2 - panel._scroll)
    QTest.mouseClick(panel, Qt.LeftButton, Qt.NoModifier, pos)


class Interactions(ProfileCase):
    def setUp(self):
        super().setUp()
        self.down = set()
        keys = patch.object(popup, "is_key_down", side_effect=lambda vk: vk in self.down)
        keys.start()
        self.addCleanup(keys.stop)

    def panel(self, rows, mode=LIST, preview=False, trigger=0):
        panel = popup.MenuPopup(mode=mode)
        panel.set_transient(not preview)
        panel.set_items(rows)
        panel.show_at(QPoint(350, 290), trigger)
        panel._poll.stop()
        self.addCleanup(panel.deleteLater)
        self.addCleanup(panel.dismiss)
        return panel

    def press(self, panel, *keys):
        self.down.update(keys)
        panel._on_poll()
        self.down.clear()
        panel._on_poll()

    def test_preview_is_inert_at_every_depth(self):
        script = MenuItem(label="Script", kind=SCRIPT, path="test.py")
        action = sequence("Pair", ["first", "second"])
        for mode in (LIST, PIE):
            rows = [cmd("Command"), script, action, submenu("group", [action])]
            rows[-1].expand = "panel"
            p = self.panel(rows, mode, preview=True)
            selected = []
            p.set_preview_callbacks(selected.append)
            for index in range(3):
                click(p, index)
                p._handle_key(popup.VK_1 + index)
            click(p, 3)
            self.assertFalse(p._child._transient)
            click(p._child, 0)
            p._handle_key(popup.VK_1)
            self.assertEqual([i.label for i in selected],
                             ["Command", "Command", "Script", "Script", "Pair", "Pair",
                              "group", "Pair", "Pair"])
            self.assertEqual(self.fake.calls, [])
            self.assertEqual(preferences.ids("recent"), [])
            self.assertTrue(p.isVisible())
            p.dismiss()
            self.assertFalse(p._dwell.isActive())

    def test_keyboard_only_deepest_panel(self):
        p = self.panel([submenu("Group", [cmd("Child1"), cmd("Child2")]), cmd("Root")])
        self.press(p, popup.VK_RETURN)
        self.press(p, popup.VK_DOWN)
        self.press(p, popup.VK_RETURN, popup.VK_1 + 1)
        self.assertEqual(self.fake.commands_run(), ["$Child1"])
        self.assertFalse(p.isVisible())
        p = self.panel([submenu("A", [submenu("B", [cmd("C")])]), cmd("Parent")])
        self.press(p, popup.VK_1)
        self.press(p, popup.VK_1)
        self.assertEqual(len(p.child_panels()), 3)
        self.down.add(popup.VK_ESCAPE)
        for _ in range(3):
            p._on_poll()
        self.assertEqual(len(p.child_panels()), 2)
        self.down.clear()
        p._on_poll()
        self.press(p, popup.VK_1)
        self.press(p, popup.VK_1)
        self.assertEqual(self.fake.commands_run(), ["$Child1", "$C"])

    def test_trigger_edges_and_release_mode(self):
        self.down.add(popup.VK_1)
        panel = self.panel([cmd("First")], trigger=popup.VK_1)
        panel._on_poll()
        self.assertEqual(self.fake.calls, [])
        self.down.clear()
        panel._on_poll()
        self.assertTrue(panel.isVisible())
        self.press(panel, popup.VK_1)
        self.assertEqual(self.fake.commands_run(), ["$First"])
        preferences.set_value("release_to_run", True)
        for hit in (False, True):
            self.down.add(ord("Q"))
            panel = self.panel([cmd("A"), cmd("B")], trigger=ord("Q"))
            pos = panel.mapToGlobal(QPoint(40, panel._rows[1][0] + 4)) if hit else panel._anchor
            self.down.clear()
            with patch.object(popup, "_cursor_pos", return_value=pos):
                panel._on_poll()
                panel._on_poll()
            self.assertFalse(panel.isVisible())
            self.assertEqual(len(self.fake.calls), 1 + int(hit))
        self.assertEqual(self.fake.commands_run(), ["$First", "$B"])

    def test_delayed_child_cancel_and_reanchor(self):
        p = self.panel([submenu("A", [cmd("B")])])
        p._hover = 0
        p._dwell.start()
        p.dismiss()
        self.assertFalse(p._dwell.isActive())
        p._on_dwell()
        QTest.qWait(p._dwell.interval() + 20)
        self.assertIsNone(p._child)
        mgr = popup.PopupManager()
        self.addCleanup(mgr.hide)
        mgr.show_menu([cmd("One")], QPoint(30, 30))
        second = QPoint(650, 560)
        mgr.show_menu([cmd("Two")], second)
        self.assertEqual(mgr.popup.pos(), mgr.popup._clamped_position(second))

    def test_button_geometry_matches_clicks(self):
        for count in range(1, 13):
            for pin in POSITION_ANGLES:
                items = [cmd("long " * (i % 4 + 1) + str(i)) for i in range(count)]
                items[0].position = pin
                if count >= 5:
                    items[1].position = pin
                    items[2] = submenu("Inline", [cmd("first"), cmd("second")])
                p = self.panel(items, PIE)
                if count == 4:
                    self.assertEqual(p._mode, PIE)
                rects = []
                for i, group in enumerate(p._pie_rects):
                    for j, rect in enumerate(group):
                        self.assertEqual(p._pie_hit(rect.center().toPoint()), (i, j))
                        self.assertTrue(p.rect().contains(rect.toAlignedRect()))
                        self.assertFalse(any(old.intersects(rect) for old in rects))
                        rects.append(rect)
                p.dismiss()
        p = self.panel([cmd("First", "right"), cmd("Other"), cmd("Third"), cmd("Fourth")], PIE)
        self.assertEqual(len(set(p._angles)), 4)
        click(p, 1)
        self.assertEqual(self.fake.commands_run(), ["$Other"])

    def test_empty_and_small_screen(self):
        blank = self.panel(show.list_rows(Menu("Empty", mode=PIE)), PIE)
        self.assertTrue(blank._rows[0][1].label)
        screen = type("Screen", (), {"availableGeometry": lambda self: QRect(0, 0, 260, 185)})()
        with patch.object(popup.MenuPopup, "_screen_for", return_value=screen):
            crowded = self.panel([cmd("A" * 1000 + str(i)) for i in range(40)], PIE)
            self.assertEqual(crowded._mode, LIST)
            self.assertEqual(crowded._requested_mode, PIE)
            self.assertLessEqual(crowded.width(), 260)
            self.assertLessEqual(crowded.height(), 185)
            self.assertGreater(crowded._scroll_max, 0)
        crowded.set_items([cmd("A"), cmd("B")])
        self.assertEqual(crowded._mode, PIE)

    def test_keyboard_skips_inline_headings_and_disabled_rows(self):
        muted = cmd("Muted")
        muted.enabled = False
        group = submenu("Group", [header("Read only"), muted, cmd("Enabled")])
        p = self.panel([group], PIE)
        self.assertEqual(p._digit_button(0), 2)
        self.press(p, popup.VK_1)
        self.assertEqual(self.fake.commands_run(), ["$Enabled"])
        p = self.panel([submenu("Empty", [header("Read only")])], PIE)
        self.press(p, popup.VK_1)
        self.assertTrue(p.isVisible())
        self.assertEqual(self.fake.commands_run(), ["$Enabled"])

    def test_secondary_monitor_clamps_parent_and_child(self):
        area = QRect(-810, -165, 790, 510)
        screen = type("Screen", (), {"availableGeometry": lambda self: area})()
        with patch.object(popup.MenuPopup, "_screen_for", return_value=screen):
            p = self.panel([submenu("Open", [cmd("Long" * 400)])])
            for corner in (area.topLeft(), area.bottomRight(), area.topRight(), area.bottomLeft()):
                p.show_at(corner)
                p._open_child(0)
                self.assertTrue(area.contains(p.frameGeometry()))
                self.assertTrue(area.contains(p._child.frameGeometry()))
            q = self.panel([cmd("A", "right")], PIE)
            q.show_at(area.topRight())
            self.assertTrue(area.contains(q.frameGeometry()))
            self.assertGreaterEqual(q.height(), 2 * popup.theme.PIE_CENTRE_RING)

    def test_nested_inline_and_pie_panels(self):
        inner = submenu("Inner", [cmd("X"), cmd("Y")])
        inner.expand = EXPAND_PIE
        outer = submenu("Outer", [inner, cmd("Z")])
        p = self.panel([outer], PIE)
        click(p, 0)
        self.assertEqual(p._child._mode, PIE)
        self.press(p, popup.VK_1 + 1)
        self.assertEqual(self.fake.commands_run(), ["$Y"])
        p = self.panel([header("Title"), outer])
        self.press(p, popup.VK_1)
        self.assertTrue(p._child.isVisible())
        self.press(p, popup.VK_1 + 1)
        self.assertEqual(self.fake.commands_run(), ["$Y", "$Z"])


if __name__ == "__main__":
    unittest.main()
