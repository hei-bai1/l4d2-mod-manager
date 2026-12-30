from __future__ import annotations

import hashlib
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from auto_organize import LibraryOrganizer  # noqa: E402
from local_mods import LocalModFinder, StorageError, StorageSettings  # noqa: E402


class LocalModsTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.manager = self.root / "manager"
        self.manager.mkdir()
        self.addons = self.root / "game" / "addons"
        self.library = self.root / "game" / "library"
        self.inbox = self.root / "game" / "inbox"
        for path in (self.addons, self.library, self.inbox):
            path.mkdir(parents=True)
        self.source = self.root / "my_mods"
        (self.source / "nested").mkdir(parents=True)
        (self.source / "nested" / "alpha.vpk").write_bytes(b"local-vpk-alpha")
        (self.source / "nested" / "alpha.jpg").write_bytes(b"thumb")
        (self.source / "beta.vpk").write_bytes(b"local-vpk-beta")
        self.outside = self.root / "outside.vpk"
        self.outside.write_bytes(b"must-not-import")
        self.catalog = self.manager / "catalog.json"
        self.write_catalog([])
        self.settings = StorageSettings(self.manager, self.catalog, self.manager / "storage_settings.json")

    def tearDown(self):
        self.temp.cleanup()

    def write_catalog(self, mods):
        data = {"schema": 2, "addons_root": str(self.addons), "library_root": str(self.library),
                "inbox_path": str(self.inbox), "schemes": [{"key": "通用", "folder": "通用模组", "mods": mods}]}
        self.catalog.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

    def test_settings_persist_custom_download_directory_validate_and_block_nonempty_old_inbox(self):
        self.settings.save(search_dirs=[str(self.source)])
        got = self.settings.get()
        self.assertEqual(got["inbox_path"], str(self.inbox))
        self.assertEqual(got["local_search_dirs"], [str(self.source.resolve())])
        self.assertTrue((self.manager / "storage_settings.json").exists())
        custom = self.root / "custom_incoming"
        saved = self.settings.save(inbox_path=str(custom), search_dirs=[str(self.source)])
        self.assertEqual(saved["inbox_path"], str(custom.resolve()))
        self.assertEqual(saved["original_inbox_path"], str(self.inbox.resolve()))
        self.assertTrue((custom / "使用说明.txt").exists())
        self.assertEqual(json.loads(self.catalog.read_text(encoding="utf-8"))["inbox_path"], str(custom.resolve()))
        reloaded = StorageSettings(self.manager, self.catalog, self.manager / "storage_settings.json")
        self.assertEqual(reloaded.get()["inbox_path"], str(custom.resolve()))
        organizer = LibraryOrganizer(self.catalog, cache_path=self.manager / "analysis_cache.json")
        self.assertEqual(organizer.inbox, custom.resolve())
        for bad in (self.addons / "child", self.library, self.root / "game", "relative/folder", self.manager / "sub"):
            with self.assertRaises(StorageError):
                self.settings.save(inbox_path=str(bad))
        (custom / "unsorted.vpk").write_bytes(b"pending")
        with self.assertRaises(StorageError) as blocked:
            self.settings.save(inbox_path=str(self.root / "another"))
        self.assertEqual(blocked.exception.code, "INBOX_NOT_EMPTY")
        self.assertEqual(self.settings.get()["inbox_path"], str(custom.resolve()))
        with self.assertRaises(StorageError) as missing:
            self.settings.save(search_dirs=[str(self.root / "does-not-exist")])
        self.assertEqual(missing.exception.code, "SEARCH_DIR_MISSING")

    def test_download_concurrency_setting_persists_and_validates(self):
        self.assertEqual(self.settings.get()["download_concurrency"], 2)
        saved = self.settings.set_download_concurrency(3)
        self.assertEqual(saved["download_concurrency"], 3)
        reloaded = StorageSettings(self.manager, self.catalog, self.manager / "storage_settings.json")
        self.assertEqual(reloaded.get()["download_concurrency"], 3)
        for bad in (0, 5, -1, "many", None):
            with self.assertRaises(StorageError) as invalid:
                self.settings.set_download_concurrency(bad)
            self.assertEqual(invalid.exception.code, "BAD_CONCURRENCY")
        self.assertEqual(self.settings.get()["download_concurrency"], 3)

    def test_auto_organize_setting_defaults_on_persists_and_validates(self):
        self.assertTrue(self.settings.get()["auto_organize"])
        saved = self.settings.set_auto_organize(False)
        self.assertFalse(saved["auto_organize"])
        reloaded = StorageSettings(self.manager, self.catalog, self.manager / "storage_settings.json")
        self.assertFalse(reloaded.get()["auto_organize"])
        # Saving another setting must keep the auto-organize choice.
        self.settings.save(search_dirs=[str(self.source)])
        self.assertFalse(self.settings.get()["auto_organize"])
        for bad in (0, 1, "yes", None, []):
            with self.assertRaises(StorageError) as invalid:
                self.settings.set_auto_organize(bad)
            self.assertEqual(invalid.exception.code, "BAD_REQUEST")
        self.assertFalse(self.settings.get()["auto_organize"])
        # Existing settings files from older versions had no key: default on.
        (self.manager / "storage_settings.json").write_text(
            json.dumps({"schema": 1, "download_concurrency": 2}), encoding="utf-8")
        legacy = StorageSettings(self.manager, self.catalog, self.manager / "storage_settings.json")
        self.assertTrue(legacy.get()["auto_organize"])

    def test_scan_is_read_only_recursive_and_excludes_managed_roots(self):
        self.settings.save(search_dirs=[str(self.source), str(self.library), str(self.source / "nested")])
        finder = LocalModFinder(self.settings, self.catalog, self.manager)
        result = finder.scan()
        self.assertTrue(result["ok"])
        paths = {item["name"] for item in result["items"]}
        self.assertEqual(paths, {"alpha.vpk", "beta.vpk"})
        self.assertEqual(result["count"], 2)
        self.assertTrue(any("已经由管理器管理" in x["reason"] for x in result["excluded_dirs"]))
        self.assertEqual((self.source / "nested" / "alpha.vpk").read_bytes(), b"local-vpk-alpha")
        self.assertEqual(list(self.inbox.iterdir()), [])

    def test_import_copies_selected_with_thumbnail_hash_checks_and_no_overwrite(self):
        beta_digest = hashlib.sha256(b"local-vpk-beta").hexdigest()
        self.write_catalog([{"files": [{"kind": "vpk", "sha256": beta_digest}]}])
        self.settings.save(search_dirs=[str(self.source)])
        finder = LocalModFinder(self.settings, self.catalog, self.manager)
        alpha = str((self.source / "nested" / "alpha.vpk").resolve())
        beta = str((self.source / "beta.vpk").resolve())
        result = finder.import_files([alpha, beta, str(self.outside)])
        self.assertEqual(result["imported_count"], 1)
        self.assertEqual((self.inbox / "alpha.vpk").read_bytes(), b"local-vpk-alpha")
        self.assertEqual((self.inbox / "alpha.jpg").read_bytes(), b"thumb")
        self.assertTrue((self.source / "nested" / "alpha.vpk").exists())
        self.assertFalse((self.inbox / "beta.vpk").exists())
        reasons = " ".join(x["reason"] for x in result["skipped"])
        self.assertIn("内容完全相同", reasons)
        self.assertIn("不在已设置的本地检索目录", reasons)
        self.assertFalse(list(self.inbox.glob("*.importing")))
        again = finder.import_files([alpha])
        self.assertEqual(again["imported_count"], 0)
        self.assertIn("收件目录里已经有相同内容", again["skipped"][0]["reason"])
        other = self.root / "other"
        other.mkdir()
        (other / "alpha.vpk").write_bytes(b"different-alpha-content")
        self.settings.save(search_dirs=[str(self.source), str(other)])
        renamed = finder.import_files([str(other / "alpha.vpk")])
        self.assertEqual(renamed["imported"][0]["name"], "alpha (1).vpk")
        self.assertEqual((self.inbox / "alpha.vpk").read_bytes(), b"local-vpk-alpha")
        self.assertEqual((self.inbox / "alpha (1).vpk").read_bytes(), b"different-alpha-content")


if __name__ == "__main__":
    unittest.main(verbosity=2)
