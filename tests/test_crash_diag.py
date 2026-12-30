from __future__ import annotations

import json
import struct
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from crash_diag import CrashDiagnostics, classify_text, inspect_minidump  # noqa: E402


def make_state(active_key="A", mode="active"):
    universal = [
        {"id": "u-particles", "title": "Ultra Particle FX", "vpk_filename": "u-particles.vpk", "active": mode == "active"},
        {"id": "u-ak47", "title": "AK47 Skin Pack", "vpk_filename": "u-ak47.vpk", "active": mode == "active"},
    ]
    theme = [
        {"id": "a-model", "title": "Weapon Material Pack", "vpk_filename": "a-model.vpk", "active": mode == "active" and active_key == "A"},
        {"id": "a-map", "title": "Custom Map Alpha", "vpk_filename": "a-map.vpk", "active": mode == "active" and active_key == "A"},
    ]
    schemes = [
        {"key": "通用", "mods": universal, "status": "active" if mode == "active" else "inactive"},
        {"key": "A", "mods": theme, "status": "active" if active_key == "A" and mode == "active" else "inactive"},
    ]
    active_vpks = sum(1 for s in schemes for m in s["mods"] if m["active"])
    return {"app_id": "l4d2-mod-manager", "mode": mode if active_vpks or mode == "off" else "mixed",
            "active_key": active_key if active_vpks else None, "base_key": "通用", "active_vpk_count": active_vpks,
            "game_running": False, "blocking": False, "schemes": schemes}


def build_minidump(path: Path, *, extra: bytes = b"") -> None:
    """Build a minimal MDMP with one module, an exception and text markers."""
    header = bytearray(32)
    header[:4] = b"MDMP"
    struct.pack_into("<II", header, 8, 2, 32)
    modules_rva = 56
    modules = bytearray(4 + 108)
    struct.pack_into("<I", modules, 0, 1)
    struct.pack_into("<QI", modules, 4, 0x70000000, 0x100000)
    name = "C:\\Windows\\System32\\KERNELBASE.dll".encode("utf-16-le")
    name_blob = struct.pack("<I", len(name)) + name
    struct.pack_into("<I", modules, 4 + 20, modules_rva + len(modules))
    exception_rva = modules_rva + len(modules) + len(name_blob)
    exception = bytearray(168)
    struct.pack_into("<II", exception, 8, 0xC0000005, 0)
    struct.pack_into("<Q", exception, 24, 0x70012340)
    directory = bytearray(24)
    struct.pack_into("<III", directory, 0, 4, len(modules), modules_rva)
    struct.pack_into("<III", directory, 12, 6, len(exception), exception_rva)
    path.write_bytes(bytes(header + directory + modules + name_blob + exception) + extra)


class CrashDiagnosticsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.game = self.root / "game"
        (self.game / "left4dead2").mkdir(parents=True)
        manager = self.root / "manager"
        manager.mkdir()
        catalog = {"schemes": [
            {"key": "通用", "mods": [
                {"id": "u-particles", "title": "Ultra Particle FX", "vpk_filename": "u-particles.vpk",
                 "files": [{"kind": "vpk", "sha256": "sha-particle"}]},
                {"id": "u-ak47", "title": "AK47 Skin Pack", "vpk_filename": "u-ak47.vpk",
                 "files": [{"kind": "vpk", "sha256": "sha-ak"}]},
            ]},
            {"key": "A", "mods": [
                {"id": "a-model", "title": "Weapon Material Pack", "vpk_filename": "a-model.vpk",
                 "files": [{"kind": "vpk", "sha256": "sha-model"}]},
                {"id": "a-map", "title": "Custom Map Alpha", "vpk_filename": "a-map.vpk",
                 "files": [{"kind": "vpk", "sha256": "sha-map"}]},
            ]},
        ]}
        cache = {"vpk": {
            "sha-particle": {"entries": {"particles/test.pcf": {}, "materials/a.vmt": {}}},
            "sha-ak": {"entries": {"models/weapons/ak.mdl": {}, "materials/ak.vmt": {}, "sound/ak.wav": {}}},
            "sha-model": {"entries": {"models/weapons/huge.mdl": {}, "models/weapons/huge.vtx": {}, "models/weapons/huge.vvd": {}, "materials/many/a.vmt": {}, "materials/many/a.vtf": {}}},
            "sha-map": {"entries": {"maps/custom.bsp": {}, "scripts/vscripts/map.nut": {}, "materials/map/a.vmt": {}}},
        }}
        (manager / "catalog.json").write_text(json.dumps(catalog), encoding="utf-8")
        (manager / "cache.json").write_text(json.dumps(cache), encoding="utf-8")
        (self.game / "left4dead2" / "addonlist.txt").write_text(
            '"AddonList"\n{\n\t"u-particles.vpk"\t\t"1"\n\t"u-ak47.vpk"\t\t"0"\n\t"a-model.vpk"\t\t"1"\n\t"a-map.vpk"\t\t"1"\n}\n', encoding="utf-8")
        self.diag = CrashDiagnostics(self.game, manager, manager / "catalog.json", manager / "cache.json",
                                     event_provider=lambda: [], steam_dump_dirs=[])

    def tearDown(self):
        self.tmp.cleanup()

    def test_config_baseline_records_only_changes(self):
        state = make_state()
        first = self.diag.observe(state)
        self.assertTrue(first["recorded"])
        self.assertFalse(self.diag.observe(state)["recorded"])
        self.assertEqual(len(self.diag.data["configs"]), 1)
        off = self.diag.observe(make_state(mode="off", active_key=None))
        self.assertTrue(off["recorded"])
        self.assertEqual(len(self.diag.data["configs"]), 2)
        self.assertTrue((self.root / "manager" / "diagnostics_state.json").exists())

    def test_empty_evidence_never_invents_suspects_and_finds_addonlist_mismatch(self):
        report = self.diag.diagnose(make_state(), "")
        self.assertEqual(report["evidence"]["quality"], "none")
        self.assertEqual(report["evidence"]["suspects"], [])
        self.assertEqual(report["addonlist"]["disabled_count"], 1)
        self.assertEqual(report["addonlist"]["disabled"][0]["id"], "u-ak47")
        self.assertEqual(report["config"]["effective_vpk_count"], 3)
        self.assertEqual(report["recommended_id"], "all_off")
        self.assertTrue(any("启用状态不一致" in w for w in report["warnings"]))
        self.assertEqual([r["id"] for r in report["recommendations"]], ["base_only", "all_off"])

    def test_disable_recommendations_carry_exact_remove_counts_for_buttons(self):
        report = self.diag.diagnose(make_state(), "")
        plans = {plan["id"]: plan for plan in report["recommendations"]}
        self.assertEqual(len(plans["base_only"]["removes"]), 2)
        self.assertEqual(len(plans["all_off"]["removes"]), 4)
        self.assertEqual({m["id"] for m in plans["base_only"]["removes"]}, {"a-model", "a-map"})
        self.assertEqual({m["id"] for m in plans["all_off"]["removes"]},
                         {"u-particles", "u-ak47", "a-model", "a-map"})

    def test_named_mod_is_strong_evidence(self):
        report = self.diag.diagnose(make_state(), "Failed to load addon: a-model.vpk (missing material)")
        self.assertEqual(report["evidence"]["quality"], "strong")
        self.assertEqual(report["evidence"]["category"], "named_in_error")
        self.assertEqual([s["id"] for s in report["evidence"]["suspects"]], ["a-model"])
        self.assertEqual(report["evidence"]["suspects"][0]["scheme"], "A")
        self.assertFalse(any(s["id"] == "u-ak47" for s in report["evidence"]["suspects"]))

    def test_entity_overflow_is_only_heuristic_resource_ranking(self):
        report = self.diag.diagnose(make_state(), "ED_Alloc: no free edicts")
        ev = report["evidence"]
        self.assertEqual(ev["quality"], "heuristic")
        self.assertEqual(ev["category"], "entity_overflow")
        self.assertTrue(any(s["id"] == "u-particles" for s in ev["suspects"]))
        self.assertFalse(any(s["id"] == "u-ak47" for s in ev["suspects"]))
        self.assertTrue(all(s["confidence"] == "heuristic" for s in ev["suspects"]))
        self.assertEqual(ev["suspects"][0]["reasons"][0].split(" ")[0], "1")
        self.assertIn("不是已证实", ev["summary"])

    def test_generic_assert_does_not_rank_mods(self):
        report = self.diag.diagnose(make_state(), "Assertion Failed: something broke")
        self.assertEqual(report["evidence"]["category"], "generic_assert")
        self.assertEqual(report["evidence"]["suspects"], [])
        self.assertEqual(report["recommended_id"], "all_off")

    def test_new_oom_and_material_signatures_are_classified(self):
        self.assertEqual(classify_text("ShaderAPIDX8::CreateD3DTexture: E_OUTOFMEMORY")["id"], "gpu_out_of_memory")
        self.assertEqual(classify_text("OUT OF MEMORY! attempted allocation size: 380160")["id"], "process_out_of_memory")
        self.assertEqual(classify_text("KeyValues Error: RecursiveLoadFromBuffer in file materials/many/a.vmt")["id"], "material_corruption")
        self.assertEqual(classify_text('Error: Material "x" uses unknown shader "PBR"')["id"], "material_corruption")
        self.assertEqual(classify_text("KeyValues Error: RecursiveLoadFromBuffer in file addons\\123.vpk\\addoninfo.txt")["id"], "addoninfo_corruption")
        self.assertEqual(classify_text("Assertion Failed: something broke")["id"], "generic_assert")

    def test_material_error_paths_map_to_active_vpk_and_skip_disabled(self):
        text = ('KeyValues Error: LoadFromBuffer: missing { in file materials/many/a.vmt\n'
                'Error: Material "x" uses unknown shader "PBR"')
        report = self.diag.diagnose(make_state(), text)
        ev = report["evidence"]
        self.assertEqual(ev["quality"], "path")
        self.assertEqual(ev["category"], "material_corruption")
        self.assertEqual([s["id"] for s in ev["suspects"]], ["a-model"])
        self.assertEqual(ev["suspects"][0]["confidence"], "material")
        self.assertTrue(any("materials/many/a.vmt" in r for r in ev["suspects"][0]["reasons"]))
        self.assertFalse(any(s["id"] == "u-ak47" for s in ev["suspects"]))

    def test_material_path_without_rule_is_still_a_path_hit(self):
        report = self.diag.diagnose(make_state(), "Unable to load materials/map/a.vmt")
        ev = report["evidence"]
        self.assertEqual(ev["quality"], "path")
        self.assertEqual(ev["category"], "material_path")
        self.assertEqual([s["id"] for s in ev["suspects"]], ["a-map"])

    def test_direct_name_material_path_and_oom_are_combined(self):
        text = ("ShaderAPIDX8::CreateD3DTexture: E_OUTOFMEMORY\n"
                "KeyValues Error: RecursiveLoadFromBuffer in file addons\\u-particles.vpk\\addoninfo.txt\n"
                "KeyValues Error: LoadFromBuffer: missing { in file materials/many/a.vmt")
        report = self.diag.diagnose(make_state(), text)
        ev = report["evidence"]
        self.assertEqual(ev["quality"], "strong")
        self.assertEqual(ev["category"], "named_in_error")
        self.assertEqual(ev["label"], "显卡纹理/显存资源耗尽")
        self.assertEqual([s["id"] for s in ev["suspects"]], ["u-particles", "a-model"])
        self.assertEqual([s["confidence"] for s in ev["suspects"]], ["strong", "material"])
        self.assertIn("材质路径", ev["summary"])
        self.assertIn("E_OUTOFMEMORY", ev["matched"])
        plan = next(p for p in report["recommendations"] if p["id"] == "disable_suspects")
        self.assertEqual(plan["action"], "disable_selected")
        self.assertEqual(plan["payload"]["ids"], ["u-particles", "a-model"])
        self.assertEqual([m["id"] for m in plan["removes"]], ["u-particles", "a-model"])
        self.assertEqual(report["recommended_id"], "disable_suspects")

    def test_heuristic_only_evidence_does_not_invent_targeted_error_mod_plan(self):
        report = self.diag.diagnose(make_state(), "ED_Alloc: no free edicts")
        self.assertNotIn("disable_suspects", [p["id"] for p in report["recommendations"]])
        self.assertTrue(report["evidence"]["suspects"])
        self.assertTrue(all(s["confidence"] == "heuristic" for s in report["evidence"]["suspects"]))
        self.assertNotEqual(report["recommended_id"], "disable_suspects")

    def test_large_console_log_keeps_fatal_tail_for_auto_analysis(self):
        game_log = self.game / "left4dead2" / "console.log"
        game_log.write_text("noise line\n" * 9000 + "ShaderAPIDX8::CreateD3DTexture: E_OUTOFMEMORY\n", encoding="utf-8")
        report = self.diag.diagnose(make_state(), "")
        auto = report["auto_scan"]
        self.assertTrue(auto["used"])
        selected = next(item for item in auto["items"] if item["selected"])
        self.assertIn("E_OUTOFMEMORY", selected["text"])
        self.assertEqual(report["evidence"]["category"], "gpu_out_of_memory")

    def test_minidump_exception_module_oom_and_heapsize_are_read(self):
        dump = self.root / "steam.dmp"
        build_minidump(dump, extra=b"\nOUT OF MEMORY! attempted allocation size: 380160\n-heapsize 9000000\n")
        result = inspect_minidump(dump)
        self.assertTrue(result["readable"])
        self.assertEqual(result["modules_count"], 1)
        self.assertEqual(result["exception_code"], "0xC0000005")
        self.assertEqual(result["exception_address"], "0x70012340")
        self.assertEqual(result["exception_module"], "kernelbase.dll")
        self.assertEqual(result["oom_allocation"], 380160)
        self.assertEqual(result["heapsize_kb"], 9000000)

    def test_steam_dump_is_listed_and_reported_and_game_dump_wins_same_second(self):
        steam_dir = self.root / "steam" / "dumps"
        steam_dir.mkdir(parents=True)
        build_minidump(steam_dir / "crash_left4dead2.exe_20261228221419_1.dmp",
                       extra=b"OUT OF MEMORY! attempted allocation size: 380160\n-heapsize 9000000\n")
        manager = self.root / "manager"
        diag = CrashDiagnostics(self.game, manager, manager / "catalog.json", manager / "cache.json",
                                event_provider=lambda: [], steam_dump_dirs=[steam_dir])
        report = diag.diagnose(make_state(), "")
        latest = report["dumps"]["latest"]
        self.assertEqual(latest["name"], "crash_left4dead2.exe_20261228221419_1.dmp")
        self.assertEqual(latest["source"], "steam")
        self.assertEqual(latest["exception_code"], "0xC0000005")
        self.assertEqual(latest["exception_module"], "kernelbase.dll")
        self.assertEqual(latest["oom_allocation"], 380160)
        self.assertEqual(latest["heapsize_kb"], 9000000)
        self.assertTrue(any("attempted allocation size 380160" in w for w in report["warnings"]))
        self.assertTrue(any("-heapsize 9000000" in w for w in report["warnings"]))
        game_dump = self.game / "left4dead2_crash_20261228221419_1.mdmp"
        game_dump.write_bytes(b"MDMP" + b"\0" * 60)
        report = diag.diagnose(make_state(), "")
        self.assertEqual(report["dumps"]["latest"]["name"], game_dump.name)
        self.assertEqual(report["dumps"]["latest"]["source"], "game")

    def test_old_dump_is_flagged_as_before_current_baseline(self):
        old = self.game / "left4dead2_assert_20200101000000_1.mdmp"
        old.write_bytes(b"MDMP" + b"\0" * 60)
        zero = self.game / "left4dead2_assert_20261227165428_1.mdmp"
        zero.write_bytes(b"")
        report = self.diag.diagnose(make_state(), "")
        latest = report["dumps"]["latest"]
        self.assertEqual(latest["name"], old.name)
        self.assertEqual(latest["config_link"], "before_baseline")
        self.assertFalse(latest["readable"])
        self.assertEqual(report["dumps"]["failed_count"], 1)
        self.assertTrue(any("早于本排查功能" in w for w in report["warnings"]))

    def test_classifier_and_malformed_dump_are_safe(self):
        self.assertEqual(classify_text("SV_WriteDelta: overflow")["id"], "network_desync")
        self.assertEqual(classify_text("d3d9 device lost")["id"], "graphics_failure")
        self.assertIsNone(classify_text("这里只是普通的聊天文本"))
        bad = self.root / "bad.mdmp"
        bad.write_bytes(b"not a dump" * 10)
        result = inspect_minidump(bad)
        self.assertFalse(result["readable"])
        self.assertIn("MDMP", result["note"])

    def test_local_console_log_is_found_and_auto_analyzed(self):
        game_log = self.game / "left4dead2" / "console.log"
        game_log.write_text("loading map...\\nED_Alloc: no free edicts\\n", encoding="utf-8")
        report = self.diag.diagnose(make_state(), "")
        auto = report["auto_scan"]
        self.assertTrue(auto["used"])
        self.assertEqual(auto["selected_id"], f"file:{game_log.resolve()}")
        self.assertEqual(report["text_source"], "auto")
        selected = next(item for item in auto["items"] if item["selected"])
        self.assertEqual(selected["source"], "local_log")
        self.assertEqual(selected["kind"], "error_log")
        self.assertIn("ED_Alloc", selected["text"])
        self.assertEqual(report["evidence"]["category"], "entity_overflow")
        self.assertTrue(any("已自动采用本机证据" in warning for warning in report["warnings"]))

    def test_manual_pasted_or_imported_text_stays_priority_over_auto(self):
        game_log = self.game / "left4dead2" / "console.log"
        game_log.write_text("ED_Alloc: no free edicts", encoding="utf-8")
        report = self.diag.diagnose(make_state(), "Failed to load addon: a-model.vpk")
        self.assertEqual(report["text_source"], "manual")
        self.assertFalse(report["auto_scan"]["used"])
        self.assertEqual(report["evidence"]["quality"], "strong")
        self.assertEqual(report["evidence"]["suspects"][0]["id"], "a-model")

    def test_resource_leak_monitor_is_listed_but_not_treated_as_crash(self):
        provider = lambda: [{"time": "2026-12-26T15:08:16", "id": 1001, "provider": "Windows Error Reporting",
                             "message": "Event Name: RADAR_PRE_LEAK_WOW64 · P1: left4dead2.exe"}]
        diag = CrashDiagnostics(self.game, self.root / "manager", self.root / "manager" / "catalog.json",
                                self.root / "manager" / "cache.json", event_provider=provider, steam_dump_dirs=[])
        report = diag.diagnose(make_state(), "")
        auto = report["auto_scan"]
        self.assertEqual(len(auto["items"]), 1)
        self.assertFalse(auto["items"][0]["eligible"])
        self.assertEqual(auto["items"][0]["kind"], "resource_leak")
        self.assertFalse(auto["used"])
        self.assertIsNone(auto["selected_id"])
        self.assertEqual(report["evidence"]["quality"], "none")
        self.assertTrue(any("未检索到可用于分析" in warning for warning in report["warnings"]))

    def test_windows_application_crash_event_is_auto_classified_without_inventing_mod(self):
        provider = lambda: [{"time": "2026-12-27T23:01:02", "id": 1000, "provider": "Application Error",
                             "message": "Faulting application name: left4dead2.exe\\nFaulting module name: client.dll\\nException code: 0xc0000005"}]
        diag = CrashDiagnostics(self.game, self.root / "manager", self.root / "manager" / "catalog.json",
                                self.root / "manager" / "cache.json", event_provider=provider, steam_dump_dirs=[])
        report = diag.diagnose(make_state(), "")
        auto = report["auto_scan"]
        self.assertTrue(auto["used"])
        self.assertEqual(auto["items"][0]["kind"], "windows_crash")
        self.assertEqual(report["evidence"]["category"], "access_violation")
        self.assertEqual(report["evidence"]["suspects"], [])
        self.assertEqual(report["text_source"], "auto")

    def test_event_provider_failure_is_reported_and_other_logs_still_work(self):
        def broken():
            raise OSError("事件日志服务暂不可用")
        (self.game / "left4dead2" / "error.log").write_text("SCRIPT ERROR: bad script", encoding="utf-8")
        diag = CrashDiagnostics(self.game, self.root / "manager", self.root / "manager" / "catalog.json",
                                self.root / "manager" / "cache.json", event_provider=broken, steam_dump_dirs=[])
        report = diag.diagnose(make_state(), "")
        self.assertIn("事件日志服务暂不可用", report["auto_scan"]["windows_error"])
        self.assertTrue(report["auto_scan"]["used"])
        self.assertEqual(report["evidence"]["category"], "script_error")

    def test_diagnostics_history_is_isolated_per_bound_game_root(self):
        self.diag.observe(make_state())
        self.assertEqual(len(self.diag.data["configs"]), 1)
        other_game = self.root / "other_game"
        (other_game / "left4dead2").mkdir(parents=True)
        (other_game / "left4dead2" / "addonlist.txt").write_text(
            '"AddonList"\n{\n\t"other.vpk"\t\t"1"\n}\n', encoding="utf-8")
        manager = self.root / "manager"
        other = CrashDiagnostics(other_game, manager, manager / "catalog.json", manager / "cache.json",
                                 event_provider=lambda: [], steam_dump_dirs=[])
        self.assertEqual(other.data["game_root"], str(other_game))
        self.assertEqual(other.data["configs"], [])
        self.assertEqual(other.data["dumps"], {})
        report = other.diagnose(make_state(), "")
        self.assertEqual(report["game_root"], str(other_game))
        # addonlist is read from the newly bound game directory, not the old one.
        self.assertEqual(report["addonlist"]["disabled_count"], 0)
        self.assertEqual(report["addonlist"]["present"], True)
        stored = json.loads((manager / "diagnostics_state.json").read_text(encoding="utf-8"))
        self.assertEqual(stored["game_root"], str(other_game))
        self.assertEqual(len(stored["configs"]), 1)
        # Switching back also starts from a clean baseline instead of reviving old records.
        back = CrashDiagnostics(self.game, manager, manager / "catalog.json", manager / "cache.json",
                                event_provider=lambda: [], steam_dump_dirs=[])
        self.assertEqual(back.data["configs"], [])
        self.assertEqual(back.data["game_root"], str(self.game))

    def test_legacy_diagnostics_state_without_game_root_is_reset(self):
        manager = self.root / "manager"
        (manager / "diagnostics_state.json").write_text(json.dumps({
            "schema": 1, "configs": [{"signature": "old"}], "dumps": {"k": {"note": "old"}},
        }), encoding="utf-8")
        diag = CrashDiagnostics(self.game, manager, manager / "catalog.json", manager / "cache.json",
                                event_provider=lambda: [], steam_dump_dirs=[])
        self.assertEqual(diag.data["game_root"], str(self.game))
        self.assertEqual(diag.data["configs"], [])
        self.assertEqual(diag.data["dumps"], {})


if __name__ == "__main__":
    unittest.main(verbosity=2)
