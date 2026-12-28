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
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from manager_core import ModManagerCore  # noqa: E402
from mod_details import ModInspector, parse_addoninfo, slot_label  # noqa: E402
from image_sources import image_suffix  # noqa: E402
from vpk_reader import VpkReadError, read_vpk_entry  # noqa: E402


def build_vpk(path: Path, files: dict[str, bytes]) -> None:
    grouped = {}
    for raw, data in files.items():
        directory, leaf = raw.rsplit("/", 1) if "/" in raw else (" ", raw)
        name, ext = leaf.rsplit(".", 1) if "." in leaf else (leaf, " ")
        grouped.setdefault(ext, {}).setdefault(directory, {})[name] = data
    tree, payload = bytearray(), bytearray()
    for ext in sorted(grouped):
        tree.extend(ext.encode() + b"\0")
        for directory in sorted(grouped[ext]):
            tree.extend(directory.encode() + b"\0")
            for name in sorted(grouped[ext][directory]):
                data = grouped[ext][directory][name]
                tree.extend(name.encode() + b"\0")
                tree.extend(struct.pack("<IHHIIH", zlib.crc32(data) & 0xFFFFFFFF, 0, 0x7FFF, len(payload), len(data), 0xFFFF))
                payload.extend(data)
            tree.extend(b"\0")
        tree.extend(b"\0")
    tree.extend(b"\0")
    path.write_bytes(struct.pack("<III", 0x55AA1234, 1, len(tree)) + bytes(tree) + bytes(payload))


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class ModDetailsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.addons = self.root / "addons"
        self.library = self.root / "library"
        self.folder = self.library / "通用模组"
        self.addons.mkdir(); self.folder.mkdir(parents=True)
        self.info = b'"AddonInfo"\n{\n addonTitle "Test Model"\n addonVersion "2.5"\n addonauthor "Alice"\n addonTagline "A test tagline"\n addonDescription "Replaces a rifle model and adds sound effects."\n}\n'
        self.vpk_path = self.folder / "3000000001.vpk"
        build_vpk(self.vpk_path, {"addoninfo.txt": self.info, "addonimage.jpg": b"embedded-preview", "models/v_models/v_rifle.mdl": b"model", "materials/models/rifle/a.vmt": b"mat1", "materials/models/rifle/b.vmt": b"mat2", "sound/weapons/rifle/fire.wav": b"sound", "scripts/weapon_rifle.txt": b"script", "particles/test.pcf": b"particles"})
        self.jpg_path = self.folder / "3000000001.jpg"
        self.jpg_path.write_bytes(b"\xff\xd8\xff\xe0fake-jpg")
        vdata, jdata = self.vpk_path.read_bytes(), self.jpg_path.read_bytes()
        catalog = {"schema": 2, "app_id": "l4d2-mod-manager", "generated_at": "test", "addons_root": str(self.addons), "library_root": str(self.library),
                   "inbox_path": str(self.root / "inbox"), "base_key": "通用", "schemes": [{"key": "通用", "folder": "通用模组", "description": "test", "mod_count": 1,
                   "vpk_bytes": len(vdata), "mods": [{"id": "3000000001", "title": "测试模组：AK", "vpk_filename": self.vpk_path.name, "jpg_filename": self.jpg_path.name,
                   "files": [{"filename": self.vpk_path.name, "kind": "vpk", "size": len(vdata), "sha256": sha(vdata)}, {"filename": self.jpg_path.name, "kind": "thumbnail", "size": len(jdata), "sha256": sha(jdata)}],
                   "slots": ["weapon:ak47", "character:zoey"]}]}]}
        self.catalog_path = self.root / "catalog.json"
        self.catalog_path.write_text(json.dumps(catalog, ensure_ascii=False), encoding="utf-8")
        self.core = ModManagerCore(catalog, history_path=self.root / "history.jsonl", game_running_fn=lambda: False)
        self.inspector = ModInspector(self.catalog_path)

    def tearDown(self):
        self.tmp.cleanup()

    def test_details_reads_addoninfo_resources_slots_and_thumbnail_while_in_library(self):
        data = self.inspector.details(self.core, "3000000001")
        self.assertEqual(data["title"], "测试模组：AK")
        self.assertTrue(data["addoninfo"]["found"])
        self.assertEqual((data["addoninfo"]["author"], data["addoninfo"]["version"], data["addoninfo"]["tagline"]), ("Alice", "2.5", "A test tagline"))
        self.assertIn("Replaces a rifle model", data["addoninfo"]["description"])
        counts = {r["key"]: r["count"] for r in data["resources"]}
        self.assertEqual(counts["models"], 1)
        self.assertEqual(counts["materials"], 2)
        self.assertEqual(counts["sound"], 1)
        self.assertEqual(counts["scripts"], 1)
        self.assertEqual(counts["particles"], 1)
        self.assertNotIn("addoninfo.txt", counts)
        self.assertEqual(data["entry_count"], 8)
        self.assertEqual([s["label"] for s in data["slots"]], ["武器替换槽位：ak47", "幸存者角色模型：Zoey"])
        self.assertTrue(data["thumbnail_available"])
        self.assertFalse(data["active"])
        self.assertEqual(Path(data["files"][0]["path"]), self.vpk_path.resolve())
        self.assertEqual(self.inspector.thumbnail(self.core, "3000000001"), self.jpg_path)

    def test_active_mod_thumbnail_and_missing_addoninfo_fallbacks(self):
        os.replace(self.vpk_path, self.addons / self.vpk_path.name)
        os.replace(self.jpg_path, self.addons / self.jpg_path.name)
        self.core.scan()
        active = self.inspector.details(self.core, "3000000001")
        self.assertTrue(active["active"])
        self.assertTrue(active["thumbnail_available"])
        self.assertEqual(self.inspector.thumbnail(self.core, "3000000001"), self.addons / self.jpg_path.name)
        self.assertEqual(Path(active["files"][0]["path"]), (self.addons / self.vpk_path.name).resolve())
        parsed = parse_addoninfo('"AddonInfo"\n{\n addonDescription "line1\\nline2"\n}'.encode("gb18030"), "fallback")
        self.assertTrue(parsed["found"])
        self.assertIn("line2", parsed["description"])
        self.assertEqual(slot_label("infected:witch"), "特殊感染者模型：witch")
        self.assertFalse(parse_addoninfo(None, "fallback")["found"])
        # A VPK without addoninfo still yields a resource summary, never invented description.
        noinfo = self.folder / "3000000002.vpk"
        build_vpk(noinfo, {"sound/test.wav": b"abc"})
        self.vpk_path.unlink(missing_ok=True)
        self.jpg_path.unlink(missing_ok=True)
        (self.addons / "3000000001.vpk").unlink(missing_ok=True)
        (self.addons / "3000000001.jpg").unlink(missing_ok=True)
        self.vpk_path, self.jpg_path = noinfo, self.folder / "3000000002.jpg"
        vdata = noinfo.read_bytes(); self.jpg_path.write_bytes(b"jpg")
        cat = json.loads(self.catalog_path.read_text(encoding="utf-8")); mod = cat["schemes"][0]["mods"][0]; mod["vpk_filename"] = noinfo.name; mod["jpg_filename"] = self.jpg_path.name
        mod["files"] = [{"filename": noinfo.name, "kind": "vpk", "size": len(vdata), "sha256": sha(vdata)}, {"filename": self.jpg_path.name, "kind": "thumbnail", "size": 3, "sha256": sha(b"jpg")}]; mod["slots"] = []
        self.catalog_path.write_text(json.dumps(cat), encoding="utf-8"); self.core = ModManagerCore(cat, history_path=self.root / "history.jsonl", game_running_fn=lambda: False)
        plain = self.inspector.details(self.core, "3000000001")
        self.assertFalse(plain["addoninfo"]["found"])
        self.assertEqual(plain["addoninfo"]["description"], "")
        self.assertEqual([(r["key"], r["count"]) for r in plain["resources"]], [("sound", 1)])
        self.assertEqual(plain["slots"], [])

    def test_embedded_addonimage_is_extracted_when_no_separate_jpg_exists(self):
        image = b"\xff\xd8\xff\xe0embedded-preview"
        build_vpk(self.vpk_path, {"addoninfo.txt": self.info, "addonimage.jpg": image, "models/a.mdl": b"model"})
        self.jpg_path.unlink()
        vdata = self.vpk_path.read_bytes()
        cat = json.loads(self.catalog_path.read_text(encoding="utf-8"))
        mod = cat["schemes"][0]["mods"][0]
        mod["jpg_filename"] = None
        mod["files"] = [{"filename": self.vpk_path.name, "kind": "vpk", "size": len(vdata), "sha256": sha(vdata)}]
        cat["schemes"][0]["vpk_bytes"] = len(vdata)
        self.catalog_path.write_text(json.dumps(cat, ensure_ascii=False), encoding="utf-8")
        core = ModManagerCore(cat, history_path=self.root / "history.jsonl", game_running_fn=lambda: False)
        inspector = ModInspector(self.catalog_path)
        thumb = inspector.thumbnail(core, "3000000001")
        self.assertIsNotNone(thumb)
        self.assertEqual(thumb.parent, self.root / "thumbnail_cache")
        self.assertEqual(thumb.read_bytes(), image)
        self.assertEqual(inspector.thumbnail(core, "3000000001"), thumb)
        self.assertTrue(inspector.details(core, "3000000001")["thumbnail_available"])
        # A non-JPEG payload inside the VPK must never be served as a thumbnail.
        build_vpk(self.vpk_path, {"addonimage.jpg": b"not-a-jpeg"})
        vdata = self.vpk_path.read_bytes()
        mod["files"][0].update({"size": len(vdata), "sha256": sha(vdata)})
        cat["schemes"][0]["vpk_bytes"] = len(vdata)
        self.catalog_path.write_text(json.dumps(cat, ensure_ascii=False), encoding="utf-8")
        core = ModManagerCore(cat, history_path=self.root / "history.jsonl", game_running_fn=lambda: False)
        self.assertIsNone(inspector.thumbnail(core, "3000000001"))

    def test_vpk_entry_reader_returns_only_requested_entry_and_enforces_size_limit(self):
        self.assertEqual(read_vpk_entry(self.vpk_path, "addonimage.jpg"), b"embedded-preview")
        self.assertEqual(read_vpk_entry(self.vpk_path, "ADDONIMAGE.JPG"), b"embedded-preview")
        self.assertIsNone(read_vpk_entry(self.vpk_path, "missing.jpg"))
        with self.assertRaises(VpkReadError):
            read_vpk_entry(self.vpk_path, "addonimage.jpg", max_size=4)

    def test_workshop_preview_fallback_fetches_trusted_cdn_and_caches(self):
        vpk_file = self.folder / "minimalism.vpk"
        build_vpk(vpk_file, {"addoninfo.txt": b'addontitle "Minimalism"', "materials/a.vmt": b"mat"})
        self.vpk_path.unlink()
        self.jpg_path.unlink()
        vdata = vpk_file.read_bytes()
        cat = json.loads(self.catalog_path.read_text(encoding="utf-8"))
        mod = cat["schemes"][0]["mods"][0]
        mod.update({
            "id": "minimalism", "title": "Minimalism", "vpk_filename": vpk_file.name, "jpg_filename": None,
            "files": [{"filename": vpk_file.name, "kind": "vpk", "size": len(vdata), "sha256": sha(vdata)}],
            "slots": [],
        })
        cat["schemes"][0]["vpk_bytes"] = len(vdata)
        self.catalog_path.write_text(json.dumps(cat, ensure_ascii=False), encoding="utf-8")
        core = ModManagerCore(cat, history_path=self.root / "history.jsonl", game_running_fn=lambda: False)
        workshop_cache = self.root / "workshop_cache.json"
        cache_data = {"schema": 1, "items": {"3844292869": {
            "filename": "minimalism.vpk", "file_size": len(vdata),
            "preview_url": "https://images.steamusercontent.com/ugc/123/preview.gif",
        }}}
        workshop_cache.write_text(json.dumps(cache_data), encoding="utf-8")
        inspector = ModInspector(self.catalog_path, workshop_cache)
        image = b"GIF89a" + b"workshop-preview"
        self.assertEqual(image_suffix(image), ".gif")
        self.assertEqual(image_suffix(b"RIFF\x00\x00\x00\x00WEBP"), ".webp")
        self.assertEqual(image_suffix(b"\xff\xd8\xff\xe0"), ".jpg")
        self.assertEqual(image_suffix(b"\x89PNG\r\n\x1a\n"), ".png")

        class FakeResponse:
            def __init__(self, data):
                self.data = data
                self.pos = 0

            def read(self, limit=-1):
                if limit < 0:
                    limit = len(self.data) - self.pos
                chunk = self.data[self.pos:self.pos + limit]
                self.pos += len(chunk)
                return chunk

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        calls = []

        def fake_urlopen(request, timeout=0):
            calls.append((request.full_url, timeout))
            return FakeResponse(image)

        self.assertEqual(inspector.preview_url(core, "minimalism"),
                         "https://images.steamusercontent.com/ugc/123/preview.gif")
        with mock.patch("image_sources.urlopen") as forbidden:
            self.assertIsNone(inspector.thumbnail(core, "minimalism", fetch_remote=False))
            forbidden.assert_not_called()
        with mock.patch("image_sources.urlopen", side_effect=fake_urlopen):
            thumb = inspector.thumbnail(core, "minimalism")
            self.assertEqual(inspector.thumbnail(core, "minimalism"), thumb)
        self.assertIsNotNone(thumb)
        self.assertEqual(thumb.parent, self.root / "thumbnail_cache")
        self.assertEqual(thumb.suffix, ".gif")
        self.assertEqual(thumb.read_bytes(), image)
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][0], "https://cdn.steamusercontent.com/ugc/123/preview.gif")
        self.assertEqual(calls[0][1], 6)
        self.assertTrue(inspector.details(core, "minimalism")["thumbnail_available"])
        # A preview URL outside the trusted Steam hosts must never be fetched.
        cache_data["items"]["3844292869"]["preview_url"] = "http://evil.example/preview.jpg"
        workshop_cache.write_text(json.dumps(cache_data), encoding="utf-8")
        fresh = ModInspector(self.catalog_path, workshop_cache)
        with mock.patch("image_sources.urlopen") as forbidden:
            self.assertIsNone(fresh.thumbnail(core, "minimalism"))
            forbidden.assert_not_called()


if __name__ == "__main__":
    unittest.main(verbosity=2)
