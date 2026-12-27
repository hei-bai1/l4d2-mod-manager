from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from first_run import SetupError, _candidate, create_initial_catalog  # noqa: E402
from manager_core import ModManagerCore  # noqa: E402


class FirstRunTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.game = self.root / "SteamLibrary" / "steamapps" / "common" / "Left 4 Dead 2"
        self.left = self.game / "left4dead2"
        (self.left / "addons").mkdir(parents=True)
        (self.left / "left4dead2.exe").write_bytes(b"MZ-test")
        self.manager = self.root / "manager"
        self.manager.mkdir()
        self.catalog = self.manager / "catalog.json"

    def tearDown(self):
        self.tmp.cleanup()

    def test_detector_accepts_real_game_layout_and_rejects_unrelated_folder(self):
        found = _candidate(self.game, "unit")
        self.assertTrue(found["found"])
        self.assertEqual(Path(found["game_root"]), self.game.resolve())
        self.assertEqual(Path(found["addons_root"]), (self.left / "addons").resolve())
        (self.root / "Other Game" / "left4dead2").mkdir(parents=True)
        self.assertIsNone(_candidate(self.root / "Other Game", "unit"))

    def test_empty_initialization_creates_portable_catalog_and_is_not_overwritten(self):
        catalog = create_initial_catalog(self.manager, self.catalog, str(self.game))
        self.assertEqual(catalog["schema"], 2)
        self.assertEqual(catalog["addons_root"], str((self.left / "addons").resolve()))
        self.assertEqual(catalog["library_root"], str((self.game / "L4D2模组方案库").resolve()))
        self.assertEqual(catalog["inbox_path"], str((self.game / "L4D2新模组待导入").resolve()))
        self.assertEqual([(s["key"], s["mod_count"]) for s in catalog["schemes"]], [("通用", 0)])
        self.assertTrue((self.game / "L4D2模组方案库" / "通用模组").is_dir())
        self.assertTrue((self.game / "L4D2新模组待导入" / "使用说明.txt").is_file())
        state = ModManagerCore(catalog, history_path=self.manager / "history.jsonl", game_running_fn=lambda: False).scan()
        self.assertEqual((state["total_mod_count"], state["total_vpk_count"], state["blocking"]), (0, 0, False))
        original = self.catalog.read_bytes()
        with self.assertRaises(SetupError) as again:
            create_initial_catalog(self.manager, self.catalog, str(self.game))
        self.assertEqual(again.exception.code, "ALREADY_INITIALIZED")
        self.assertEqual(self.catalog.read_bytes(), original)

    def test_initialization_accepts_left4dead2_subfolder_and_custom_dirs_but_rejects_overlap(self):
        library = self.root / "MyMods"
        inbox = self.root / "Incoming"
        cat = create_initial_catalog(self.manager, self.catalog, str(self.left), str(library), str(inbox))
        self.assertEqual(cat["addons_root"], str((self.left / "addons").resolve()))
        self.assertEqual(cat["library_root"], str(library.resolve()))
        self.assertEqual(cat["inbox_path"], str(inbox.resolve()))
        self.assertTrue((library / "通用模组").is_dir())
        # Fresh targets for rejected path cases (catalog itself is not created).
        with self.assertRaises(SetupError) as overlap:
            create_initial_catalog(self.manager, self.manager / "other.json", str(self.game), str(self.left / "addons"), str(self.root / "x"))
        self.assertEqual(overlap.exception.code, "BAD_PATH")
        with self.assertRaises(SetupError) as same:
            create_initial_catalog(self.manager, self.manager / "other.json", str(self.game), str(self.root / "same"), str(self.root / "same"))
        self.assertEqual(same.exception.code, "BAD_PATH")
        with self.assertRaises(SetupError) as missing:
            create_initial_catalog(self.manager, self.manager / "other.json", str(self.root / "not-game"))
        self.assertEqual(missing.exception.code, "GAME_NOT_FOUND")


if __name__ == "__main__":
    unittest.main(verbosity=2)
