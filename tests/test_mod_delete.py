from __future__ import annotations

import hashlib
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from manager_core import ManagerError, ModManagerCore  # noqa: E402
from mod_delete import ModDeleter  # noqa: E402


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class ModDeleteTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.addons = self.root / "addons"
        self.library = self.root / "library"
        self.addons.mkdir()
        self.library.mkdir()
        self.catalog_path = self.root / "catalog.json"
        self.history_path = self.root / "history.jsonl"
        entries = []
        for ident, scheme, title in [("g1", "通用", "Universal Mod"), ("a1", "A", "Theme Mod")]:
            folder = "通用模组" if scheme == "通用" else "方案A_测试"
            directory = self.library / folder
            directory.mkdir(exist_ok=True)
            vpk = f"vpk-{ident}-body".encode()
            jpg = f"image-{ident}".encode()
            (directory / f"{ident}.vpk").write_bytes(vpk)
            (directory / f"{ident}.jpg").write_bytes(jpg)
            entries.append((scheme, folder, {"id": ident, "title": title, "vpk_filename": f"{ident}.vpk", "jpg_filename": f"{ident}.jpg",
                            "files": [{"filename": f"{ident}.vpk", "kind": "vpk", "size": len(vpk), "sha256": digest(vpk)},
                                      {"filename": f"{ident}.jpg", "kind": "thumbnail", "size": len(jpg), "sha256": digest(jpg)}], "slots": []}))
        schemes = {}
        for scheme, folder, mod in entries:
            item = schemes.setdefault(scheme, {"key": scheme, "folder": folder, "description": "test", "mods": []})
            item["mods"].append(mod)
        for item in schemes.values():
            item["mod_count"] = len(item["mods"])
            item["vpk_bytes"] = sum(f["size"] for m in item["mods"] for f in m["files"] if f["kind"] == "vpk")
        self.catalog = {"schema": 2, "app_id": "l4d2-mod-manager", "generated_at": "test", "addons_root": str(self.addons),
                        "library_root": str(self.library), "inbox_path": str(self.root / "inbox"), "base_key": "通用",
                        "schemes": list(schemes.values()), "organizer_stats": {"universal_mods": 1, "conflicting_mods": 1, "edges": 0}}
        self.catalog_path.write_text(json.dumps(self.catalog, ensure_ascii=False, indent=2), encoding="utf-8")
        self.running = False
        self.core = self.make_core()
        self.deleter = ModDeleter(self.catalog_path, self.root, self.history_path)

    def make_core(self):
        return ModManagerCore(self.catalog, history_path=self.history_path, game_running_fn=lambda: self.running)

    def tearDown(self):
        self.tmp.cleanup()

    def test_preview_hashes_requires_exact_confirmation_ticket_and_deletes_only_target(self):
        flags = '"AddonList"\n{\n\t"g1.vpk"\t\t"1"\n\t"a1.vpk"\t\t"0"\n\t"other.vpk"\t\t"1"\n}\n'
        addonlist = self.core.addonlist_path
        addonlist.write_text(flags, encoding="utf-8")
        original_a = (self.library / "方案A_测试" / "a1.vpk").read_bytes()
        preview = self.deleter.preview(self.core, "g1")
        self.assertEqual(preview["preview"]["title"], "Universal Mod")
        self.assertEqual(preview["preview"]["scheme"], "通用")
        self.assertFalse(preview["preview"]["active"])
        self.assertEqual(len(preview["preview"]["files"]), 2)
        self.assertEqual(preview["preview"]["total_bytes"], len(b"vpk-g1-body") + len(b"image-g1"))
        self.assertEqual(preview["preview"]["files"][0]["kind"], "VPK")
        ticket = preview["ticket"]
        with self.assertRaises(ManagerError) as wrong:
            self.deleter.commit(self.core, "g1", ticket, "DELETE")
        self.assertEqual(wrong.exception.code, "DELETE_NOT_CONFIRMED")
        self.assertTrue((self.library / "通用模组" / "g1.vpk").exists())
        with self.assertRaises(ManagerError) as bad_ticket:
            self.deleter.commit(self.core, "g1", "not-a-ticket", "删除")
        self.assertEqual(bad_ticket.exception.code, "DELETE_TICKET_INVALID")
        result = self.deleter.commit(self.core, "g1", ticket, "删除")
        self.assertEqual(result["deleted"]["id"], "g1")
        self.assertEqual(result["freed_bytes"], len(b"vpk-g1-body") + len(b"image-g1"))
        self.assertFalse((self.library / "通用模组" / "g1.vpk").exists())
        self.assertFalse((self.library / "通用模组" / "g1.jpg").exists())
        self.assertEqual((self.library / "方案A_测试" / "a1.vpk").read_bytes(), original_a)
        self.assertTrue((self.library / "方案A_测试" / "a1.jpg").exists())
        new_catalog = json.loads(self.catalog_path.read_text(encoding="utf-8"))
        self.assertEqual([m["id"] for m in new_catalog["schemes"][0]["mods"]], [])
        self.assertEqual(new_catalog["schemes"][0]["mod_count"], 0)
        self.assertEqual([m["id"] for m in new_catalog["schemes"][1]["mods"]], ["a1"])
        new_flags = addonlist.read_text(encoding="utf-8")
        self.assertNotIn('"g1.vpk"', new_flags)
        self.assertIn('"a1.vpk"', new_flags)
        self.assertIn('"other.vpk"', new_flags)
        self.assertEqual(result["state"]["total_mod_count"], 1)
        self.assertFalse(result["state"]["blocking"])
        self.assertEqual(json.loads(self.history_path.read_text(encoding="utf-8").splitlines()[-1])["action"], "delete_mod")
        with self.assertRaises(ManagerError) as reused:
            self.deleter.commit(self.core, "g1", ticket, "删除")
        self.assertEqual(reused.exception.code, "DELETE_TICKET_INVALID")

    def test_active_mod_is_removed_from_addons_catalog_and_addonlist(self):
        home = self.library / "通用模组"
        os.replace(home / "g1.vpk", self.addons / "g1.vpk")
        os.replace(home / "g1.jpg", self.addons / "g1.jpg")
        flags = '"AddonList"\n{\n\t"g1.vpk"\t\t"1"\n\t"other.vpk"\t\t"1"\n}\n'
        self.core.addonlist_path.write_text(flags, encoding="utf-8")
        state = self.core.scan()
        self.assertEqual((state["mode"], state["active_vpk_count"], state["effective_vpk_count"]), ("active", 1, 1))
        preview = self.deleter.preview(self.core, "g1")
        self.assertTrue(preview["preview"]["active"])
        self.assertTrue(preview["preview"]["game_enabled"])
        self.assertTrue(all(f["active_location"] for f in preview["preview"]["files"]))
        result = self.deleter.commit(self.core, "g1", preview["ticket"], "删除")
        self.assertFalse((self.addons / "g1.vpk").exists())
        self.assertFalse((self.addons / "g1.jpg").exists())
        self.assertFalse((home / "g1.vpk").exists())
        self.assertEqual(result["state"]["active_vpk_count"], 0)
        self.assertEqual(result["state"]["effective_vpk_count"], 0)
        self.assertEqual(result["state"]["total_mod_count"], 1)
        self.assertNotIn('"g1.vpk"', self.core.addonlist_path.read_text(encoding="utf-8"))
        self.assertIn('"other.vpk"', self.core.addonlist_path.read_text(encoding="utf-8"))
        self.assertTrue((self.library / "方案A_测试" / "a1.vpk").exists())
        self.assertFalse(list(self.addons.glob("*.bak")))

    def test_running_game_and_changed_file_block_deletion_without_touching_files(self):
        self.running = True
        with self.assertRaises(ManagerError) as running:
            self.deleter.preview(self.core, "g1")
        self.assertEqual(running.exception.code, "GAME_RUNNING")
        self.running = False
        preview = self.deleter.preview(self.core, "g1")
        target = self.library / "通用模组" / "g1.vpk"
        original = target.read_bytes()
        target.write_bytes(b"X" * len(original))
        with self.assertRaises(ManagerError) as changed:
            self.deleter.commit(self.core, "g1", preview["ticket"], "删除")
        self.assertEqual(changed.exception.code, "DELETE_INTEGRITY_FAILED")
        self.assertTrue(target.exists())
        self.assertTrue((self.library / "通用模组" / "g1.jpg").exists())
        self.assertEqual(json.loads(self.catalog_path.read_text(encoding="utf-8"))["schemes"][0]["mod_count"], 1)

    def test_failure_during_catalog_update_rolls_back_files_and_addonlist(self):
        preview = self.deleter.preview(self.core, "g1")
        original_catalog = self.catalog_path.read_bytes()
        original_vpk = (self.library / "通用模组" / "g1.vpk").read_bytes()
        original_jpg = (self.library / "通用模组" / "g1.jpg").read_bytes()
        real_replace = os.replace

        def flaky(src, dst):
            if str(src).endswith(".delete.tmp"):
                raise OSError("simulated catalog write failure")
            return real_replace(src, dst)

        with mock.patch("mod_delete.os.replace", side_effect=flaky):
            with self.assertRaises(ManagerError) as failed:
                self.deleter.commit(self.core, "g1", preview["ticket"], "删除")
        self.assertEqual(failed.exception.code, "DELETE_ROLLBACK")
        self.assertEqual(self.catalog_path.read_bytes(), original_catalog)
        self.assertEqual((self.library / "通用模组" / "g1.vpk").read_bytes(), original_vpk)
        self.assertEqual((self.library / "通用模组" / "g1.jpg").read_bytes(), original_jpg)
        self.assertFalse(list(self.library.rglob("*.bak")))
        self.assertFalse(list(self.library.rglob("*.delete.tmp")))
        fresh = self.make_core().scan()
        self.assertFalse(fresh["blocking"])
        self.assertEqual(fresh["total_mod_count"], 2)


if __name__ == "__main__":
    unittest.main(verbosity=2)
