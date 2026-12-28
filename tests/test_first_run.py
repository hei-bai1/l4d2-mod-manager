from __future__ import annotations

import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from first_run import (  # noqa: E402
    SetupError,
    _candidate,
    create_initial_catalog,
    detect_l4d2_candidates,
    parse_valve_vdf,
    rebind_catalog,
)
from manager_core import ModManagerCore  # noqa: E402


def _make_game(root: Path, with_exe: bool = True) -> Path:
    left = root / "left4dead2"
    (left / "addons").mkdir(parents=True, exist_ok=True)
    if with_exe:
        (root / "left4dead2.exe").write_bytes(b"MZ-test")
    return root


def _vdf_path(path: Path) -> str:
    return str(path).replace("\\", "\\\\")


def _write_library_folders(steam_root: Path, libraries: list[Path]) -> None:
    (steam_root / "steamapps").mkdir(parents=True, exist_ok=True)
    rows = []
    for index, library in enumerate(libraries):
        rows.append(f'\t"{index}"\n\t{{\n\t\t"path"\t\t"{_vdf_path(library)}"\n\t}}')
    (steam_root / "steamapps" / "libraryfolders.vdf").write_text(
        '"libraryfolders"\n{\n' + "\n".join(rows) + "\n}\n", encoding="utf-8")


def _write_appmanifest(library: Path, installdir: str, stateflags: str = "4") -> Path:
    steamapps = library / "steamapps"
    steamapps.mkdir(parents=True, exist_ok=True)
    manifest = steamapps / "appmanifest_550.acf"
    manifest.write_text(
        '"AppState"\n{\n\t"appid"\t\t"550"\n\t"name"\t\t"Left 4 Dead 2"\n'
        f'\t"StateFlags"\t\t"{stateflags}"\n\t"installdir"\t\t"{installdir}"\n}}\n',
        encoding="utf-8",
    )
    return manifest


class FirstRunTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.game = self.root / "SteamLibrary" / "steamapps" / "common" / "Left 4 Dead 2"
        self.left = self.game / "left4dead2"
        (self.left / "addons").mkdir(parents=True)
        (self.game / "left4dead2.exe").write_bytes(b"MZ-test")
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

    def test_root_executable_is_required_and_a_nested_copy_is_not_sufficient(self):
        catalog = create_initial_catalog(self.manager, self.catalog, str(self.game))
        state = ModManagerCore(catalog, history_path=self.manager / "history.jsonl", game_running_fn=lambda: False).scan()
        self.assertTrue(state["game_root_valid"])
        # Standard L4D2 puts the launcher next to left4dead2\; the v2.12.x check
        # mistakenly looked inside left4dead2\ instead. Make sure that layout
        # still reports the binding as invalid instead of silently regressing.
        (self.left / "left4dead2.exe").write_bytes((self.game / "left4dead2.exe").read_bytes())
        (self.game / "left4dead2.exe").unlink()
        self.assertIsNone(_candidate(self.game, "unit"))
        state = ModManagerCore(catalog, history_path=self.manager / "history.jsonl", game_running_fn=lambda: False).scan()
        self.assertFalse(state["game_root_valid"])


class DetectionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_addons_only_folder_is_rejected_by_detector_and_initialization(self):
        stale = _make_game(self.root / "Old" / "Left 4 Dead 2", with_exe=False)
        self.assertIsNone(_candidate(stale, "unit"))
        manager = self.root / "manager"
        manager.mkdir()
        with self.assertRaises(SetupError) as ctx:
            create_initial_catalog(manager, manager / "catalog.json", str(stale))
        self.assertEqual(ctx.exception.code, "GAME_NOT_FOUND")
        self.assertFalse((manager / "catalog.json").exists())

    def test_vdf_parser_handles_nested_blocks_and_escaped_backslashes(self):
        parsed = parse_valve_vdf(
            '"libraryfolders"\n{\n\t"0"\n\t{\n\t\t"path"\t\t"D:\\\\SteamLibrary"\n\t\t"apps"\n\t\t{\n\t\t\t"550"\t\t"123"\n\t\t}\n\t}\n}\n')
        self.assertEqual(parsed["libraryfolders"]["0"]["path"], "D:\\SteamLibrary")
        self.assertEqual(parsed["libraryfolders"]["0"]["apps"]["550"], "123")
        with self.assertRaises(Exception):
            parse_valve_vdf('"AppState"\n{\n\t"appid"\t\t"550"\n')

    def test_detection_uses_appmanifest_and_ignores_stale_addons_only_folder(self):
        steam = self.root / "Steam"
        stale = _make_game(steam / "steamapps" / "common" / "Left 4 Dead 2", with_exe=False)
        self.assertTrue((stale / "left4dead2" / "addons").is_dir())
        library = self.root / "SteamLibrary"
        real = _make_game(library / "steamapps" / "common" / "Left 4 Dead 2")
        manifest = _write_appmanifest(library, "Left 4 Dead 2")
        _write_library_folders(steam, [steam, library])

        candidates = detect_l4d2_candidates(steam_roots=[(steam, "单元测试 Steam")], include_fallbacks=False)
        self.assertEqual([Path(c["game_root"]) for c in candidates], [real.resolve()])
        self.assertEqual(candidates[0]["source"].count("appmanifest_550.acf"), 1)
        self.assertEqual(Path(candidates[0]["manifest"]), manifest.resolve())
        self.assertEqual(Path(candidates[0]["addons_root"]), (real / "left4dead2" / "addons").resolve())

    def test_manifest_installdir_is_respected_and_all_real_installs_are_candidates(self):
        steam = self.root / "Steam"
        library_a = self.root / "LibraryA"
        library_b = self.root / "LibraryB"
        game_a = _make_game(library_a / "steamapps" / "common" / "L4D2 Custom Name")
        game_b = _make_game(library_b / "steamapps" / "common" / "Left 4 Dead 2")
        _write_appmanifest(library_a, "L4D2 Custom Name")
        _write_appmanifest(library_b, "Left 4 Dead 2", stateflags="6")
        stale = _make_game(steam / "steamapps" / "common" / "Left 4 Dead 2", with_exe=False)
        self.assertTrue((stale / "left4dead2" / "addons").is_dir())
        _write_library_folders(steam, [steam, library_a, library_b])

        candidates = detect_l4d2_candidates(steam_roots=[(steam, "单元测试 Steam")], include_fallbacks=False)
        self.assertEqual({Path(c["game_root"]) for c in candidates}, {game_a.resolve(), game_b.resolve()})
        for candidate in candidates:
            self.assertIn("appmanifest_550.acf", candidate["source"])
            self.assertTrue((Path(candidate["game_root"]) / "left4dead2.exe").is_file())


class RebindTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.old_game = _make_game(self.root / "OldLibrary" / "steamapps" / "common" / "Left 4 Dead 2")
        self.manager = self.root / "manager"
        self.manager.mkdir()
        self.catalog = self.manager / "catalog.json"
        create_initial_catalog(self.manager, self.catalog, str(self.old_game))
        (self.old_game / "L4D2模组方案库" / "通用模组" / "sample.vpk").write_bytes(b"VPK-DATA")
        (self.old_game / "L4D2新模组待导入" / "pending.vpk").write_bytes(b"PENDING")

    def tearDown(self):
        self.tmp.cleanup()

    def test_rebind_migrates_default_library_and_inbox_and_updates_catalog(self):
        new_game = _make_game(self.root / "NewLibrary" / "steamapps" / "common" / "Left 4 Dead 2")
        result = rebind_catalog(self.catalog, str(new_game))
        catalog = json.loads(self.catalog.read_text(encoding="utf-8"))
        self.assertEqual(catalog["game_root"], str(new_game.resolve()))
        self.assertEqual(catalog["addons_root"], str((new_game / "left4dead2" / "addons").resolve()))
        self.assertEqual(catalog["library_root"], str((new_game / "L4D2模组方案库").resolve()))
        self.assertEqual(catalog["inbox_path"], str((new_game / "L4D2新模组待导入").resolve()))
        self.assertTrue((new_game / "L4D2模组方案库" / "通用模组" / "sample.vpk").is_file())
        self.assertTrue((new_game / "L4D2新模组待导入" / "pending.vpk").is_file())
        self.assertFalse((self.old_game / "L4D2模组方案库").exists())
        self.assertFalse((self.old_game / "L4D2新模组待导入").exists())
        self.assertEqual({m["label"] for m in result["moved"]}, {"方案库", "收件目录"})
        state = ModManagerCore(catalog, history_path=self.manager / "history.jsonl", game_running_fn=lambda: False).scan()
        self.assertEqual(state["game_root"], str(new_game.resolve()))
        self.assertTrue(state["game_root_valid"])
        self.assertEqual(state["addons_root"], catalog["addons_root"])

    def test_rebind_keeps_custom_library_and_inbox_in_place(self):
        new_game = _make_game(self.root / "NewLibrary" / "steamapps" / "common" / "Left 4 Dead 2")
        custom_library = self.root / "MyLibrary"
        custom_inbox = self.root / "MyInbox"
        # Re-create the catalog with custom library/inbox locations.
        other_manager = self.root / "manager-custom"
        other_manager.mkdir()
        other_catalog = other_manager / "catalog.json"
        create_initial_catalog(other_manager, other_catalog, str(self.old_game), str(custom_library), str(custom_inbox))
        (custom_library / "keep.vpk").write_bytes(b"KEEP")
        result = rebind_catalog(other_catalog, str(new_game))
        catalog = json.loads(other_catalog.read_text(encoding="utf-8"))
        self.assertEqual(catalog["game_root"], str(new_game.resolve()))
        self.assertEqual(catalog["addons_root"], str((new_game / "left4dead2" / "addons").resolve()))
        self.assertEqual(catalog["library_root"], str(custom_library.resolve()))
        self.assertEqual(catalog["inbox_path"], str(custom_inbox.resolve()))
        self.assertTrue((custom_library / "keep.vpk").is_file())
        self.assertEqual(result["moved"], [])
        self.assertEqual(len(result["kept"]), 2)

    def test_rebind_rejects_missing_exe_same_root_and_existing_target(self):
        catalog_before = self.catalog.read_bytes()
        missing_exe = _make_game(self.root / "BadLibrary" / "Left 4 Dead 2", with_exe=False)
        with self.assertRaises(SetupError) as no_exe:
            rebind_catalog(self.catalog, str(missing_exe))
        self.assertEqual(no_exe.exception.code, "GAME_NOT_FOUND")
        with self.assertRaises(SetupError) as same:
            rebind_catalog(self.catalog, str(self.old_game))
        self.assertEqual(same.exception.code, "SAME_GAME_ROOT")
        new_game = _make_game(self.root / "NewLibrary" / "steamapps" / "common" / "Left 4 Dead 2")
        (new_game / "L4D2模组方案库").mkdir()
        (new_game / "L4D2模组方案库" / "existing.txt").write_text("x", encoding="utf-8")
        with self.assertRaises(SetupError) as exists:
            rebind_catalog(self.catalog, str(new_game))
        self.assertEqual(exists.exception.code, "REBIND_TARGET_EXISTS")
        # Rejected rebinds leave both the catalog and old library untouched.
        self.assertEqual(self.catalog.read_bytes(), catalog_before)
        self.assertTrue((self.old_game / "L4D2模组方案库" / "通用模组" / "sample.vpk").is_file())
        self.assertTrue((self.old_game / "L4D2新模组待导入" / "pending.vpk").is_file())

    def test_rebind_recovers_when_old_game_directory_is_gone(self):
        shutil.rmtree(self.old_game)
        new_game = _make_game(self.root / "NewLibrary" / "steamapps" / "common" / "Left 4 Dead 2")
        result = rebind_catalog(self.catalog, str(new_game))
        catalog = json.loads(self.catalog.read_text(encoding="utf-8"))
        self.assertEqual(catalog["game_root"], str(new_game.resolve()))
        self.assertEqual(catalog["library_root"], str((new_game / "L4D2模组方案库").resolve()))
        self.assertEqual(catalog["inbox_path"], str((new_game / "L4D2新模组待导入").resolve()))
        self.assertTrue((new_game / "L4D2模组方案库" / "通用模组").is_dir())
        self.assertTrue((new_game / "L4D2新模组待导入").is_dir())
        self.assertEqual(result["moved"], [])
        state = ModManagerCore(catalog, history_path=self.manager / "history.jsonl", game_running_fn=lambda: False).scan()
        self.assertEqual(state["active_vpk_count"], 0)
        self.assertEqual(state["total_mod_count"], 0)
        self.assertFalse(state["blocking"])
        self.assertTrue(state["game_root_valid"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
