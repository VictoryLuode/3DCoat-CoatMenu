"""Each case gets a profile, runtime and host definitions outside the repository."""
from __future__ import annotations

import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from fake_coat import fake_definitions, install_fake_coat

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "coat_side"), str(ROOT / "install")]
os.environ.update(QT_QPA_PLATFORM="offscreen", COATMENU_FOREGROUND_CHECK="0")


class ProfileCase(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="coatmenu-regression-")
        self.addCleanup(folder.cleanup)
        self.tmp = Path(folder.name)
        self.root = self.tmp / "R&D 菜单" / "3DCoat2026"
        self.scripts = self.root / "UserPrefs/Scripts"
        self.ext = self.scripts / "cExtensions/CoatMenu"
        self.config = self.ext / "data/menus.json"
        self.config.parent.mkdir(parents=True)
        self.xml = self.scripts / "ExtraMenuItems/CoatMenu.xml"
        self.keys = self.root / "UserPrefs/Preferences/Options_Hotkeys.xml"
        self.keys.parent.mkdir()
        self.program = fake_definitions(self.root)
        self.fake = install_fake_coat(str(self.root.parent), install_root=str(self.program))
        env = patch.dict(os.environ, COATMENU_EXTENSION_DIR=str(self.ext),
                         COATMENU_DATA_DIR=str(self.config.parent),
                         COATMENU_DOCUMENTS=str(self.root.parent),
                         COATMENU_LOG_PATH=str(self.tmp / "test.log"),
                         COATMENU_DATA_ROOT=str(self.root))
        env.start()
        self.addCleanup(env.stop)
        from coatmenu.core import catalog, hotkeys, menus
        catalog.refresh()
        hotkeys.clear_cache()
        menus._config = menus._synced = None
        menus.registration.clear()
        menus._unconfirmed.clear()

    def write(self, data):
        self.config.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
