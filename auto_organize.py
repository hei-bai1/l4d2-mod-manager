#!/usr/bin/env python3
"""Automatic conflict analysis, scheme assignment, and new-mod inbox importer.

Rules
-----
* A mod that conflicts with nothing goes to 通用模组 (the always-on base).
* A conflicting mod must be in exactly one alternative scheme.
* Existing valid alternative assignments are preserved; newly conflicting or
  newly imported mods go to the lightest compatible scheme, or a new scheme.
* Every actual move is verified by SHA-256 and rolled back on failure.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import string
import sys
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path, PurePosixPath

from vpk_reader import VpkReadError, addon_title, read_vpk

HERE = Path(__file__).resolve().parent
CATALOG_PATH = HERE / "catalog.json"
CACHE_PATH = HERE / "analysis_cache.json"
INBOX = HERE.parent / "L4D2新模组待导入"

BASE_KEY = "通用"
BASE_FOLDER = "通用模组"
BASE_DESCRIPTION = "自动收拢的通用底座：与当前模组库中任何模组都不冲突的模组。启用任意主题方案时会自动随同启用。"
NEW_SCHEME_DESCRIPTION = "自动生成的互不冲突方案：仅包含与已有方案有冲突、需要轮换选择的模组。"

CHARACTER_MODEL = {
    "survivor_teenangst": "zoey", "survivor_teenangst_light": "zoey",
    "survivor_producer": "rochelle", "survivor_mechanic": "ellis",
    "survivor_coach": "coach", "survivor_manager": "louis",
    "survivor_gambler": "nick", "survivor_namvet": "bill", "survivor_biker": "francis",
}

GUN_MODEL = {
    "autoshotgun": "autoshotgun", "shotgun_spas": "combat_shotgun", "shotgun_spas1": "combat_shotgun",
    "huntingrifle": "hunting_rifle", "sniper_military": "military_sniper", "sniper_scout": "scout",
    "sniper_awp": "awp", "snip_awp": "awp", "rifle_ak47": "ak47", "rifle_desert": "desert_rifle",
    "rifle_sg552": "sg552", "rifle": "m16", "m60": "m60", "smg": "smg_uzi",
    "silenced_smg": "silenced_smg", "smg_silenced": "silenced_smg", "pistola": "pistol",
    "pistola1": "pistol", "dual_pistola": "pistol", "dual_pistola1": "pistol",
    "desert_eagle": "magnum", "pumpshotgun": "pump_shotgun", "shotgun": "pump_shotgun",
    "shotgun_chrome": "chrome_shotgun", "grenade_launcher": "grenade_launcher",
}

MELEE_MODEL = {
    "katana": "katana", "machete": "machete", "crowbar": "crowbar", "crowbar1": "crowbar",
    "fireaxe": "fireaxe", "golfclub": "golfclub", "bat": "baseball_bat", "tonfa": "tonfa",
    "pitchfork": "pitchfork", "shovel": "shovel", "shovel_a": "shovel", "knife_t": "knife",
    "electric_guitar": "electric_guitar", "frying_pan": "frying_pan", "cricket_bat": "cricket_bat",
    "chainsaw": "chainsaw",
}

TITLE_HINTS = [
    ("silenced_smg", [r"\bmac[- ]?10\b", r"消音冲锋枪"]),
    ("smg_uzi", [r"\buzi\b"]),
    ("military_sniper", [r"military\s*sniper", r"军用狙击", r"军狙"]),
    ("hunting_rifle", [r"hunting\s*rifle", r"\b猎枪\b"]),
    ("autoshotgun", [r"auto\s*shotgun", r"自动霰弹", r"自动散弹"]),
    ("combat_shotgun", [r"combat\s*shotgun", r"战斗霰弹", r"战斗散弹", r"\bspas\b"]),
    ("pump_shotgun", [r"pump\s*shotgun", r"泵动霰弹", r"泵动散弹", r"木喷"]),
    ("ak47", [r"\bak[- ]?47\b"]),
    ("awp", [r"\bawp\b"]),
    ("m60", [r"\bm60\b"]),
    ("m16", [r"\bm16a?[24]?\b", r"\bm4a1?\b"]),
    ("magnum", [r"\bmagnum\b", r"马格南"]),
    ("golfclub", [r"golf\s*club", r"高尔夫"]),
    ("katana", [r"\bkatana\b", r"武士刀"]),
    ("machete", [r"\bmachete\b", r"砍刀"]),
    ("crowbar", [r"\bcrowbar\b", r"撬棍"]),
    ("fireaxe", [r"fire\s*axe", r"消防斧"]),
    ("baseball_bat", [r"baseball\s*bat", r"棒球棍"]),
    ("tonfa", [r"\btonfa\b", r"警棍"]),
    ("pitchfork", [r"pitchfork", r"草叉"]),
    ("shovel", [r"\bshovel\b", r"铲子"]),
    ("knife", [r"\bknife\b", r"小刀", r"匕首"]),
]


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while chunk := f.read(8 * 1024 * 1024):
            h.update(chunk)
    return h.hexdigest()


def atomic_json(path: Path, obj: object, ascii_only: bool = False) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=ascii_only, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def infer_slots(entries: dict, title: str) -> set[str]:
    paths = entries.keys()
    # Map/campaign packages often bundle gameplay scripts for many weapons. They
    # are not a replacement for every weapon they mention; only explicit shared
    # paths should make them conflict.
    if any(p.startswith("maps/") and p.endswith(".bsp") for p in paths):
        return set()
    slots: set[str] = set()
    for p in paths:
        if p.startswith("scripts/melee/") and p.endswith(".txt"):
            stem = PurePosixPath(p).stem
            if stem in MELEE_MODEL and stem not in {"knife_t"}:
                slots.add("weapon:" + MELEE_MODEL[stem])
        if p.startswith("models/survivors/survivor_") and p.endswith(".mdl"):
            stem = PurePosixPath(p).stem
            if stem in CHARACTER_MODEL:
                slots.add("character:" + CHARACTER_MODEL[stem])
        if p.startswith("models/infected/") and p.endswith(".mdl"):
            parts = p.split("/")
            if len(parts) >= 4 and parts[2] in {"smoker", "boomer", "hunter", "spitter", "jockey", "charger", "tank", "witch"}:
                slots.add("infected:" + parts[2])
        if p.endswith(".mdl") and p.startswith("models/v_models/"):
            stem = PurePosixPath(p).stem
            short = stem[2:] if stem.startswith("v_") else stem
            if short == "knife_t":
                slots.add("weapon:knife")
            if short in GUN_MODEL:
                slots.add("weapon:" + GUN_MODEL[short])
        if p.endswith(".mdl") and p.startswith("models/weapons/melee/"):
            stem = PurePosixPath(p).stem
            short = re.sub(r"^[vw]_", "", stem)
            if short in MELEE_MODEL:
                slots.add("weapon:" + MELEE_MODEL[short])
        # Some skin-only mods have materials without models.
        if "models/v_models/weapons/shotgun/v_shotgun_wood" in p:
            slots.add("weapon:pump_shotgun")
    if not slots:
        t = title.lower()
        for slot, patterns in TITLE_HINTS:
            if any(re.search(pattern, t, re.I) for pattern in patterns):
                slots.add("weapon:" + slot)
        for word, survivor in {"zoey": "zoey", "roc belle": "rochelle", "rochelle": "rochelle", "ellis": "ellis", "coach": "coach", "louis": "louis", "nick": "nick", "bill": "bill", "francis": "francis"}.items():
            if re.search(rf"\b(?:replace(?:s|ment)?(?:\s+for)?\s+|替换\s*){word}\b", t):
                slots.add("character:" + survivor)
    return slots


class LibraryOrganizer:
    def __init__(self, catalog_path: Path = CATALOG_PATH, inbox: Path | None = None, cache_path: Path = CACHE_PATH, history_path: Path | None = None):
        self.catalog_path = Path(catalog_path)
        self.catalog = json.loads(self.catalog_path.read_text(encoding="utf-8"))
        self.library = Path(self.catalog["library_root"])
        self.addons = Path(self.catalog["addons_root"])
        # The incoming/download directory is configurable and persisted in the
        # catalog. Explicit inbox is still supported for tests and callers.
        self.inbox = Path(inbox) if inbox is not None else Path(self.catalog.get("inbox_path") or INBOX)
        self.cache_path = Path(cache_path)
        self.history_path = Path(history_path) if history_path is not None else HERE / "history.jsonl"
        if self.cache_path.exists():
            loaded = json.loads(self.cache_path.read_text(encoding="utf-8"))
            self.cache = loaded.get("vpk", {})
        else:
            self.cache = {}
        self.cache_dirty = False

    def ensure_inbox(self) -> None:
        self.inbox.mkdir(parents=True, exist_ok=True)
        readme = self.inbox / "使用说明.txt"
        if not readme.exists():
            readme.write_text(
                "把新下载的 L4D2 模组 .vpk 放进这个文件夹；同名 .jpg 缩略图可一起放入。\n"
                "然后打开模组管理器，点击右上角“自动整理”，先预览、再确认应用。\n"
                "压缩包请先解压；ZIP/RAR/7z 本身不会被导入。\n"
                "整理后无冲突的自动进入通用模组，有冲突的自动分配到合适方案；不需要手工建文件夹。\n",
                encoding="utf-8-sig",
            )

    def _analyze(self, path: Path, known_sha: str | None = None) -> tuple[str, dict]:
        digest = known_sha or sha256_file(path)
        if digest in self.cache and "entries" in self.cache[digest]:
            return digest, self.cache[digest]
        parsed = read_vpk(path)
        title = addon_title(parsed.pop("addoninfo_raw"), path.stem)
        parsed["title"] = title
        self.cache[digest] = parsed
        self.cache_dirty = True
        return digest, parsed

    def save_cache(self) -> None:
        if self.cache_dirty:
            atomic_json(self.cache_path, {"schema": 1, "vpk": self.cache}, ascii_only=True)
            self.cache_dirty = False

    def _existing_records(self) -> list[dict]:
        rows = []
        for scheme in self.catalog["schemes"]:
            for m in scheme["mods"]:
                files = m["files"]
                vpk_meta = next(f for f in files if f["kind"] == "vpk")
                rows.append({
                    "id": m["id"], "title": m["title"], "current_key": scheme["key"],
                    "vpk_filename": m["vpk_filename"], "jpg_filename": m.get("jpg_filename"),
                    "files": files, "vpk_sha256": vpk_meta["sha256"], "is_new": False,
                    "sources": {f["filename"]: self.library / scheme["folder"] / f["filename"] for f in files},
                })
        return rows

    def _new_records(self, existing: list[dict], notes: dict) -> list[dict]:
        self.ensure_inbox()
        existing_shas = {r["vpk_sha256"] for r in existing}
        used_stems = {r["id"] for r in existing}
        used_names = {f["filename"].lower() for r in existing for f in r["files"]}
        rows = []
        entries = sorted(self.inbox.iterdir(), key=lambda p: p.name.lower())
        for p in entries:
            if not p.is_file() or p.name == "使用说明.txt":
                continue
            ext = p.suffix.lower()
            if ext not in {".vpk", ".jpg", ".jpeg"}:
                notes["unsupported"].append(p.name)
        for p in entries:
            if not p.is_file() or p.suffix.lower() != ".vpk":
                continue
            try:
                digest, data = self._analyze(p)
            except VpkReadError as exc:
                notes["invalid"].append({"filename": p.name, "error": str(exc)})
                continue
            if digest in existing_shas:
                notes["duplicates"].append({"filename": p.name, "reason": "内容哈希与方案库中已有 VPK 完全相同"})
                continue
            existing_shas.add(digest)
            stem = p.stem
            ident = stem
            if ident in used_stems:
                ident = f"{stem}_{digest[:6]}"
                n = 2
                while ident in used_stems:
                    ident = f"{stem}_{digest[:6]}_{n}"
                    n += 1
            used_stems.add(ident)
            stem_matches = {f"{stem}.jpg", f"{stem}.jpeg"}
            jpg_source = next((q for q in entries if q.is_file() and q.name.lower() in stem_matches), None)
            vpk_name = f"{ident}.vpk"
            jpg_name = f"{ident}.jpg" if jpg_source else None
            if vpk_name.lower() in used_names or (jpg_name and jpg_name.lower() in used_names):
                ident = f"{stem}_{digest[:8]}"
                vpk_name, jpg_name = f"{ident}.vpk", (f"{ident}.jpg" if jpg_source else None)
            title = data.get("title") or stem
            files = [{"filename": vpk_name, "kind": "vpk", "size": p.stat().st_size, "sha256": digest}]
            sources = {vpk_name: p}
            if jpg_source:
                files.append({"filename": jpg_name, "kind": "thumbnail", "size": jpg_source.stat().st_size, "sha256": sha256_file(jpg_source)})
                sources[jpg_name] = jpg_source
            used_names.update(n.lower() for n in sources)
            rows.append({"id": ident, "title": title, "current_key": None, "vpk_filename": vpk_name, "jpg_filename": jpg_name, "files": files, "vpk_sha256": digest, "is_new": True, "sources": sources})
        paired = {name for r in rows for name in (r["jpg_filename"],) if name}
        new_jpgs = {r["sources"][r["jpg_filename"]].name for r in rows if r.get("jpg_filename")}
        for p in entries:
            if p.is_file() and p.suffix.lower() in {".jpg", ".jpeg"} and p.name not in new_jpgs:
                # Only flag images not consumed by a valid new VPK.
                consumed_names = {r["jpg_filename"] for r in rows if r.get("jpg_filename")}
                if p.name not in consumed_names and p.name not in {Path(n).name for n in consumed_names}:
                    notes["orphan_jpgs"].append(p.name)
        return rows

    def build_plan(self) -> dict:
        existing = self._existing_records()
        notes = {"invalid": [], "duplicates": [], "unsupported": [], "orphan_jpgs": []}
        new_rows = self._new_records(existing, notes)
        records = existing + new_rows
        analysis = {}
        for r in records:
            try:
                _, data = self._analyze(Path(r["sources"][r["vpk_filename"]]), r["vpk_sha256"])
            except VpkReadError as exc:
                if r["is_new"]:
                    notes["invalid"].append({"filename": r["vpk_filename"], "error": str(exc)})
                    continue
                raise RuntimeError(f"已有模组无法解析：{r['title']}：{exc}") from exc
            # addoninfo/addonimage are per-add-on metadata, not shared game assets.
            entries = {p: v for p, v in data["entries"].items() if p not in {"addoninfo.txt", "addonimage.jpg"}}
            slots = infer_slots(entries, r["title"])
            r["slots"] = sorted(slots)
            analysis[r["id"]] = (entries, slots)
        records = [r for r in records if r["id"] in analysis]
        ids = [r["id"] for r in records]
        edges: dict[tuple[str, str], list[str]] = {}
        # Slot conflicts: only among non-map replacements.
        slot_owners = defaultdict(list)
        for r in records:
            for slot in r["slots"]:
                slot_owners[slot].append(r["id"])
        for slot, owners in slot_owners.items():
            for i, a in enumerate(owners):
                for b in owners[i + 1:]:
                    edges.setdefault(tuple(sorted((a, b))), []).append("同槽位：" + slot)
        # Actual path overwrite conflicts.
        for i, a in enumerate(ids):
            ea = analysis[a][0]
            for b in ids[i + 1:]:
                eb = analysis[b][0]
                common = ea.keys() & eb.keys()
                diff = [p for p in common if ea[p]["sha256"] != eb[p]["sha256"]]
                if diff:
                    edges.setdefault(tuple(sorted((a, b))), []).append(f"改写相同内部文件 {len(diff)} 个")
        deg = Counter()
        for a, b in edges:
            deg[a] += 1
            deg[b] += 1
        universal = {i for i in ids if deg[i] == 0}
        by_id = {r["id"]: r for r in records}
        scheme_folders = {s["key"]: s["folder"] for s in self.catalog["schemes"]}
        scheme_descriptions = {s["key"]: s.get("description", "") for s in self.catalog["schemes"]}
        alternative_keys = [s["key"] for s in self.catalog["schemes"] if s["key"] != BASE_KEY]
        scheme_folders[BASE_KEY] = BASE_FOLDER
        assignments: dict[str, str] = {}
        scheme_members: dict[str, list[str]] = {BASE_KEY: sorted(universal)}
        for k in alternative_keys:
            scheme_members[k] = []
        unassigned: list[str] = []
        for r in records:
            ident = r["id"]
            if ident in universal:
                assignments[ident] = BASE_KEY
            elif r["current_key"] in alternative_keys:
                assignments[ident] = r["current_key"]
                scheme_members[r["current_key"]].append(ident)
            else:
                unassigned.append(ident)
        next_scheme_ord = 0
        for ident in sorted(unassigned, key=lambda i: (-deg[i], by_id[i]["title"], i)):
            neighbors = {b if a == ident else a for a, b in edges if ident in (a, b)}
            forbidden = {assignments[n] for n in neighbors if n in assignments and assignments[n] != BASE_KEY}
            candidates = [k for k in scheme_members if k != BASE_KEY and k not in forbidden]
            if not candidates:
                while True:
                    key = string.ascii_uppercase[next_scheme_ord % 26] + ("" if next_scheme_ord < 26 else str(next_scheme_ord // 26 + 1))
                    next_scheme_ord += 1
                    if key not in scheme_members:
                        break
                scheme_members[key] = []
                scheme_folders[key] = f"方案{key}_自动方案"
                scheme_descriptions[key] = NEW_SCHEME_DESCRIPTION
                candidates = [key]
            # Balance by count first, then by bytes, preserving existing themes when tied.
            def weight(k: str) -> tuple[int, int, str]:
                ids_k = scheme_members[k]
                size_k = sum(next(f["size"] for f in by_id[i]["files"] if f["kind"] == "vpk") for i in ids_k)
                return (len(ids_k), size_k, k)
            target = min(candidates, key=weight) if any(scheme_members[k] for k in candidates) else candidates[0]
            # Existing empty initial schemes: distribute new items by name order.
            if all(not scheme_members[k] for k in candidates):
                target = candidates[0]
            assignments[ident] = target
            scheme_members[target].append(ident)
        # Drop empty alternative schemes created by migration, but keep A-E if present in catalog.
        alternative_keys = [k for k in scheme_members if k != BASE_KEY and scheme_members[k]]
        # Prepare prospective catalog and moves.
        final_folder = {BASE_KEY: BASE_FOLDER}
        for k in alternative_keys:
            final_folder[k] = scheme_folders[k]
        for ident in assignments:
            r = by_id[ident]
            r["assigned_key"] = assignments[ident]
            r["destination_folder"] = final_folder[assignments[ident]]
        moves = []
        for r in records:
            for f in r["files"]:
                src = r["sources"][f["filename"]]
                dst = self.library / r["destination_folder"] / f["filename"]
                if src != dst:
                    moves.append({"id": r["id"], "title": r["title"], "kind": f["kind"], "filename": f["filename"], "source": str(src), "destination": str(dst), "size": f["size"], "sha256": f["sha256"], "reason": "新模组导入" if r["is_new"] else ("移入通用底座" if r["assigned_key"] == BASE_KEY else "重新分配到无冲突方案"), "to_key": r["assigned_key"]})
        # Count before/after.
        before_counts = {s["key"]: s["mod_count"] for s in self.catalog["schemes"] if s["key"] != BASE_KEY}
        after_counts = {k: len(scheme_members[k]) for k in alternative_keys}
        # Compact human-readable target descriptions for new or displaced mods.
        changed_nonnew = [r for r in existing if r["id"] in assignments and r["current_key"] is not None and r["current_key"] != assignments[r["id"]]]
        new_list = []
        for r in new_rows:
            if r["id"] not in assignments:
                continue
            new_list.append({"id": r["id"], "title": r["title"], "source_filename": r["sources"][r["vpk_filename"]].name, "assigned_key": assignments[r["id"]], "assigned_folder": final_folder[assignments[r["id"]]], "slots": r["slots"], "reason": "与现有模组无冲突 → 通用模组" if assignments[r["id"]] == BASE_KEY else f"与现有模组冲突 → 自动分配到 {final_folder[assignments[r['id']]]}"})
        new_catalog = {
            "schema": 2, "app_id": "l4d2-mod-manager", "auto_generated": True,
            "generated_at": datetime.now().isoformat(timespec="seconds"),
            "addons_root": str(self.addons), "library_root": str(self.library), "inbox_path": str(self.inbox),
            "base_key": BASE_KEY,
            "schemes": [],
            "excluded": self.catalog.get("excluded", {}),
        }
        for key in [BASE_KEY, *alternative_keys]:
            members = sorted(scheme_members[key], key=lambda i: by_id[i]["title"].lower())
            mods = []
            for ident in members:
                r = by_id[ident]
                mods.append({"id": ident, "title": r["title"], "vpk_filename": r["vpk_filename"], "jpg_filename": r["jpg_filename"], "files": r["files"], "slots": r["slots"]})
            vpk_bytes = sum(next(f["size"] for f in m["files"] if f["kind"] == "vpk") for m in mods)
            desc = BASE_DESCRIPTION if key == BASE_KEY else (scheme_descriptions.get(key) or NEW_SCHEME_DESCRIPTION)
            new_catalog["schemes"].append({"key": key, "folder": final_folder[key], "description": desc, "mod_count": len(mods), "vpk_bytes": vpk_bytes, "mods": mods})
        new_catalog["organizer_stats"] = {"universal_mods": len(universal), "conflicting_mods": len(records) - len(universal), "edges": len(edges), "schemes": len(alternative_keys)}
        preview = {
            "ok": True, "dry_run": True, "new_mods": new_list, "invalid": notes["invalid"], "duplicates": notes["duplicates"], "unsupported": notes["unsupported"], "orphan_jpgs": notes["orphan_jpgs"],
            "inbox_path": str(self.inbox), "move_file_count": len(moves),
            "moved_existing_mods": [{"id": r["id"], "title": r["title"], "from": r["current_key"], "to": assignments[r["id"]], "to_folder": final_folder[assignments[r["id"]]]} for r in changed_nonnew],
            "before_counts": {"通用": self.catalog["schemes"][0]["mod_count"] if self.catalog["schemes"] and self.catalog["schemes"][0]["key"] == BASE_KEY else next((s["mod_count"] for s in self.catalog["schemes"] if s["key"] == BASE_KEY), 0), **before_counts},
            "after_counts": {k: len(scheme_members[k]) for k in [BASE_KEY, *alternative_keys]}, "after_folders": {k: final_folder[k] for k in [BASE_KEY, *alternative_keys]},
            "universal_count": len(universal), "conflict_count": len(edges), "has_changes": bool(moves or new_list or changed_nonnew),
            "notes": "一键整理会先停用当前方案，再移动文件；旧模组不会删除。",
        }
        return {"preview": preview, "new_catalog": new_catalog, "moves": moves, "before_catalog": self.catalog}

    def apply_plan(self, plan: dict) -> dict:
        moves = plan["moves"]
        # Verify all sources before touching anything.
        for m in moves:
            src = Path(m["source"])
            if not src.is_file():
                raise RuntimeError(f"源文件不存在：{src}")
            if src.stat().st_size != m["size"] or sha256_file(src) != m["sha256"]:
                raise RuntimeError(f"源文件哈希校验失败，停止整理：{src}")
            if Path(m["destination"]).exists():
                raise RuntimeError(f"目标位置已有同名文件，停止整理：{m['destination']}")
        done: list[dict] = []
        try:
            for m in moves:
                src, dst = Path(m["source"]), Path(m["destination"])
                dst.parent.mkdir(parents=True, exist_ok=True)
                os.rename(src, dst)
                done.append(m)
        except Exception:
            for m in reversed(done):
                dst, src = Path(m["destination"]), Path(m["source"])
                if dst.exists() and not src.exists():
                    src.parent.mkdir(parents=True, exist_ok=True)
                    os.rename(dst, src)
            raise
        atomic_json(self.catalog_path, plan["new_catalog"])
        self.catalog = plan["new_catalog"]
        # Remove empty scheme folders, not general and not the library itself.
        for d in sorted((p for p in self.library.iterdir() if p.is_dir()), key=lambda p: p.name, reverse=True):
            if d.name.startswith("_"):
                continue
            if not any(d.iterdir()):
                try:
                    d.rmdir()
                except OSError:
                    pass
        self._append_history(plan["preview"])
        self.save_cache()
        return {"ok": True, "message": self._message(plan["preview"]), "moved_files": len(moves), "summary": plan["preview"]}

    @staticmethod
    def _message(preview: dict) -> str:
        if not preview["move_file_count"] and not preview["new_mods"]:
            return "方案库已经是最新：没有待导入的有效新模组，也没有需要重新分配的文件。"
        parts = []
        if preview["new_mods"]:
            parts.append(f"导入 {len(preview['new_mods'])} 个新模组")
        if preview["moved_existing_mods"]:
            parts.append(f"重新分配 {len(preview['moved_existing_mods'])} 个旧模组")
        parts.append(f"通用底座现有 {preview['after_counts']['通用']} 个、冲突方案 {len(preview['after_counts'])-1} 套")
        return "自动整理完成：" + "，".join(parts) + "。"

    def _append_history(self, preview: dict) -> None:
        try:
            with self.history_path.open("a", encoding="utf-8") as f:
                f.write(json.dumps({"time": datetime.now().isoformat(timespec="seconds"), "action": "auto_organize", "message": self._message(preview), "new_mods": [m["id"] for m in preview["new_mods"]], "moved_files": preview["move_file_count"]}, ensure_ascii=False) + "\n")
        except Exception:
            pass


def main() -> int:
    ap = argparse.ArgumentParser(description="L4D2 自动整理方案：通用底座＋互斥主题方案")
    ap.add_argument("--apply", action="store_true", help="真正移动文件并更新 catalog.json（默认只预览）")
    args = ap.parse_args()
    org = LibraryOrganizer()
    plan = org.build_plan()
    p = plan["preview"]
    print("待导入目录:", p["inbox_path"])
    print("新模组:", [(x["title"], x["assigned_folder"], x["reason"]) for x in p["new_mods"]])
    print("无效:", p["invalid"], "重复:", p["duplicates"], "忽略的文件:", p["unsupported"], "无主缩略图:", p["orphan_jpgs"])
    print("前:", p["before_counts"], "后:", p["after_counts"])
    print("旧模组重新分配:", [(x["title"], x["from"], "→", x["to"]) for x in p["moved_existing_mods"]])
    print("需移动文件:", p["move_file_count"], "通用底座:", p["universal_count"], "冲突关系:", p["conflict_count"])
    if not args.apply:
        org.save_cache()
        print("PREVIEW ONLY")
        return 0
    result = org.apply_plan(plan)
    print(result["message"], "moved_files", result["moved_files"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
