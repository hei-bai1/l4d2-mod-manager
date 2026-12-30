from __future__ import annotations

import hashlib
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from manager_core import ManagerError, ModManagerCore  # noqa: E402
from mod_control import ModControl  # noqa: E402


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class ModControlTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.addons = self.root / "addons"
        self.library = self.root / "library"
        self.addons.mkdir()
        self.library.mkdir()
        specs = [
            ("g1", "通用", "通用模组", "Universal Base", [], {"materials/base.vmt": "base"}),
            ("a1", "A", "方案A_测试", "AK Red", ["weapon:ak47"], {"models/ak.mdl": "ak-red", "scripts/weapon_ak.txt": "red"}),
            ("a2", "A", "方案A_测试", "A Map Only", [], {"maps/alpha.bsp": "map"}),
            ("b1", "B", "方案B_测试", "AK Blue", ["weapon:ak47"], {"models/ak.mdl": "ak-blue", "materials/blue.vmt": "blue"}),
            ("b2", "B", "方案B_测试", "B Tool", [], {"scripts/tool.txt": "tool"}),
        ]
        schemes = {}
        cache = {"schema": 2, "vpk": {}}
        for ident, key, folder, title, slots, entries in specs:
            schemes.setdefault(key, {"key": key, "folder": folder, "description": "test", "mods": []})
            d = self.library / folder
            d.mkdir(exist_ok=True)
            data = (f"vpk-content-{ident}-" * 10).encode()
            path = d / f"{ident}.vpk"
            path.write_bytes(data)
            sha = digest(data)
            cache["vpk"][sha] = {"entries": {p: {"sha256": digest(v.encode())} for p, v in entries.items()}, "title": title}
            schemes[key]["mods"].append({
                "id": ident, "title": title, "vpk_filename": path.name, "jpg_filename": None,
                "files": [{"filename": path.name, "kind": "vpk", "size": len(data), "sha256": sha}], "slots": slots,
            })
        for scheme in schemes.values():
            scheme["mod_count"] = len(scheme["mods"])
            scheme["vpk_bytes"] = sum(f["size"] for m in scheme["mods"] for f in m["files"])
        catalog = {"schema": 2, "app_id": "l4d2-mod-manager", "generated_at": "test", "addons_root": str(self.addons),
                   "library_root": str(self.library), "inbox_path": str(self.root / "inbox"), "base_key": "通用",
                   "schemes": [schemes["通用"], schemes["A"], schemes["B"]]}
        self.catalog_path = self.root / "catalog.json"
        self.cache_path = self.root / "cache.json"
        self.catalog_path.write_text(json.dumps(catalog), encoding="utf-8")
        self.cache_path.write_text(json.dumps(cache), encoding="utf-8")
        self.running = False
        self.core = ModManagerCore(catalog, history_path=self.root / "history.jsonl", game_running_fn=lambda: self.running)
        self.control = ModControl(self.catalog_path, self.cache_path)

    def tearDown(self):
        self.tmp.cleanup()

    def rows(self, state=None):
        state = state or self.core.scan()
        return {m["id"]: m for s in state["schemes"] for m in s["mods"]}

    def addon_flags(self):
        return self.core._read_addonlist()[0]

    def test_graph_reports_slot_and_internal_file_conflicts(self):
        report = self.control.report()
        self.assertEqual(report["stats"], {"mods": 5, "edges": 1, "conflicting_mods": 2, "universal_mods": 3})
        conflict = report["mods"]["a1"]["conflicts"][0]
        self.assertEqual(conflict["id"], "b1")
        self.assertEqual(conflict["scheme"], "B")
        self.assertIn("同槽位：weapon:ak47", conflict["reasons"])
        self.assertIn("改写相同内部文件 1 个", conflict["reasons"])
        self.assertEqual(conflict["paths"], ["models/ak.mdl"])
        self.assertEqual(report["mods"]["g1"]["conflict_count"], 0)
        self.assertEqual(report["mods"]["g1"]["conflicts"], [])

    def test_state_marks_manager_downloaded_mods_from_history(self):
        history = self.root / "history.jsonl"
        rows = [
            {"time": "2026-12-28T20:00:00", "action": "download", "path": str(self.root / "inbox" / "a1.vpk")},
            {"time": "2026-12-28T21:00:00", "action": "download", "path": str(self.root / "inbox" / "A1.vpk")},
            {"time": "2026-12-28T22:00:00", "action": "download", "path": str(self.root / "inbox" / "b1.vpk")},
            {"time": "2026-12-28T23:00:00", "action": "activate"},
        ]
        history.write_text("\n".join([json.dumps(row) for row in rows] + ["{not-json", ""]), encoding="utf-8")
        rows_by_id = self.rows()
        self.assertTrue(rows_by_id["a1"]["downloaded"])
        self.assertEqual(rows_by_id["a1"]["downloaded_at"], "2026-12-28T21:00:00")
        self.assertTrue(rows_by_id["b1"]["downloaded"])
        self.assertFalse(rows_by_id["a2"]["downloaded"])
        self.assertEqual(rows_by_id["a2"]["downloaded_at"], "")
        # Appending another download must refresh the cached index.
        with history.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps({
                "time": "2026-12-28T23:30:00", "action": "download",
                "path": str(self.root / "inbox" / "a2.vpk"),
            }) + "\n")
        self.assertTrue(self.rows()["a2"]["downloaded"])

    def test_toggle_from_off_sets_addonlist_and_custom_mode(self):
        result = self.control.set_enabled(self.core, "a1", True)
        self.assertTrue(result["changed"])
        state = result["state"]
        rows = self.rows(state)
        self.assertTrue(rows["a1"]["active"])
        self.assertTrue(rows["a1"]["game_enabled"])
        self.assertFalse(rows["b1"]["active"])
        self.assertEqual(state["mode"], "custom")
        self.assertEqual(state["effective_vpk_count"], 1)
        flags = self.addon_flags()
        self.assertEqual(flags["a1.vpk"], "1")
        self.assertEqual(flags["b1.vpk"], "0")
        self.assertTrue((self.addons / "a1.vpk").is_file())
        self.assertTrue((self.library / "方案B_测试" / "b1.vpk").is_file())
        self.assertEqual(self.control.set_enabled(self.core, "a1", True)["changed"], False)

    def test_disable_selected_only_moves_requested_error_mods(self):
        self.core.activate("A")
        result = self.control.disable_selected(self.core, ["a1"])
        rows = self.rows(result["state"])
        self.assertTrue(result["changed"])
        self.assertEqual([item["id"] for item in result["disabled"]], ["a1"])
        self.assertFalse(rows["a1"]["active"])
        self.assertTrue(rows["g1"]["active"] and rows["g1"]["game_enabled"])
        self.assertTrue(rows["a2"]["active"] and rows["a2"]["game_enabled"])
        self.assertEqual(self.addon_flags()["a1.vpk"], "0")
        self.assertEqual(self.addon_flags()["g1.vpk"], "1")
        self.assertEqual(self.addon_flags()["a2.vpk"], "1")
        again = self.control.disable_selected(self.core, ["a1"])
        self.assertFalse(again["changed"])
        self.assertEqual(again["disabled"], [])

    def test_disable_selected_blocks_running_and_unknown_ids(self):
        self.core.activate("A")
        before = self.core.scan()["active_vpk_count"]
        self.running = True
        with self.assertRaises(ManagerError) as running:
            self.control.disable_selected(self.core, ["a1"])
        self.assertEqual(running.exception.code, "GAME_RUNNING")
        self.running = False
        with self.assertRaises(ManagerError) as unknown:
            self.control.disable_selected(self.core, ["a1", "does-not-exist"])
        self.assertEqual(unknown.exception.code, "UNKNOWN_MOD")
        self.assertEqual(self.core.scan()["active_vpk_count"], before)

    def test_conflicting_enable_is_blocked_then_replace_is_verified(self):
        self.control.set_enabled(self.core, "a1", True)
        before = self.core.scan()
        with self.assertRaises(ManagerError) as caught:
            self.control.set_enabled(self.core, "b1", True)
        self.assertEqual(caught.exception.code, "MOD_CONFLICT")
        self.assertEqual(caught.exception.details["conflicts"][0]["id"], "a1")
        self.assertEqual(self.core.scan()["active_vpk_count"], before["active_vpk_count"])
        after = self.control.set_enabled(self.core, "b1", True, replace_conflicts=True)
        rows = self.rows(after["state"])
        self.assertFalse(rows["a1"]["active"])
        self.assertTrue(rows["b1"]["active"] and rows["b1"]["game_enabled"])
        self.assertEqual(self.addon_flags()["a1.vpk"], "0")
        self.assertEqual(self.addon_flags()["b1.vpk"], "1")
        self.assertEqual(after["conflicts_resolved"][0]["id"], "a1")
        disabled = self.control.set_enabled(self.core, "b1", False)
        self.assertEqual(disabled["state"]["active_vpk_count"], 0)
        self.assertEqual(disabled["state"]["mode"], "off")
        self.assertEqual(self.addon_flags()["b1.vpk"], "0")

    def test_activate_syncs_all_flags_and_preserves_unknown_addonlist_entries(self):
        self.core.addonlist_path.write_text('"AddonList"\n{\n\t"999999999.vpk"\t\t"1"\n}\n', encoding="utf-8")
        result = self.core.activate("A")
        flags = self.addon_flags()
        self.assertEqual(flags["999999999.vpk"], "1")
        for ident in ("g1", "a1", "a2"):
            self.assertEqual(flags[f"{ident}.vpk"], "1")
            self.assertTrue(self.rows(result["state"])[ident]["game_enabled"])
        self.assertEqual(flags["b1.vpk"], "0")
        self.assertEqual(result["state"]["mode"], "active")
        self.assertEqual(result["state"]["effective_vpk_count"], 3)

    def test_flagged_off_mod_can_be_enabled_without_moving_file(self):
        self.core.activate("A")
        # Simulate the game having addonlist=0 while the VPK is physically present.
        raw = self.core.addonlist_path.read_text(encoding="utf-8").replace('"a1.vpk"\t\t"1"', '"a1.vpk"\t\t"0"')
        self.core.addonlist_path.write_text(raw, encoding="utf-8")
        state = self.core.scan()
        row = self.rows(state)["a1"]
        self.assertTrue(row["active"])
        self.assertFalse(row["game_enabled"])
        self.assertEqual(state["effective_vpk_count"], 2)
        stat_before = (self.addons / "a1.vpk").stat()
        result = self.control.set_enabled(self.core, "a1", True)
        stat_after = (self.addons / "a1.vpk").stat()
        self.assertTrue(result["state"]["effective_vpk_count"] == 3)
        self.assertEqual(stat_before.st_ino, stat_after.st_ino)
        self.assertEqual(stat_before.st_mtime_ns, stat_after.st_mtime_ns)
        self.assertEqual(self.addon_flags()["a1.vpk"], "1")

    def test_only_game_enabled_mods_trigger_conflict_guard(self):
        self.core.activate("A")
        raw = self.core.addonlist_path.read_text(encoding="utf-8").replace('"a1.vpk"\t\t"1"', '"a1.vpk"\t\t"0"')
        self.core.addonlist_path.write_text(raw, encoding="utf-8")
        # a1 is on disk but disabled by addonlist, so loading b1 is allowed.
        result = self.control.set_enabled(self.core, "b1", True)
        rows = self.rows(result["state"])
        self.assertTrue(rows["b1"]["game_enabled"])
        self.assertFalse(rows["a1"]["game_enabled"])
        self.assertTrue(rows["a1"]["active"])
        # Turning a1 back on now conflicts with loaded b1 and is blocked first.
        with self.assertRaises(ManagerError) as caught:
            self.control.set_enabled(self.core, "a1", True)
        self.assertEqual(caught.exception.code, "MOD_CONFLICT")
        self.assertEqual(caught.exception.details["conflicts"][0]["id"], "b1")

    def test_game_running_and_unknown_mod_are_blocked(self):
        self.running = True
        with self.assertRaises(ManagerError) as caught:
            self.control.set_enabled(self.core, "a1", True)
        self.assertEqual(caught.exception.code, "GAME_RUNNING")
        self.running = False
        with self.assertRaises(ManagerError) as caught:
            self.control.set_enabled(self.core, "does-not-exist", True)
        self.assertEqual(caught.exception.code, "UNKNOWN_MOD")

    def test_failed_addonlist_write_rolls_back_file_moves(self):
        with mock.patch.object(self.core, "_sync_addonlist", side_effect=ManagerError("disk write failed", "ADDONLIST_WRITE_FAILED")):
            with self.assertRaises(ManagerError):
                self.core.activate("A")
        self.assertEqual(self.core.scan()["mode"], "off")
        for ident in ("g1", "a1", "a2"):
            self.assertTrue((self.library / ("通用模组" if ident == "g1" else "方案A_测试") / f"{ident}.vpk").is_file())
            self.assertFalse((self.addons / f"{ident}.vpk").exists())

    def test_force_enable_keeps_all_conflicting_mods_loaded_and_warns(self):
        self.control.set_enabled(self.core, "a1", True)
        with self.assertRaises(ManagerError) as blocked:
            self.control.set_enabled(self.core, "b1", True)
        self.assertEqual(blocked.exception.code, "MOD_CONFLICT")
        forced = self.control.set_enabled(self.core, "b1", True, force_conflicts=True)
        self.assertTrue(forced["changed"])
        self.assertEqual(forced["conflicts_resolved"], [])
        self.assertEqual([x["id"] for x in forced["conflicts_preserved"]], ["a1"])
        self.assertIn("已强制同时启用", forced["message"])
        self.assertIn("保留冲突项", forced["message"])
        state = forced["state"]
        rows = self.rows(state)
        self.assertTrue(rows["a1"]["active"] and rows["a1"]["game_enabled"])
        self.assertTrue(rows["b1"]["active"] and rows["b1"]["game_enabled"])
        self.assertEqual(state["mode"], "custom")
        self.assertEqual((state["active_vpk_count"], state["effective_vpk_count"]), (2, 2))
        flags = self.addon_flags()
        self.assertEqual((flags["a1.vpk"], flags["b1.vpk"]), ("1", "1"))
        self.assertTrue((self.addons / "a1.vpk").is_file())
        self.assertTrue((self.addons / "b1.vpk").is_file())
        self.assertTrue(any(c["id"] == "a1" for c in self.control.report()["mods"]["b1"]["conflicts"]))
        with self.assertRaises(ManagerError) as both:
            self.control.set_enabled(self.core, "a2", True, replace_conflicts=True, force_conflicts=True)
        self.assertEqual(both.exception.code, "BAD_CONFLICT_MODE")
        # Turning off the forced mod leaves the original conflicting mod enabled.
        off = self.control.set_enabled(self.core, "b1", False)
        rows = self.rows(off["state"])
        self.assertTrue(rows["a1"]["active"] and rows["a1"]["game_enabled"])
        self.assertFalse(rows["b1"]["active"])
        self.assertEqual(self.addon_flags()["a1.vpk"], "1")


if __name__ == "__main__":
    unittest.main(verbosity=2)
