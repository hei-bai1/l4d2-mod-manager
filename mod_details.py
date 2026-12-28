"""Read-only local mod details: thumbnail path, addoninfo and resource summary."""

from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import time
from pathlib import Path

from image_sources import fetch_image, image_suffix, trusted_preview_url
from manager_core import ManagerError
from vpk_reader import VpkReadError, addon_title, read_vpk, read_vpk_entry


PREVIEW_FAILURE_SECONDS = 300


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
        self.thumbnail_cache_dir = self.catalog_path.parent / "thumbnail_cache"
        self._preview_items: list[dict] = []
        self._preview_cache_key: tuple[int, int] | None = None
        self._preview_failures: dict[str, float] = {}
        self._preview_inflight: set[str] = set()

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

    def thumbnail(self, core, ident: str, *, fetch_remote: bool = True) -> Path | None:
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
        embedded = self._embedded_thumbnail(core, scheme, mod)
        if embedded:
            return embedded
        url = self._preview_url_for(mod)
        if not url:
            return None
        cached = self._find_cached_image(self._cache_stem("workshop|" + url))
        if cached or not fetch_remote:
            return cached
        return self._workshop_thumbnail(mod)

    def _cache_stem(self, identity: str) -> str:
        return hashlib.sha256(identity.encode("utf-8")).hexdigest()[:32]

    def _find_cached_image(self, stem: str) -> Path | None:
        for ext in (".jpg", ".png", ".gif", ".webp"):
            path = self.thumbnail_cache_dir / (stem + ext)
            try:
                with path.open("rb") as handle:
                    head = handle.read(12)
            except OSError:
                continue
            if image_suffix(head) == ext:
                return path
        return None

    def _write_cached_image(self, stem: str, data: bytes) -> Path | None:
        ext = image_suffix(data)
        if not ext:
            return None
        cache_path = self.thumbnail_cache_dir / (stem + ext)
        temp = None
        try:
            self.thumbnail_cache_dir.mkdir(parents=True, exist_ok=True)
            temp = cache_path.with_name(f"{cache_path.name}.{threading.get_ident()}.tmp")
            temp.write_bytes(data)
            os.replace(temp, cache_path)
        except OSError:
            if temp is not None:
                try:
                    temp.unlink(missing_ok=True)
                except OSError:
                    pass
            return None
        return cache_path

    def _embedded_thumbnail(self, core, scheme, mod) -> Path | None:
        """Extract addonimage.jpg from the VPK when no separate jpg exists."""
        vpk_name = mod.get("vpk_filename")
        if not vpk_name:
            return None
        library = Path(core.catalog["library_root"])
        vpk_path = next((path for path in (core.addons / vpk_name, library / scheme["folder"] / vpk_name)
                         if path.is_file()), None)
        if vpk_path is None:
            return None
        vpk_meta = next((entry for entry in mod.get("files", []) if entry.get("kind") == "vpk"), {})
        identity = f"{mod.get('id', '')}|{vpk_meta.get('sha256', '')}|{vpk_name}"
        stem = self._cache_stem(identity)
        cached = self._find_cached_image(stem)
        if cached:
            return cached
        try:
            data = read_vpk_entry(vpk_path, "addonimage.jpg")
        except (VpkReadError, OSError):
            return None
        if not data or data[:3] != b"\xff\xd8\xff":
            return None
        return self._write_cached_image(stem, data)

    def _workshop_preview_items(self) -> list[dict]:
        """Read trusted preview URLs from the cached public Workshop metadata."""
        if not self.workshop_cache_path:
            return []
        try:
            stat = self.workshop_cache_path.stat()
        except OSError:
            return []
        key = (stat.st_mtime_ns, stat.st_size)
        with self.lock:
            if key == self._preview_cache_key:
                return self._preview_items
        items: list[dict] = []
        try:
            raw = json.loads(self.workshop_cache_path.read_text(encoding="utf-8"))
            table = raw.get("items", {}) if isinstance(raw, dict) else {}
            if isinstance(table, dict):
                for ident, entry in table.items():
                    if not isinstance(entry, dict):
                        continue
                    preview = str(entry.get("preview_url") or "").strip()
                    if not trusted_preview_url(preview):
                        continue
                    try:
                        file_size = int(entry.get("file_size") or 0)
                    except (TypeError, ValueError):
                        file_size = 0
                    items.append({
                        "id": str(ident or entry.get("id") or ""),
                        "filename": str(entry.get("filename") or "").lower(),
                        "file_size": file_size,
                        "preview_url": preview,
                    })
        except (OSError, ValueError):
            items = []
        with self.lock:
            self._preview_items = items
            self._preview_cache_key = key
        return items

    def _preview_url_for(self, mod: dict) -> str:
        ident = str(mod.get("id") or "")
        filename = str(mod.get("vpk_filename") or "").lower()
        vpk_meta = next((entry for entry in mod.get("files", []) if entry.get("kind") == "vpk"), {})
        try:
            size = int(vpk_meta.get("size") or 0)
        except (TypeError, ValueError):
            size = 0
        items = self._workshop_preview_items()
        if ident:
            for item in items:
                if item["id"] == ident:
                    return item["preview_url"]
        if filename:
            matches = [item for item in items if item["filename"] == filename]
            if size:
                exact = [item for item in matches if item["file_size"] == size]
                if exact:
                    return exact[0]["preview_url"]
            if len(matches) == 1:
                return matches[0]["preview_url"]
        return ""

    def _workshop_thumbnail(self, mod: dict, *, timeout: float = 6.0) -> Path | None:
        """Fetch and cache the public Workshop preview when no jpg is present."""
        url = self._preview_url_for(mod)
        if not url:
            return None
        stem = self._cache_stem("workshop|" + url)
        cached = self._find_cached_image(stem)
        if cached:
            return cached
        now = time.time()
        with self.lock:
            failed_at = self._preview_failures.get(url)
            if failed_at and now - failed_at < PREVIEW_FAILURE_SECONDS:
                return None
        fetched = fetch_image(url, timeout=timeout)
        if fetched is None:
            with self.lock:
                self._preview_failures[url] = now
            return None
        data, _source = fetched
        thumbnail = self._write_cached_image(stem, data)
        if thumbnail is None:
            with self.lock:
                self._preview_failures[url] = now
            return None
        with self.lock:
            self._preview_failures.pop(url, None)
        return thumbnail

    def preview_url(self, core, ident: str) -> str:
        """Return the trusted cached Workshop preview URL for a mod, if known."""
        _scheme, mod, _row = self._find(core, ident, with_state=False)
        return self._preview_url_for(mod)

    def warm_thumbnail(self, core, ident: str) -> bool:
        """Start one background cache fill for a remote preview; never block."""
        _scheme, mod, _row = self._find(core, ident, with_state=False)
        url = self._preview_url_for(mod)
        if not url:
            return False
        if self._find_cached_image(self._cache_stem("workshop|" + url)):
            return True
        now = time.time()
        with self.lock:
            failed_at = self._preview_failures.get(url)
            if failed_at and now - failed_at < PREVIEW_FAILURE_SECONDS:
                return False
            if url in self._preview_inflight:
                return True
            self._preview_inflight.add(url)

        def worker() -> None:
            try:
                self._workshop_thumbnail(mod, timeout=15)
            finally:
                with self.lock:
                    self._preview_inflight.discard(url)

        threading.Thread(target=worker, name=f"thumbnail-{ident}"[:40], daemon=True).start()
        return True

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
        thumb = self.thumbnail(core, ident, fetch_remote=False)
        remote_preview = "" if thumb else self._preview_url_for(mod)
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
                "thumbnail_available": bool(thumb or remote_preview), "slots": [{"raw": s, "label": slot_label(s)} for s in mod.get("slots", [])],
                "workshop": workshop, **info}
