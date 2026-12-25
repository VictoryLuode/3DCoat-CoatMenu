"""Tests that failed outside the old suite. Never touch a live profile."""
from __future__ import annotations

from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from xml.sax.saxutils import escape

from harness import ProfileCase, ROOT

from coatmenu.core import (
    bindings, catalog, doctor, hotkeys, menus, menus_registry, presets, storage, transfer,
)
from coatmenu.core.config import Menu, MenuConfig
from coatmenu.core.menu_model import COMMAND, flatten
import install


class Recovery(ProfileCase):
    def invoke(self, *args, ok=True):
        result = subprocess.run([sys.executable, str(ROOT / "install/install.py"),
                                 "--documents", str(self.root), *args],
                                text=True, capture_output=True)
        self.assertEqual(result.returncode == 0, ok, result.stdout + result.stderr)
        return result

    def test_markerless_and_hotkeys_only_wait_for_first_host_start(self):
        (self.root / "executable.txt").unlink()
        self.keys.write_text("<OneHotKey><ID>Resample</ID></OneHotKey>", encoding="utf-8")
        for _ in range(2):
            self.assertIn("waiting for native", self.invoke().stdout)
            self.assertFalse(self.config.exists())
            self.assertTrue(self.xml.exists())
        cfg = menus.ensure_config()
        self.assertEqual([m.name for m in cfg.menus], list(presets.DEFAULT_LISTS))
        self.assertEqual(transfer.read(self.config).to_json(), cfg.to_json())
        self.assertTrue(cfg.by_name("Add").items[0].cmds)

    def test_existing_preserved_when_adding_whole_menus(self):
        original = '{"name":"Hand made","version":9,"custom":[1,2], "items":[' \
                   '{"id":"A","position":"left","unknown":"kept"}]}'
        content = ('\ufeff{\r\n  "pluginX": {"menus": [2]}, "lists": [' + original +
                   '], "removed": ["shade"], "untouched":true }').encode()
        self.config.write_bytes(content)
        self.invoke()
        saved = self.config.read_bytes()
        self.assertIn(original.encode(), saved)
        self.assertTrue(saved.startswith(content[:30]))
        self.assertEqual(storage.backups(str(self.config))[0].read_bytes(), content)
        doc = transfer.read(self.config)
        self.assertEqual([m.name for m in doc.menus], ["Hand made", "QuickTool", "Add"])
        self.assertEqual(doc.removed_presets, ["shade"])
        self.invoke()
        self.assertEqual(self.config.read_bytes(), saved)

    def test_empty_config_beats_stale_backup(self):
        self.write({"menus": [], "removed": ["quicktool", "shade", "prims"]})
        old = self.root / "CoatMenu-menus-backup.json"
        old.write_text('[{"name":"old","items":["A"]}]')
        original = self.config.read_bytes()
        self.invoke()
        self.assertEqual(menus.ensure_config().menus, [])
        self.assertEqual(self.config.read_bytes(), original)
        self.config.unlink()
        old.write_text(json.dumps([{"name": "99", "items": ["A"] * 201}]))
        self.invoke(ok=False)
        self.assertFalse(self.config.exists())
        self.assertEqual(len(json.loads(old.read_text())[0]["items"]), 201)

    def test_capacity_39_40_41_no_truncated_sync(self):
        for count in (39, 40, 41):
            self.write([{"name": str(i), "items": []} for i in range(count)])
            raw = self.config.read_bytes()
            self.invoke()
            self.assertEqual(raw, self.config.read_bytes())
            loaded = MenuConfig.load(str(self.config))
            self.assertEqual(loaded.dropped_entries, count > 40)
        launcher = self.ext / "actions/menus/CoatMenu_39.py"
        self.assertTrue(launcher.is_file())
        self.write([{"name": "Only", "items": ["A"] * 201}])
        self.invoke()
        self.assertTrue(menus.ensure_config().dropped_entries)
        self.assertTrue(launcher.is_file())
        self.assertIn("READ-ONLY", doctor.config_line())

    def test_bad_shape_quarantined_preserving_launchers(self):
        self.invoke()
        launcher = self.ext / "actions/menus/CoatMenu_Add.py"
        self.write([{"name": "Broken", "items": [{"name": "Sub", "items": 12}]}])
        original = self.config.read_bytes()
        self.assertIn("Broken/1", doctor.config_line())
        with self.assertRaises(ValueError):
            menus.ensure_config()
        self.assertTrue(launcher.exists())
        self.assertFalse(self.config.exists())
        preserved = list(self.config.parent.glob("menus.json.unreadable-*"))
        self.assertEqual(len(preserved), 1)
        self.assertEqual(preserved[0].read_bytes(), original)
        self.invoke(ok=False)
        with self.assertRaises(ValueError):
            menus.ensure_config()
        self.assertIn("QUARANTINED", doctor.report())

    def test_duplicate_keys_and_nested_row_locations(self):
        self.config.write_text('{"menus": [{"name":"First"}],"menus":[]}')
        self.assertIn("Duplicate field", doctor.config_line())
        self.invoke(ok=False)
        self.assertFalse(self.config.exists())
        self.write([{"name": "Top", "items": [{"name": "More", "items": ["A", {"unknown": 1}]}]}])
        self.assertIn("Top/1 More/2", doctor.config_line())
        self.write([{"name": "Duplicate"}, {"name": "DUPLICATE"}])
        self.assertIn("duplicate name", doctor.config_line())
        self.assertTrue(menus.ensure_config().dropped_entries)

    def test_legacy_uninstall_and_verified_backup(self):
        legacy = self.config.with_name("lists.json")
        raw = b'{"lists":[{"name":"My menu","items":["A"]}]}'
        legacy.write_bytes(raw)
        personal = self.ext / "personal/keep.py"
        personal.parent.mkdir()
        personal.write_text("# private")
        # A successful copy call with wrong contents must still prevent removal.
        with patch.object(install.shutil, "copy2", side_effect=lambda _, dst: Path(dst).write_bytes(b"")):
            with redirect_stdout(io.StringIO()):
                self.assertNotEqual(install.uninstall(str(self.root)), 0)
        self.assertEqual(legacy.read_bytes(), raw)
        self.invoke("--uninstall")
        self.assertEqual((self.root / "CoatMenu-menus-backup.json").read_bytes(), raw)
        self.assertEqual(personal.read_text(), "# private")
        self.invoke()
        self.assertIsNotNone(transfer.read(self.config).by_name("My menu"))

    def test_only_confirmed_launchers_and_xml_are_owned(self):
        self.xml.parent.mkdir()
        folder = self.ext / "actions/menus"
        folder.mkdir(parents=True)
        custom = folder / "personal.py"
        custom.write_text("# user script")
        actual = folder / "CoatMenu_Removed.py"
        other = self.ext.with_name("CoatMenuOther") / "actions/menus/CoatMenu_Removed.py"

        def xml(name, target, duplicate=False):
            path = self.xml.with_name(name + ".xml")
            inner = (f"<MenuItem>CoatMenu_Removed</MenuItem>"
                     f"<Command>script:{escape(str(target))}</Command>")
            path.write_text(f"<Root>{inner * (2 if duplicate else 1)}</Root>", encoding="utf-8")
            return path
        mine = xml("Owned", actual)
        foreign = [xml("CoatMenu_Removed", other), xml("CoatMenu_Foreign", custom),
                   xml("Mixed", actual, True)]
        uncertain = self.xml.with_name("CoatMenu_Unknown.xml")
        uncertain.write_text("not xml")
        foreign.extend([custom, uncertain])
        self.invoke()
        self.assertFalse(mine.exists())
        self.assertTrue(all(path.exists() for path in foreign))
        self.invoke("--uninstall")
        self.assertTrue(all(path.exists() for path in foreign))
        self.assertFalse(self.xml.exists())

    def test_ambiguous_xml_and_launchers_preserved(self):
        self.invoke()
        original = self.xml.read_text(encoding="utf-8")
        mixed = original.replace("CoatMenu_Show.py", "SomeoneElse.py")
        self.xml.write_text(mixed, encoding="utf-8")
        self.invoke(ok=False)
        self.assertEqual(self.xml.read_text(encoding="utf-8"), mixed)
        self.xml.write_text(original, encoding="utf-8")
        custom = self.ext / "actions/menus/CoatMenu_Add.py"
        custom.write_text("# private code")
        self.invoke(ok=False)
        self.xml.write_text(mixed, encoding="utf-8")
        result = self.invoke("--uninstall")
        self.assertIn("Unrecognized menu XML preserved", result.stdout)
        self.assertEqual(self.xml.read_text(encoding="utf-8"), mixed)
        self.assertEqual(custom.read_text(), "# private code")

    def test_locked_xml_and_unrecoverable_menu_do_not_succeed_silently(self):
        self.invoke()
        with (patch.object(menus_registry, "persisted_menu_items",
                           return_value=[("CoatMenu_Stale", "locked.xml")]),
              patch.object(menus_registry.os, "remove", side_effect=PermissionError("locked")),
              patch.object(menus, "log")):
            result = menus.save_config(MenuConfig.load(str(self.config)))
        self.assertIn("locked", result["sync_error"])
        self.assertNotIn("sync_error", menus.retry_sync())
        self.write([{"name": "Large", "items": ["A"] * 201}])
        original = self.config.read_bytes()
        self.invoke("--uninstall", ok=False)
        self.assertEqual(self.config.read_bytes(), original)
        self.assertTrue((self.ext / "CoatMenu.py").exists())
        self.assertFalse((self.root / "CoatMenu-menus-backup.json").exists())

    def test_startup_keeps_bom_mixed_bytes_and_foreign_extensions(self):
        startup = self.ext.parent / "startup.txt"
        raw = b"\xef\xbb\xbfQT\r\nSomething\x80\r\nCoatMenuOther\r\n"
        startup.write_bytes(raw)
        self.invoke()
        self.invoke()
        self.assertEqual(startup.read_bytes(), raw + b"CoatMenu\r\n")
        startup.write_bytes(b"\xef\xbb\xbfCoatMenu\r\n" + raw[3:])
        self.invoke("--uninstall")
        self.assertEqual(startup.read_bytes(), raw)

    def test_only_native_definitions_and_one_snapshot(self):
        self.keys.write_text("<OneHotKey><ID>Injected</ID></OneHotKey>")
        native = self.program / "UserPrefs/StdScripts/cTemplates"
        native.mkdir(parents=True)
        native.joinpath("sculptTools.py").write_text(
            'coat.tools_item("[extension]Sculpt_Array")  # Array\n'
            'coat.tools_item("[extension]VoxLayer")  # Vox Layer\n'
            '# coat.tools_item("[extension]SCULPT_CLONE")\n')
        self.assertNotIn("injected", catalog.known_command_ids())
        with patch.object(presets, "_universe", wraps=presets._universe) as universe:
            fresh = presets.default_lists()
        self.assertEqual(universe.call_count, 1)
        ids = [row.cid for row in flatten(fresh[0].items) if row.kind == COMMAND]
        self.assertIn("[extension]Sculpt_Array", ids)
        self.assertIn("[extension]VoxLayer", ids)
        self.assertNotIn("[extension]SCULPT_CLONE", ids)
        self.assertFalse(presets.primitives_list(universe={"prm_sphereprim"}).items)
        saved = MenuConfig(menus=fresh)
        with patch.object(presets, "_universe", side_effect=AssertionError):
            self.assertEqual(presets.install_presets(saved), [])

    def test_host_registration_failure_fallback_and_read_only_diagnostics(self):
        import coat
        cfg = MenuConfig([Menu("Local")])
        with patch.object(self.fake.ui, "addTranslation", side_effect=RuntimeError("lang")):
            self.assertEqual(menus.register_menu_items(cfg), 1)
        self.fake.menu_items.clear()
        with patch.object(self.fake.ui, "insertInMenu", return_value=False):
            self.assertEqual(menus.register_menu_items(cfg), 0)
            self.assertEqual(menus.registration["CoatMenu_Local"], "failed")
        with (patch.object(self.fake.ui, "checkIfMenuItemInserted", side_effect=AttributeError),
              patch.object(self.fake.ui, "insertInMenu", return_value=None) as insert):
            menus.register_menu_items(cfg)
            menus.register_menu_items(cfg)
            self.assertEqual(insert.call_count, 1)
            self.assertEqual(menus.registration["CoatMenu_Local"], "unconfirmed")
        coat.GetCurrentToolID = lambda: "Active"
        with patch.object(catalog, "read_my_tools", return_value=[SimpleNamespace(cid="Probe")]):
            passive = doctor.report(cfg)
            self.assertFalse(self.fake.calls)
            self.assertNotIn(str(self.root), doctor.shareable(passive))
            log = doctor.report(cfg, probe=True)
            self.assertIn("restored", log)
            self.assertEqual(self.fake.commands_run(), ["$Probe", "$Active"])

    def test_native_cache_reacts_to_new_and_changed_panels(self):
        ids = catalog.known_command_ids()
        self.assertTrue(ids)
        ids.add("badcachedid")
        with patch.object(catalog, "_read_text", side_effect=AssertionError):
            self.assertNotIn("badcachedid", catalog.known_command_ids())
        root = self.program / "UserPrefs/StdScripts/cTemplates"
        root.mkdir(parents=True, exist_ok=True)
        panel = root / "paint.py"
        panel.write_text('coat.tools_item("NativeOne")')
        self.assertIn("nativeone", catalog.known_command_ids())
        panel.write_text('coat.tools_item("NativeOther")')
        again = catalog.known_command_ids()
        self.assertNotIn("nativeone", again)
        self.assertIn("nativeother", again)
        for malformed in ("ß", "F0", "F99", "NUM14", "KEY_8000", "KEY_-1", "F²"):
            self.assertEqual(hotkeys.code_to_vk(malformed), 0)

    def test_binding_scopes_and_script_alias(self):
        cfg = MenuConfig([Menu("Alpha"), Menu("Beta"), Menu("Gamma")])
        script = self.ext / "actions/menus/CoatMenu_Beta.py"

        def key(mid, room, code):
            return (f"<OneHotKey><ID>{escape(str(mid))}</ID>"
                    f"<Room>{room}</Room><Code>{code}</Code></OneHotKey>")

        raw = key("CoatMenu_Alpha", "Voxels", "Q") + key(f"execute:{script}", "Paint", "Q")
        self.keys.write_text(raw, encoding="utf-8")
        self.fake.ui.currentRoom = lambda: "Voxels"
        first = bindings.describe(cfg)
        self.assertFalse(first.conflicts)
        self.assertIn("Q", first.for_menu("Beta"))
        self.assertIn("script", first.details["Beta"][0])
        self.assertEqual(hotkeys.find_trigger_vk(["execute:" + str(script)]), 0)
        self.fake.ui.currentRoom = lambda: "Paint"
        self.assertEqual(hotkeys.find_trigger_vk(["execute:" + str(script)]), ord("Q"))
        raw += key("CoatMenu_Gamma", "", "Q") + key("CoatMenu_List_Old", "", "B")
        self.keys.write_text(raw, encoding="utf-8")
        report = bindings.describe(cfg)
        self.assertEqual(len(report.conflicts), 2)
        self.assertIn("CoatMenu_List_Old", str(report.legacy))
        self.assertEqual(self.keys.read_text(encoding="utf-8"), raw)


if __name__ == "__main__":
    unittest.main()
