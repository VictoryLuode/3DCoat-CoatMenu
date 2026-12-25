"""Editor data-loss regression tests against an isolated profile."""
from __future__ import annotations

import json
import unittest
from unittest.mock import patch

from harness import ProfileCase
from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QFileDialog

from coatmenu.core import catalog, menus, menus_registry, preferences, storage, transfer
from coatmenu.core.config import MenuConfig
from coatmenu.ui.editor import CoatMenuEditor
from coatmenu.ui.library import Entry

APP = QApplication.instance() or QApplication([])


class Documents(ProfileCase):
    def editor(self, data=None):
        editor = CoatMenuEditor(MenuConfig.from_json(data) if data is not None else None)
        editor.show_editor()
        APP.processEvents()
        self.addCleanup(editor.deleteLater)
        self.addCleanup(editor.close_editor)
        return editor

    def test_collisions_reorder_rename_delete_and_reopen(self):
        names = ["Cut & Fill", "Cut_Fill", "A", "CoatMenu_A", "Editor", "Cut__Fill"]
        self.write({"menus": [{"name": name, "items": [name]} for name in names]})
        e = self.editor()
        original = {menu.name: mid for mid, menu in menus_registry.menu_ids(e._config)}
        e.select_menu(1)
        e.move_menu(-1)
        e.save()
        reloaded = transfer.read(self.config)
        for name, mid in original.items():
            self.assertIs(menus_registry.find_menu(reloaded, mid), reloaded.by_name(name))
            script = self.ext / "actions/menus" / (mid + ".py")
            self.assertIn(f"show_list({mid!r}", script.read_text(encoding="utf-8"))
        e.remove_menu()
        self.assertIsNotNone(e._config.by_name("Cut & Fill"))
        self.assertIsNone(e._config.by_name("Cut_Fill"))
        e.select_menu("CoatMenu_A")
        e._new_name.setText("Other")
        e.rename_menu()
        self.assertIsNotNone(e._config.by_name("A"))
        self.assertIsNone(e._config.by_name("CoatMenu_A"))
        e.duplicate_menu()
        self.assertEqual(e.current_menu.name, "Other 2")
        self.assertFalse(e.current_menu.preset)

    def test_mode_drop_history_and_directions(self):
        data = [{"name": "A", "items": ["1", "2", "3"]},
                {"name": "B", "items": [{"id": "Reset", "position": "left", "extra": [3]},
                                         {"script": "example.py", "position": "right"},
                                         {"cmds": ["X", "Y"], "position": "top"},
                                         {"name": "G", "items": ["Kid"], "position": "bottom"}]}]
        self.write(data)
        original = self.config.read_bytes()
        e = self.editor()
        tree = e._tree
        tree.addTopLevelItem(tree.takeTopLevelItem(0))
        e._after_drop()
        e.select_menu(1)  # switching before the queued Qt callback must still record the drop
        self.assertTrue(e._dirty)
        self.assertEqual([i.cid for i in e._config.menus[0].items], ["2", "3", "1"])
        e._mode_combo.setCurrentIndex(1)
        APP.processEvents()
        self.assertEqual(self.config.read_bytes(), original)
        self.assertEqual(len(e._undo), 3)
        self.assertIsNone(tree.itemWidget(tree.topLevelItem(3).child(0), 2))
        e.undo()
        self.assertEqual(e.current_menu.mode, "list")
        e.undo()
        self.assertFalse(e._dirty)
        e.redo()
        e.redo()
        e.save()
        restored = transfer.read(self.config)
        self.assertEqual([item.position for item in restored.menus[1].items],
                         ["left", "right", "top", "bottom"])
        self.assertEqual(restored.menus[1].items[0].extra, {"extra": [3]})
        self.assertEqual(storage.backups(str(self.config))[0].read_bytes(), original)
        e._tree.setCurrentItem(None)
        e.add_submenu()
        self.assertIsNotNone(tree.itemWidget(tree.currentItem(), 1))

    def test_live_preview_click_drag_and_keyboard(self):
        e = self.editor([{"name": "Test", "mode": "pie", "items": ["A", "B", "C", "D"]}])
        e.preview_menu()
        panel = e._preview
        QTest.mouseClick(panel, Qt.LeftButton, Qt.NoModifier, panel._slot_centre(1))
        self.assertIs(e._tree.currentItem(), e._tree.topLevelItem(1))
        row = e._tree.topLevelItem(2)
        e._tree.setCurrentItem(row)
        self.assertEqual(panel._hover, 2)
        row.setText(0, "Updated")
        APP.processEvents()
        self.assertEqual(panel._pie_items[2].label, "Updated")
        start = panel._slot_centre(2)
        end = panel._centre_point().toPoint() - QPoint(80, 0)
        QTest.mousePress(panel, Qt.LeftButton, Qt.NoModifier, start)
        QTest.mouseMove(panel, end)
        QTest.mouseRelease(panel, Qt.LeftButton, Qt.NoModifier, end)
        APP.processEvents()
        self.assertEqual(e.current_menu.items[2].position, "left")
        QTest.keyClick(e._preview_button, Qt.Key_1)
        self.assertEqual(e._tree.currentItem().text(0), "A")
        self.assertEqual(self.fake.calls, [])
        e.undo()
        self.assertEqual(e.current_menu.items[2].position, "auto")

    def test_batch_preflight_split_and_capacity(self):
        e = self.editor([{"name": "Many", "items": []}])
        e._source_rows = [Entry(f"Tool {i}", f"ID{i}", f"Tool {i}", "command") for i in range(734)]
        e._filter_sources()
        e.add_all_sources()
        self.assertEqual(e._tree.topLevelItemCount(), 0)
        e.confirm_batch()
        def sizes():
            return [len(menu.items) for menu in e._config.menus]

        self.assertEqual(sizes(), [200, 200, 200, 134])
        e.undo()
        self.assertEqual(sizes(), [0])
        e.redo()
        e._tree.setCurrentItem(e._tree.topLevelItem(0))
        e.duplicate_row()
        e.add_header()
        e.add_submenu()
        e.add_separator()
        e.copy_selected_to_list("Many 2")
        e.move_selected_to_list("Many 2")
        self.assertEqual(sizes(), [200, 200, 200, 134])
        e.save()
        self.assertFalse(transfer.read(self.config).dropped_entries)
        self.assertEqual(transfer.read(self.config).to_json(), e._config.to_json())
        full = self.editor([{"name": str(i), "items": [{"name": "G", "items": ["cmd"]}]}
                            for i in range(40)])
        full._tree.setCurrentItem(full._tree.topLevelItem(0))
        full.promote_submenu()
        full.duplicate_menu()
        full._new_name.setText("Too many")
        full.add_menu()
        self.assertEqual(len(full._config.menus), 40)
        self.assertEqual(full.current_menu.items[0].children[0].cid, "cmd")
        self.assertFalse(full._dirty)

    def test_capacity_readonly_and_original_export(self):
        for count in (199, 200, 201):
            doc = MenuConfig.from_json([{"name": "G", "items": [
                {"name": "Nested", "items": ["A"] * count}]}])
            self.assertEqual(doc.dropped_entries, count > 200)
            if count > 200:
                with self.assertRaises(ValueError):
                    doc.validate()
            else:
                doc.validate()
        self.write({"menus": [{"name": "G", "items": ["A"] * 201}]})
        original = self.config.read_bytes()
        e = self.editor()
        self.assertFalse(e._save_button.isEnabled())
        self.assertTrue(e._tree.isEnabled())
        last = e._tree.topLevelItem(199)
        self.assertFalse(last.flags() & Qt.ItemIsEditable)
        e._tree.scrollToItem(last)
        self.assertGreater(e._tree.verticalScrollBar().value(), 0)
        e._restore(e._state())
        self.assertTrue(e._config.dropped_entries)
        self.assertIn("G: 201 rows", e._config.load_issue)
        e.add_separator()
        e.save()
        self.assertEqual(self.config.read_bytes(), original)
        dest = self.tmp / "copy.json"
        with patch.object(QFileDialog, "getSaveFileName", return_value=(str(dest), "json")):
            e.export_config()
        self.assertEqual(dest.read_bytes(), original)
        other = self.editor([{"name": "Unchanged", "items": []}])
        other.review_file(str(dest))
        self.assertEqual(other.current_menu.name, "Unchanged")
        self.assertFalse(other._dirty)

    def test_edit_snapshot_belongs_to_the_bytes_that_were_read(self):
        self.write([{"name": "Original", "items": ["A"]}])
        first = self.config.stat()
        menus.ensure_config()
        self.write([{"name": "External", "items": ["B"]}])
        import os
        os.utime(self.config, ns=(first.st_atime_ns, first.st_mtime_ns))
        e = self.editor()
        self.assertEqual(e.current_menu.name, "External")
        e.add_header()
        synchronize = menus.retry_sync

        def replace_after_write(register):
            self.write([{"name": "After", "items": ["ABC"]}])
            return synchronize(register)
        with patch.object(menus, "retry_sync", side_effect=replace_after_write):
            e.save()
        e.add_separator()
        e.save()
        self.assertIn("changed on disk", e._status.text())
        self.assertEqual(transfer.read(self.config).menus[0].name, "After")

    def test_save_conflict_reload_and_registration_retry(self):
        self.write([{"name": "A", "items": ["A"]}])
        e = self.editor()
        e.add_header()
        self.write([{"name": "Outside", "items": ["B"]}])
        outside = self.config.read_bytes()
        e.save()
        self.assertIn("changed on disk", e._status.text())
        self.assertTrue(e._dirty)
        self.assertEqual(self.config.read_bytes(), outside)
        e.reload_disk()
        self.assertEqual(e.current_menu.name, "Outside")
        e.undo()
        self.assertEqual(e.current_menu.name, "A")
        self.assertTrue(e._dirty)
        with patch.object(menus, "log"), patch.object(menus, "sync", side_effect=OSError("locked XML")):
            e.save()
        self.assertTrue(e._sync_pending)
        self.assertFalse(e._dirty)
        self.assertIn("locked XML", e._status.text())
        saved = self.config.read_bytes()
        e.add_separator()
        e.retry_registration()
        self.assertTrue(e._dirty)
        self.assertFalse(e._sync_pending)
        self.assertEqual(saved, self.config.read_bytes())
        self.assertEqual(storage.backups(str(self.config))[0].read_bytes(), outside)

    def test_import_diff_default_skip_copy_replace_and_export(self):
        self.write([{"name": "Local", "items": ["A"]}])
        e = self.editor()
        data = [{"name": "Local", "items": ["B"]}, {"name": "New", "items": [{"script": "s.py"}]}]
        path = self.tmp / "import.json"
        path.write_text(json.dumps(data), encoding="utf-8")
        e.review_file(str(path))
        d = e._transfer_dialog
        self.assertIn("New", d.diff.toPlainText())
        self.assertEqual(d.candidate.menus[0].items[0].cid, "A")
        d.rows[0][0].setCheckState(0, Qt.Checked)
        self.assertEqual(d.candidate.by_name("Local 2").items[0].cid, "B")
        d.rows[0][1].setCurrentIndex(1)
        self.assertEqual(d.candidate.by_name("Local").items[0].cid, "B")
        d.accept()
        e._mode_combo.setCurrentIndex(1)
        self.assertEqual(transfer.read(self.config).menus[0].items[0].cid, "A")
        e.undo()
        e.undo()
        self.assertEqual(len(e._config.menus), 1)
        e.redo()
        e.select_menu("New")
        self.assertIn("Missing scripts", e._warnings.text())
        e._tree.setCurrentItem(e._tree.topLevelItem(0))
        script = self.tmp / "linked.py"
        script.write_text("raise Exception()", encoding="utf-8")
        with patch.object(QFileDialog, "getOpenFileName", return_value=(str(script), "")):
            e.relink_script()
        self.assertEqual(e.current_menu.items[0].path, str(script))
        with patch.object(QFileDialog, "getSaveFileName", return_value=(str(path), "")):
            e.export_config(single=True)
        self.assertEqual([m.name for m in transfer.read(path).menus], ["New"])
        self.assertFalse(self.fake.calls)

    def test_unknown_custom_tool_is_informational_only(self):
        e = self.editor([{"name": "Test", "items": []}])
        unknown = catalog.CommandEntry("Missing", "Missing", source="unresolved")
        with patch.object(catalog, "read_my_tools", return_value=[unknown]):
            e._source_kind.setCurrentIndex(1)
            self.assertEqual(e._source_list.count(), 1)
            self.assertFalse(e._add_all.isEnabled())
            self.assertFalse(e._source_list.model().index(0, 0).flags() & Qt.ItemIsEnabled)
            e.add_all_sources()
            e.add_source_item()
            self.assertFalse(e._dirty)
            self.assertFalse(e.current_menu.items)

    def test_search_favorites_refresh_and_language(self):
        self.fake.ui.getCurrentLanguage = lambda: "Chinese"
        self.keys.write_text("<OneHotKey><ID>ResampleSurface</ID><Room>Voxels</Room></OneHotKey>")
        e = self.editor([{"name": "Custom", "items": []}])
        self.assertEqual(e._source_kind.currentText(), "3DCoat 命令")
        with patch.object(catalog, "read_all_commands", side_effect=AssertionError):
            e._search.setText("rsmp vox")
        self.assertEqual(e._source_list.count(), 1)
        e._source_list.select_row(0)
        e.toggle_favorite()
        e._source_kind.setCurrentIndex(3)
        self.assertEqual(e._source_list.count(), 1)
        e._source_list.select_row(0)
        e.add_source_item()
        e._change_language("en")
        self.assertEqual(e._source_kind.currentText(), "Favorites")
        self.assertEqual(e.current_menu.items[0].cid, "ResampleSurface")
        self.assertTrue(e._dirty)
        preferences.record_recent("ResampleSurface")
        e._source_kind.setCurrentIndex(4)
        self.assertEqual(e._source_list.count(), 1)
        self.keys.write_text("<OneHotKey><ID>NewID</ID></OneHotKey>")
        e._source_kind.setCurrentIndex(0)
        e._search.setText("NewID")
        self.assertEqual(e._source_list.count(), 1)
        self.keys.write_text("<OneHotKey><ID>OtherID</ID></OneHotKey>")
        e._search.setText("OtherID")
        self.assertEqual(e._source_list.count(), 0)
        e.refresh_catalog()
        self.assertEqual(e._source_list.count(), 1)

    def test_builtin_repair_is_only_a_preview_and_separate_draft(self):
        self.write([{"name": "My Add", "preset": "prims/1", "items": ["Private"]}])
        original = self.config.read_bytes()
        e = self.editor()
        e.compare_builtins()
        dialog = e._builtin_dialog
        self.assertEqual(dialog.selected().name, "Add")
        self.assertIn("Private", dialog.diff.toPlainText())
        dialog.inspect.click()
        self.assertTrue(dialog.preview.isVisible())
        self.assertFalse(dialog.preview._transient)
        self.assertFalse(e._dirty)
        dialog.copy.click()
        self.assertEqual(e._config.menus[0].items[0].cid, "Private")
        self.assertTrue(e._dirty)
        self.assertEqual(len(e._config.menus), 2)
        self.assertFalse(e.current_menu.preset)
        self.assertTrue(e.current_menu.items)
        self.assertFalse(self.fake.calls)
        e.undo()
        self.assertFalse(e._dirty)
        self.assertEqual(self.config.read_bytes(), original)

    def test_room_preview_and_routing(self):
        self.fake.ui.currentRoom = lambda: "Sculpt"
        self.fake.ui.roomsCount = lambda: 2
        self.fake.ui.roomName = lambda i: ("Sculpt", "Paint")[i]
        self.fake.ui.roomID = lambda i: ("Voxels", "Paint")[i]
        self.write([{"name": "A", "items": ["A"]}, {"name": "B", "items": ["B"]}])
        e = self.editor()
        e.edit_rooms()
        dialog = e._rooms_dialog
        dialog.combos["Voxels"].setCurrentIndex(1)
        dialog.preview_selected()
        self.assertEqual(dialog.preview._title, "B")
        dialog.accept()
        e.save()
        from coatmenu.core import show
        with patch.object(show.popup, "show_menu") as display:
            show.show_list("CoatMenu_A")
            self.assertEqual(display.call_args.kwargs["title"], "B")
            self.fake.ui.currentRoom = lambda: "Paint"
            show.show_list("CoatMenu_A")
            self.assertEqual(display.call_args.kwargs["title"], "A")
        self.assertFalse(self.fake.calls)
        self.assertFalse(self.keys.exists())


if __name__ == "__main__":
    unittest.main()
