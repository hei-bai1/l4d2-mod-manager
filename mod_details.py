"""Read-only local mod details: thumbnail path, addoninfo and resource summary."""

from __future__ import annotations

import json
import re
import threading
import time
from pathlib import Path

from manager_core import ManagerError
from vpk_reader import VpkReadError, addon_title, read_vpk


RESOURCE_LABELS = {
    "models": "模型", "materials": "材质 / 贴图", "sound": "音效", "scripts": "脚本",
    "maps": "地图", "particles": "粒子特效", "resource": "界面 / 本地化文本", "scenes": "场景动画",
    "missions": "任务 / 模式", "anims": "动画", "animation": "动画", "expressions": "表情",
    "chat": "聊天语音", "media": "媒体", "cfg": "配置", "soundevents": "声音事件",
}


def _decode(raw: bytes) -> str:
    for encoding in ("utf-8-sig", "gb18030"):
        try:
            text = raw.decode(encoding)
            if "\ufffd" not in text:
                return text
        except UnicodeDecodeError:
            pass
    return raw.decode("utf-8", "replace")


def parse_addoninfo(raw: bytes | None, fallback: str = "") -> dict:
    if not raw:
        return {"found": False, "title": fallback, "author": "", "version": "", "tagline": "", "description": ""}
    text = _decode(raw)
    def value(key: str) -> str:
        match = re.search(rf'(?im)^\s*{re.escape(key)}\s+(.+?)\r?$', text)
        if not match:
            return ""
        item = match.group(1).strip()
        quoted = re.match(r'^"((?:[^"\\]|\\.)*)"', item)
        if quoted:
            item = quoted.group(1)
        item = item.replace('\\"', '"').replace("\\n", "\n").replace("\\t", "\t").replace("\\\\", "\\")
        return re.sub(r"[ \t]+", " ", item).strip()
    return {"found": True, "title": value("addonTitle") or addon_title(raw, fallback),
            "author": value("addonAuthor")[:160], "version": value("addonVersion")[:80],
            "tagline": value("addonTagline")[:240], "description": value("addonDescription")[:6000],
            "steam_app_id": value("addonSteamAppID")[:20]}


def slot_label(slot: str) -> str:
    kind, _, name = str(slot).partition(":")
    names = {"zoey": "Zoey", "louis": "Louis", "francis": "Francis", "bill": "Bill", "coach": "Coach",
             "ellis": "Ellis", "nick": "Nick", "rochelle": "Rochelle"}
    if kind == "weapon":
        return "武器替换槽位：" + name.replace("_", " ")
    if kind == "character":
        return "幸存者角色模型：" + names.get(name.lower(), name)
    if kind == "infected":
        return "特殊感染者模型：" + name
    return str(slot)


class ModInspector:
    def __init__(self, catalog_path: Path | str, workshop_cache_path: Path | str | None = None):
        self.catalog_path = Path(catalog_path)
        self.workshop_cache_path = Path(workshop_cache_path) if workshop_cache_path else None
        self.lock = threading.RLock()
        self.memory: dict[str, tuple[float, dict]] = {}

    @staticmethod
    def _find(core, ident: str, with_state: bool = True) -> tuple[dict, dict, dict]:
        for scheme in core.catalog.get("schemes", []):
            for mod in scheme.get("mods", []):
                if str(mod.get("id")) == str(ident):
                    if not with_state:
                        return scheme, mod, {}
                    row = next((r for s in core.scan()["schemes"] for r in s["mods"] if str(r["id"]) == str(ident)), None)
                    if row is None:
                        raise ManagerError("当前状态中找不到这个模组，请刷新后重试。", "MOD_DETAILS_STATE")
                    return scheme, mod, row
        raise ManagerError(f"未知模组：{ident}", "UNKNOWN_MOD")

    def thumbnail(self, core, ident: str) -> Path | None:
        scheme, mod, _row = self._find(core, ident, with_state=False)
        library = Path(core.catalog["library_root"])
        candidates = []
        for entry in mod.get("files", []):
            if entry.get("kind") == "thumbnail":
                candidates.append(entry.get("filename"))
        if mod.get("jpg_filename"):
            candidates.append(mod["jpg_filename"])
        for name in dict.fromkeys(n for n in candidates if n):
            for path in (core.addons / name, library / scheme["folder"] / name):
                if path.is_file():
                    return path
        return None

    def _inspect_vpk(self, path: Path, title: str) -> dict:
        stat = path.stat()
        key = f"{path}|{stat.st_mtime_ns}|{stat.st_size}"
        with self.lock:
            cached = self.memory.get(key)
        if cached and time.time() - cached[0] < 600:
            return dict(cached[1])
        try:
            parsed = read_vpk(path)
        except (VpkReadError, OSError) as exc:
            return {"inspection_error": str(exc), "addoninfo": {"found": False, "title": title, "author": "", "version": "", "tagline": "", "description": ""},
                    "resources": [], "entry_count": 0}
        info = parse_addoninfo(parsed.get("addoninfo_raw"), title)
        counts: dict[str, int] = {}
        for name in parsed.get("entries", {}):
            if name in {"addoninfo.txt", "addonimage.jpg"}:
                continue
            top = name.split("/", 1)[0] if "/" in name else "(根目录)"
            counts[top] = counts.get(top, 0) + 1
        resources = [{"key": key, "label": RESOURCE_LABELS.get(key, key), "count": count}
                     for key, count in sorted(counts.items(), key=lambda x: (-x[1], x[0]))]
        result = {"inspection_error": "", "addoninfo": info, "resources": resources,
                  "entry_count": parsed.get("entry_count", 0)}
        with self.lock:
            self.memory[key] = (time.time(), result)
            if len(self.memory) > 120:
                for old in sorted(self.memory, key=lambda k: self.memory[k][0])[:-120]:
                    self.memory.pop(old, None)
        return dict(result)

    def details(self, core, ident: str) -> dict:
        scheme, mod, row = self._find(core, ident)
        addons = Path(core.catalog["addons_root"])
        library = Path(core.catalog["library_root"])
        actual = []
        vpk_path = None
        for entry in mod.get("files", []):
            name = entry.get("filename", "")
            candidates = [addons / name, library / scheme["folder"] / name]
            path = next((p for p in candidates if p.is_file()), None)
            actual.append({"filename": name, "kind": entry.get("kind"), "size": entry.get("size", 0),
                           "sha256": entry.get("sha256", ""), "exists": bool(path), "path": str(path) if path else ""})
            if entry.get("kind") == "vpk" and path:
                vpk_path = path
        if vpk_path:
            try:
                info = self._inspect_vpk(vpk_path, mod.get("title") or mod.get("vpk_filename"))
            except OSError as exc:
                info = {"inspection_error": str(exc), "addoninfo": {"found": False, "title": mod.get("title"), "author": "", "version": "", "tagline": "", "description": ""}, "resources": [], "entry_count": 0}
        else:
            info = {"inspection_error": "找不到 VPK 文件，无法读取 addoninfo。", "addoninfo": {"found": False, "title": mod.get("title"), "author": "", "version": "", "tagline": "", "description": ""}, "resources": [], "entry_count": 0}
        thumb = self.thumbnail(core, ident)
        workshop = None
        if self.workshop_cache_path and str(mod.get("id", "")).isdigit():
            try:
                raw = json.loads(self.workshop_cache_path.read_text(encoding="utf-8")).get("items", {}).get(str(mod["id"]))
                if isinstance(raw, dict):
                    workshop = {"tags": raw.get("tags", [])[:12], "short_description": raw.get("short_description", ""),
                                "steam_url": raw.get("steam_url") or f"https://steamcommunity.com/sharedfiles/filedetails/?id={mod['id']}"}
            except (OSError, ValueError):
                pass
        return {"ok": True, "id": str(mod["id"]), "title": mod.get("title") or mod.get("vpk_filename"),
                "scheme": scheme["key"], "folder": scheme["folder"], "active": bool(row.get("active")),
                "game_enabled": bool(row.get("game_enabled")), "game_flag": row.get("game_flag"),
                "vpk_filename": mod.get("vpk_filename"), "files": actual,
                "thumbnail_available": bool(thumb), "slots": [{"raw": s, "label": slot_label(s)} for s in mod.get("slots", [])],
                "workshop": workshop, **info}
