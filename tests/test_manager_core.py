from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from manager_core import ManagerError, ModManagerCore, default_game_running, sha256_file  # noqa: E402


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class ManagerCoreTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.addons = self.root / "addons"
        self.library = self.root / "library"
        self.addons.mkdir()
        self.library.mkdir()
        (self.addons / "readme.txt").write_text("keep", encoding="utf-8")
        self.running = False
        specs = {
            "通用": ("通用模组", [("g1", True)]),
            "A": ("方案A_测试", [("a1", True), ("a2", True)]),
            "B": ("方案B_测试", [("b1", True), ("b2", False)]),
        }
        schemes = []
        for key, (folder, mods) in specs.items():
            d = self.library / folder
            d.mkdir()
            rows = []
            for ident, has_jpg in mods:
                vp = d / f"{ident}.vpk"
                vdata = (f"fake-vpk-{ident}-" * 8).encode()
                vp.write_bytes(vdata)
                files = [{"filename": vp.name, "kind": "vpk", "size": len(vdata), "sha256": digest(vdata)}]
                jpg_name = None
                if has_jpg:
                    jp = d / f"{ident}.jpg"
                    jdata = (f"fake-jpg-{ident}-" * 5).encode()
                    jp.write_bytes(jdata)
                    jpg_name = jp.name
                    files.append({"filename": jp.name, "kind": "thumbnail", "size": len(jdata), "sha256": digest(jdata)})
                rows.append({"id": ident, "title": f"Mod {ident}", "vpk_filename": vp.name, "jpg_filename": jpg_name, "files": files})
            schemes.append({"key": key, "folder": folder, "description": "test", "mod_count": len(rows), "vpk_bytes": sum(f["size"] for m in rows for f in m["files"] if f["kind"] == "vpk"), "mods": rows})
        self.catalog = {"schema": 2, "app_id": "l4d2-mod-manager", "generated_at": "test", "addons_root": str(self.addons), "library_root": str(self.library), "inbox_path": str(self.root / "inbox"), "base_key": "通用", "schemes": schemes}
        self.core = self.new_core()

    def new_core(self) -> ModManagerCore:
        return ModManagerCore(self.catalog, history_path=self.root / "history.jsonl", game_running_fn=lambda: self.running)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_01_initial_scan_is_off(self) -> None:
        st = self.core.scan()
        self.assertEqual(st["mode"], "off")
        self.assertIsNone(st["active_key"])
        self.assertEqual(st["total_mod_count"], 5)
        self.assertEqual(st["active_file_count"], 0)
        self.assertFalse(st["blocking"])

    def test_02_activate_and_disable_are_plain_moves(self) -> None:
        res = self.core.activate("A")
        self.assertEqual(res["state"]["active_key"], "A")
        root_vpk = sorted(p.name for p in self.addons.glob("*.vpk"))
        self.assertEqual(root_vpk, ["a1.vpk", "a2.vpk", "g1.vpk"])
        self.assertEqual(sorted(p.name for p in self.addons.glob("*.jpg")), ["a1.jpg", "a2.jpg", "g1.jpg"])
        self.assertTrue((self.addons / "readme.txt").exists())
        for name in ["a1.vpk", "a2.vpk", "a1.jpg", "a2.jpg", "g1.vpk", "g1.jpg"]:
            self.assertFalse((self.library / "方案A_测试" / name).exists())
            self.assertEqual(os.stat(self.addons / name).st_nlink, 1)
        # Other scheme remains untouched in library.
        self.assertTrue((self.library / "方案B_测试" / "b1.vpk").exists())
        res = self.core.disable_all()
        self.assertEqual(res["state"]["mode"], "off")
        self.assertEqual(list(self.addons.glob("*.vpk")), [])
        self.assertEqual(list(self.addons.glob("*.jpg")), [])
        for name in ["a1.vpk", "a2.vpk", "a1.jpg", "a2.jpg"]:
            self.assertTrue((self.library / "方案A_测试" / name).exists())
        for name in ["g1.vpk", "g1.jpg"]:
            self.assertTrue((self.library / "通用模组" / name).exists())

    def test_03_switch_a_to_b_and_idempotent(self) -> None:
        self.core.activate("A")
        res = self.core.activate("B")
        self.assertEqual(res["state"]["active_key"], "B")
        self.assertEqual(sorted(p.name for p in self.addons.glob("*.vpk")), ["b1.vpk", "b2.vpk", "g1.vpk"])
        self.assertTrue((self.library / "方案A_测试" / "a1.vpk").exists())
        # B has only one paired thumbnail; no A files should remain at root.
        self.assertEqual(sorted(p.name for p in self.addons.glob("*.jpg")), ["b1.jpg", "g1.jpg"])
        again = self.core.activate("B")
        self.assertIn("无需切换", again["message"])
        self.assertEqual(again["state"]["active_file_count"], 5)
        lines = (self.root / "history.jsonl").read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(lines), 2)

    def test_04_game_running_blocks_mutations(self) -> None:
        self.running = True
        with self.assertRaises(ManagerError) as ctx:
            self.core.activate("A")
        self.assertEqual(ctx.exception.code, "GAME_RUNNING")
        self.assertEqual(list(self.addons.glob("*.vpk")), [])
        self.running = False
        self.core.activate("A")
        self.running = True
        with self.assertRaises(ManagerError) as ctx:
            self.core.disable_all()
        self.assertEqual(ctx.exception.code, "GAME_RUNNING")
        self.assertEqual(self.core.scan()["active_key"], "A")

    def test_05_foreign_vpk_blocks_activate_and_survives_disable(self) -> None:
        (self.addons / "stranger.vpk").write_bytes(b"not managed")
        st = self.core.scan()
        self.assertTrue(st["blocking"])
        self.assertEqual(st["anomalies"]["foreign_vpks"], ["stranger.vpk"])
        with self.assertRaises(ManagerError) as ctx:
            self.core.activate("A")
        self.assertEqual(ctx.exception.code, "BLOCKED_STATE")
        self.assertTrue((self.addons / "stranger.vpk").exists())
        self.assertFalse((self.addons / "a1.vpk").exists())
        # Stopping managed mods is still possible while leaving the foreign file alone.
        self.core.disable_all()
        self.assertTrue((self.addons / "stranger.vpk").exists())

    def test_06_missing_file_blocks(self) -> None:
        (self.library / "方案B_测试" / "b2.vpk").unlink()
        st = self.core.scan()
        self.assertIn("b2.vpk", st["anomalies"]["missing"])
        with self.assertRaises(ManagerError):
            self.core.activate("A")

    def test_07_same_size_corruption_detected_by_hash(self) -> None:
        self.core.activate("A")
        p = self.addons / "a1.vpk"
        old = p.read_bytes()
        p.write_bytes(bytes([old[0] ^ 0xFF]) + old[1:])
        # scan sees only size inconsistencies; hash check catches corruption on switch.
        with self.assertRaises(ManagerError) as ctx:
            self.core.activate("B")
        self.assertEqual(ctx.exception.code, "HASH_MISMATCH")
        self.assertEqual(self.core.scan()["active_key"], "A")
        self.assertEqual((self.addons / "a1.vpk").stat().st_size, len(old))
        # Put original bytes back to prove the manager was not the source of corruption.
        p.write_bytes(old)
        self.assertEqual(self.core.scan()["active_key"], "A")

    def test_08_size_change_is_flagged(self) -> None:
        self.core.activate("A")
        (self.addons / "a1.vpk").write_bytes(b"corrupt")
        st = self.core.scan()
        self.assertIn("a1.vpk", st["anomalies"]["modified"])
        self.assertTrue(st["blocking"])

    def test_09_rollback_on_rename_failure(self) -> None:
        real_rename = os.rename
        count = {"n": 0}

        def flaky(src, dst):
            count["n"] += 1
            if count["n"] == 3:
                raise OSError("simulated disk error")
            return real_rename(src, dst)

        with mock.patch("manager_core.os.rename", side_effect=flaky):
            with self.assertRaises(OSError):
                self.core.activate("A")
        self.assertEqual(self.core.scan()["mode"], "off")
        self.assertEqual(list(self.addons.glob("*.vpk")), [])
        for name in ["a1.vpk", "a2.vpk", "a1.jpg", "a2.jpg"]:
            self.assertTrue((self.library / "方案A_测试" / name).exists())
        for name in ["g1.vpk", "g1.jpg"]:
            self.assertTrue((self.library / "通用模组" / name).exists())

    def test_10_duplicate_home_and_root_is_blocked(self) -> None:
        (self.addons / "a1.vpk").write_bytes((self.library / "方案A_测试" / "a1.vpk").read_bytes())
        st = self.core.scan()
        self.assertIn("a1.vpk", st["anomalies"]["duplicates"])
        self.assertTrue(st["blocking"])
        with self.assertRaises(ManagerError):
            self.core.activate("A")

    def test_11_base_only_and_base_is_always_included(self) -> None:
        st = self.core.activate("通用")["state"]
        self.assertEqual(st["active_key"], "通用")
        self.assertTrue(st["base_active"])
        self.assertEqual(sorted(p.name for p in self.addons.glob("*.vpk")), ["g1.vpk"])
        self.assertEqual([s["status"] for s in st["schemes"] if s["key"] == "通用"], ["active"])
        self.assertTrue(all(s["status"] == "inactive" for s in st["schemes"] if s["key"] != "通用"))
        st = self.core.activate("A")["state"]
        self.assertEqual(st["active_key"], "A")
        self.assertTrue(st["base_active"])
        self.assertEqual(sorted(p.name for p in self.addons.glob("*.vpk")), ["a1.vpk", "a2.vpk", "g1.vpk"])
        # Only the base subset remains active visually; theme A is the chosen alternative.
        self.assertEqual([s["status"] for s in st["schemes"] if s["key"] == "通用"], ["active"])
        self.assertEqual([s["status"] for s in st["schemes"] if s["key"] == "A"], ["active"])

    def test_12_switching_themes_keeps_shared_base_files_in_place(self) -> None:
        self.core.activate("A")
        base_stat = os.stat(self.addons / "g1.vpk")
        res = self.core.activate("B")
        after_stat = os.stat(self.addons / "g1.vpk")
        self.assertEqual((base_stat.st_ino, base_stat.st_mtime_ns), (after_stat.st_ino, after_stat.st_mtime_ns))
        self.assertEqual(res["state"]["active_key"], "B")
        self.assertFalse((self.library / "通用模组" / "g1.vpk").exists())
        self.assertTrue((self.library / "方案A_测试" / "a1.vpk").exists())
        # "仅保留通用" drops the theme while retaining the base at root.
        res = self.core.activate("通用")
        self.assertEqual(res["state"]["active_key"], "通用")
        self.assertEqual(sorted(p.name for p in self.addons.glob("*.vpk")), ["g1.vpk"])

    def test_13_game_probe_never_creates_a_visible_console(self) -> None:
        completed = subprocess.CompletedProcess(args=["tasklist"], returncode=0, stdout=b"", stderr=b"")
        with mock.patch("manager_core.subprocess.run", return_value=completed) as run:
            self.assertFalse(default_game_running())
            called_args, called_kwargs = run.call_args
            self.assertEqual(called_args[0][0], "tasklist")
            if os.name == "nt":
                self.assertTrue(called_kwargs["creationflags"] & subprocess.CREATE_NO_WINDOW)


if __name__ == "__main__":
    unittest.main(verbosity=2)
