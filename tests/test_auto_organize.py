from __future__ import annotations

import hashlib
import json
import os
import struct
import sys
import tempfile
import unittest
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from auto_organize import LibraryOrganizer, infer_slots  # noqa: E402
from vpk_reader import read_vpk  # noqa: E402


def build_vpk(path: Path, files: dict[str, bytes]) -> None:
    """Build a minimal valid L4D2 VPK v1 for tests."""
    grouped: dict[str, dict[str, dict[str, bytes]]] = {}
    for raw, data in files.items():
        if "/" in raw:
            directory, leaf = raw.rsplit("/", 1)
        else:
            directory, leaf = " ", raw
        if "." in leaf:
            name, ext = leaf.rsplit(".", 1)
        else:
            name, ext = leaf, " "
        grouped.setdefault(ext, {}).setdefault(directory, {})[name] = data
    tree = bytearray()
    payload = bytearray()
    for ext in sorted(grouped):
        tree.extend(ext.encode() + b"\0")
        for directory in sorted(grouped[ext]):
            tree.extend(directory.encode() + b"\0")
            for name in sorted(grouped[ext][directory]):
                data = grouped[ext][directory][name]
                tree.extend(name.encode() + b"\0")
                crc = zlib.crc32(data) & 0xFFFFFFFF
                tree.extend(struct.pack("<IHHIIH", crc, 0, 0x7FFF, len(payload), len(data), 0xFFFF))
                payload.extend(data)
            tree.extend(b"\0")
        tree.extend(b"\0")
    tree.extend(b"\0")
    path.write_bytes(struct.pack("<III", 0x55AA1234, 1, len(tree)) + bytes(tree) + bytes(payload))


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class AutoOrganizeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.addons = self.root / "addons"
        self.library = self.root / "library"
        self.inbox = self.root / "inbox"
        self.addons.mkdir()
        self.library.mkdir()
        self.inbox.mkdir()
        self.entries = {
            "g1": ("通用模组", {"addoninfo.txt": b'"AddonInfo" { addontitle "Base helper" }', "materials/base.vtf": b"base"}),
            "aka": ("方案A", {"addoninfo.txt": b'"AddonInfo" { addontitle "AK Alpha" }', "models/v_models/v_rifle_ak47.mdl": b"AK-A"}),
            "akb": ("方案B", {"addoninfo.txt": b'"AddonInfo" { addontitle "AK Beta" }', "models/v_models/v_rifle_ak47.mdl": b"AK-B"}),
            "misa": ("方案A", {"addoninfo.txt": b'"AddonInfo" { addontitle "Machete A" }', "models/weapons/melee/v_machete.mdl": b"M-A"}),
            "misb": ("方案B", {"addoninfo.txt": b'"AddonInfo" { addontitle "Machete B" }', "models/weapons/melee/v_machete.mdl": b"M-B"}),
        }
        schemes = {}
        for ident, (folder, files) in self.entries.items():
            d = self.library / folder
            d.mkdir(exist_ok=True)
            build_vpk(d / f"{ident}.vpk", files)
            data = (d / f"{ident}.vpk").read_bytes()
            row = {"id": ident, "title": files["addoninfo.txt"].decode().split('addontitle "')[1].split('"')[0], "vpk_filename": f"{ident}.vpk", "jpg_filename": None, "files": [{"filename": f"{ident}.vpk", "kind": "vpk", "size": len(data), "sha256": digest(data)}]}
            schemes.setdefault(folder, []).append(row)
        catalog_schemes = []
        for key, folder in [("通用", "通用模组"), ("A", "方案A"), ("B", "方案B")]:
            rows = schemes.get(folder, [])
            catalog_schemes.append({"key": key, "folder": folder, "description": "test", "mod_count": len(rows), "vpk_bytes": sum(r["files"][0]["size"] for r in rows), "mods": rows})
        self.catalog_path = self.root / "catalog.json"
        self.catalog = {"schema": 2, "app_id": "l4d2-mod-manager", "generated_at": "test", "addons_root": str(self.addons), "library_root": str(self.library), "inbox_path": str(self.inbox), "base_key": "通用", "schemes": catalog_schemes}
        self.catalog_path.write_text(json.dumps(self.catalog), encoding="utf-8")
        self.organizer = LibraryOrganizer(self.catalog_path, self.inbox, self.root / "cache.json", self.root / "history.jsonl")

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_infer_slots_and_map_exclusion(self) -> None:
        ak = {"models/v_models/v_rifle_ak47.mdl": {}}
        self.assertEqual(infer_slots(ak, "anything"), {"weapon:ak47"})
        self.assertEqual(infer_slots({"models/weapons/melee/v_machete.mdl": {}}, "anything"), {"weapon:machete"})
        self.assertEqual(infer_slots({"models/v_models/v_knife_t.mdl": {}}, "anything"), {"weapon:knife"})
        map_files = {"maps/c1m1.bsp": {}, "scripts/melee/katana.txt": {}}
        self.assertEqual(infer_slots(map_files, "campaign"), set())

    def test_vpk_roundtrip_and_crc(self) -> None:
        p = self.root / "roundtrip.vpk"
        build_vpk(p, {"addoninfo.txt": b'"AddonInfo" { addontitle "Round Trip" }', "materials/a.vtf": b"abc"})
        data = read_vpk(p)
        self.assertEqual(data["crc_failures"], 0)
        self.assertEqual(data["entry_count"], 2)
        bad = bytearray(p.read_bytes())
        bad[-1] ^= 0xFF
        p.write_bytes(bad)
        with self.assertRaises(Exception):
            read_vpk(p)

    def test_new_universal_and_conflicting_mods_auto_import(self) -> None:
        build_vpk(self.inbox / "new_common.vpk", {"addoninfo.txt": b'"AddonInfo" { addontitle "Fresh Universal" }', "materials/fresh.vtf": b"fresh"})
        (self.inbox / "new_common.jpg").write_bytes(b"thumb")
        build_vpk(self.inbox / "new_ak.vpk", {"addoninfo.txt": b'"AddonInfo" { addontitle "Fresh AK" }', "models/v_models/v_rifle_ak47.mdl": b"AK-NEW"})
        plan = self.organizer.build_plan()
        p = plan["preview"]
        self.assertEqual({x["id"]: x["assigned_key"] for x in p["new_mods"]}, {"new_common": "通用", "new_ak": "C"})
        self.assertEqual(p["after_counts"], {"通用": 2, "A": 2, "B": 2, "C": 1})
        res = self.organizer.apply_plan(plan)
        self.assertEqual(res["moved_files"], 3)
        self.assertTrue((self.library / "通用模组" / "new_common.vpk").is_file())
        self.assertTrue((self.library / "通用模组" / "new_common.jpg").is_file())
        self.assertTrue((self.library / "方案C_自动方案" / "new_ak.vpk").is_file())
        newcat = json.loads(self.catalog_path.read_text(encoding="utf-8"))
        self.assertEqual([s["key"] for s in newcat["schemes"]], ["通用", "A", "B", "C"])
        self.assertEqual(next(s["mod_count"] for s in newcat["schemes"] if s["key"] == "通用"), 2)
        self.assertEqual(next(m["title"] for s in newcat["schemes"] for m in s["mods"] if m["id"] == "new_ak"), "Fresh AK")
        self.assertFalse(list(self.inbox.glob("*.vpk")))

    def test_existing_safe_mod_in_theme_is_moved_to_general(self) -> None:
        # Add a conflict-free helper to theme A by hand; auto-organize must relocate it.
        d = self.library / "方案A"
        build_vpk(d / "safe_in_a.vpk", {"addoninfo.txt": b'addontitle "Safe Helper"', "materials/helper.vtf": b"helper"})
        data = (d / "safe_in_a.vpk").read_bytes()
        row = {"id": "safe_in_a", "title": "Safe Helper", "vpk_filename": "safe_in_a.vpk", "jpg_filename": None, "files": [{"filename": "safe_in_a.vpk", "kind": "vpk", "size": len(data), "sha256": digest(data)}]}
        for s in self.catalog["schemes"]:
            if s["key"] == "A":
                s["mods"].append(row); s["mod_count"] += 1; s["vpk_bytes"] += len(data)
        self.catalog_path.write_text(json.dumps(self.catalog), encoding="utf-8")
        organizer = LibraryOrganizer(self.catalog_path, self.inbox, self.root / "cache.json", self.root / "history.jsonl")
        plan = organizer.build_plan()
        self.assertIn("safe_in_a", {x["id"] for x in plan["preview"]["moved_existing_mods"]})
        organizer.apply_plan(plan)
        self.assertTrue((self.library / "通用模组" / "safe_in_a.vpk").is_file())
        self.assertFalse((self.library / "方案A" / "safe_in_a.vpk").exists())

    def test_duplicate_and_invalid_are_left_in_inbox(self) -> None:
        src = self.library / "方案A" / "aka.vpk"
        (self.inbox / "copy.vpk").write_bytes(src.read_bytes())
        (self.inbox / "broken.vpk").write_bytes(b"not a vpk")
        plan = self.organizer.build_plan()
        self.assertEqual(plan["preview"]["duplicates"][0]["filename"], "copy.vpk")
        self.assertEqual(plan["preview"]["invalid"][0]["filename"], "broken.vpk")
        self.assertEqual(plan["moves"], [])
        self.assertTrue((self.inbox / "copy.vpk").exists())
        self.assertTrue((self.inbox / "broken.vpk").exists())

    def test_new_competitor_displaces_former_universal_into_schemes(self) -> None:
        # A unique AWP in the universal base is safe until a competing AWP arrives.
        base_dir = self.library / "通用模组"
        build_vpk(base_dir / "awp_old.vpk", {"addoninfo.txt": b'addontitle "Old AWP"', "models/v_models/v_snip_awp.mdl": b"AWP-OLD"})
        data = (base_dir / "awp_old.vpk").read_bytes()
        row = {"id": "awp_old", "title": "Old AWP", "vpk_filename": "awp_old.vpk", "jpg_filename": None, "files": [{"filename": "awp_old.vpk", "kind": "vpk", "size": len(data), "sha256": digest(data)}]}
        self.catalog["schemes"][0]["mods"].append(row)
        self.catalog["schemes"][0]["mod_count"] += 1
        self.catalog["schemes"][0]["vpk_bytes"] += len(data)
        self.catalog_path.write_text(json.dumps(self.catalog), encoding="utf-8")
        build_vpk(self.inbox / "awp_new.vpk", {"addoninfo.txt": b'addontitle "New AWP"', "models/v_models/v_snip_awp.mdl": b"AWP-NEW"})
        organizer = LibraryOrganizer(self.catalog_path, self.inbox, self.root / "cache.json", self.root / "history.jsonl")
        plan = organizer.build_plan()
        p = plan["preview"]
        self.assertEqual(p["new_mods"][0]["assigned_key"] in {"A", "B", "C", "D", "E"}, True)
        self.assertIn("awp_old", {x["id"] for x in p["moved_existing_mods"]})
        moved_old = next(x for x in p["moved_existing_mods"] if x["id"] == "awp_old")
        self.assertNotEqual(moved_old["to"], "通用")
        self.assertNotEqual(moved_old["to"], p["new_mods"][0]["assigned_key"])
        self.assertNotIn("awp_old", {m["id"] for m in plan["new_catalog"]["schemes"][0]["mods"]})


if __name__ == "__main__":
    unittest.main(verbosity=2)
