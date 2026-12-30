"""Configurable incoming-mod storage and read-only local VPK discovery.

The configured incoming directory is the staging area for downloads and local
imports. The existing LibraryOrganizer then previews conflict-based assignment
into the scheme library. Original files found outside the manager are never
moved or deleted; selected VPKs are copied with hash verification.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import threading
from datetime import datetime
from pathlib import Path


README_TEXT = (
    "新下载或从本地检索导入的 L4D2 模组 .vpk 会先放在这个文件夹；同名 .jpg 缩略图可一起放入。\n"
    "然后打开模组管理器，点击右上角“自动整理 / 导入”，先预览、再确认应用。\n"
    "压缩包请先解压；ZIP/RAR/7z 本身不会被导入。\n"
    "整理后无冲突的进入通用模组，有冲突的自动分配到兼容方案或新的自动方案。\n"
)


class StorageError(Exception):
    def __init__(self, message: str, code: str = "STORAGE_ERROR"):
        super().__init__(message)
        self.message = message
        self.code = code


def _norm(path: Path | str) -> str:
    return os.path.normcase(os.path.normpath(str(path)))


def _under(path: Path, root: Path) -> bool:
    a, b = _norm(path), _norm(root)
    try:
        return os.path.commonpath([a, b]) == b
    except ValueError:
        return False


def _atomic_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + ".tmp")
    temp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(temp, path)


def _expand_directory(raw: str) -> Path:
    value = str(raw or "").strip().strip('"').strip("'")
    if not value:
        raise StorageError("目录不能为空。", "BAD_PATH")
    expanded = os.path.expandvars(os.path.expanduser(value))
    path = Path(expanded)
    if not path.is_absolute():
        raise StorageError(f"请填写绝对路径：{value}", "BAD_PATH")
    return path.resolve(strict=False)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


class StorageSettings:
    def __init__(self, manager_dir: Path | str, catalog_path: Path | str, settings_path: Path | str | None = None):
        self.manager_dir = Path(manager_dir).resolve()
        self.catalog_path = Path(catalog_path).resolve()
        self.settings_path = Path(settings_path).resolve() if settings_path else self.manager_dir / "storage_settings.json"
        self.lock = threading.RLock()
        self.stored = {"schema": 1, "local_search_dirs": None, "original_inbox_path": None,
                       "download_concurrency": 2, "auto_organize": True}
        try:
            loaded = json.loads(self.settings_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict) and loaded.get("schema") == 1:
                self.stored.update(loaded)
        except (OSError, ValueError):
            pass

    def _catalog(self) -> dict:
        return json.loads(self.catalog_path.read_text(encoding="utf-8"))

    def _default_search_dirs(self) -> list[str]:
        downloads = Path.home() / "Downloads"
        return [str(downloads)] if downloads.is_dir() else []

    @staticmethod
    def _normalize_download_concurrency(value) -> int:
        try:
            number = int(value)
        except (TypeError, ValueError):
            raise StorageError("同时下载数量只能是 1 到 4 之间的整数。", "BAD_CONCURRENCY") from None
        if not 1 <= number <= 4:
            raise StorageError("同时下载数量只能是 1 到 4 之间的整数。", "BAD_CONCURRENCY")
        return number

    def get(self) -> dict:
        with self.lock:
            catalog = self._catalog()
            dirs = self.stored.get("local_search_dirs")
            if dirs is None:
                dirs = self._default_search_dirs()
            try:
                concurrency = self._normalize_download_concurrency(self.stored.get("download_concurrency", 2))
            except StorageError:
                concurrency = 2
            auto_organize = self.stored.get("auto_organize", True)
            if not isinstance(auto_organize, bool):
                auto_organize = True
            return {
                "ok": True, "schema": 1,
                "inbox_path": str(catalog.get("inbox_path", "")),
                "library_root": str(catalog.get("library_root", "")),
                "addons_root": str(catalog.get("addons_root", "")),
                "original_inbox_path": str(self.stored.get("original_inbox_path") or catalog.get("inbox_path", "")),
                "local_search_dirs": list(dirs),
                "default_search_hint": str(Path.home() / "Downloads"),
                "download_concurrency": concurrency,
                "auto_organize": auto_organize,
            }

    def set_download_concurrency(self, value) -> dict:
        number = self._normalize_download_concurrency(value)
        with self.lock:
            self.stored["download_concurrency"] = number
            try:
                _atomic_json(self.settings_path, self.stored)
            except OSError as exc:
                raise StorageError(f"无法保存下载设置：{exc}", "SETTINGS_SAVE_FAILED") from exc
            return self.get()

    def set_auto_organize(self, enabled: bool) -> dict:
        if not isinstance(enabled, bool):
            raise StorageError("自动整理开关必须是布尔值。", "BAD_REQUEST")
        with self.lock:
            self.stored["schema"] = 1
            self.stored["auto_organize"] = enabled
            try:
                _atomic_json(self.settings_path, self.stored)
            except OSError as exc:
                raise StorageError(f"无法保存自动整理设置：{exc}", "SETTINGS_SAVE_FAILED") from exc
            return self.get()

    def _validate_inbox(self, raw: str, catalog: dict) -> Path:
        path = _expand_directory(raw)
        managed = [Path(catalog["addons_root"]), Path(catalog["library_root"]), self.manager_dir]
        for root in managed:
            if _under(path, root) or _under(root, path):
                raise StorageError("下载/收件目录不能是游戏 addons、方案库或管理器目录，也不能包含这些目录。请选择独立文件夹。", "INBOX_OVERLAP")
        return path

    def _validate_search_dirs(self, raw_dirs) -> list[str]:
        if isinstance(raw_dirs, str):
            raw_dirs = raw_dirs.splitlines()
        if not isinstance(raw_dirs, list):
            raise StorageError("检索目录格式不正确。", "BAD_PATH")
        if len(raw_dirs) > 20:
            raise StorageError("最多设置20个本地检索目录。", "TOO_MANY_DIRS")
        result, seen = [], set()
        for raw in raw_dirs:
            if not str(raw or "").strip():
                continue
            path = _expand_directory(str(raw))
            if not path.exists() or not path.is_dir():
                raise StorageError(f"本地检索目录不存在或不可读取：{path}", "SEARCH_DIR_MISSING")
            key = _norm(path)
            if key not in seen:
                seen.add(key)
                result.append(str(path))
        return result

    def save(self, inbox_path: str | None = None, search_dirs: list[str] | str | None = None) -> dict:
        with self.lock:
            catalog = self._catalog()
            old_inbox = Path(catalog.get("inbox_path", ""))
            new_inbox = old_inbox
            inbox_changed = False
            if inbox_path is not None:
                new_inbox = self._validate_inbox(inbox_path, catalog)
                inbox_changed = _norm(new_inbox) != _norm(old_inbox)
            new_dirs = self._validate_search_dirs(search_dirs) if search_dirs is not None else list(self.stored.get("local_search_dirs") if self.stored.get("local_search_dirs") is not None else self._default_search_dirs())
            if inbox_changed and old_inbox.is_dir():
                pending = [p.name for p in old_inbox.iterdir() if p.name != "使用说明.txt" and not p.name.startswith(".")]
                if pending:
                    raise StorageError(f"原下载/收件目录里还有 {len(pending)} 个未处理文件。请先自动整理、移走或清理它们，再切换目录，避免新目录生效后旧文件被遗忘。", "INBOX_NOT_EMPTY")
            if inbox_changed:
                try:
                    new_inbox.mkdir(parents=True, exist_ok=True)
                except OSError as exc:
                    raise StorageError(f"无法创建下载/收件目录：{exc}", "INBOX_CREATE_FAILED") from exc
                if not new_inbox.is_dir():
                    raise StorageError("下载/收件路径不是文件夹。", "BAD_PATH")
                readme = new_inbox / "使用说明.txt"
                if not readme.exists():
                    readme.write_text(README_TEXT, encoding="utf-8-sig")
                catalog["inbox_path"] = str(new_inbox)
                if not self.stored.get("original_inbox_path"):
                    self.stored["original_inbox_path"] = str(old_inbox)
                _atomic_json(self.catalog_path, catalog)
            self.stored["schema"] = 1
            self.stored["local_search_dirs"] = new_dirs
            if not self.stored.get("original_inbox_path"):
                self.stored["original_inbox_path"] = str(catalog.get("inbox_path", old_inbox))
            try:
                _atomic_json(self.settings_path, self.stored)
            except OSError as exc:
                raise StorageError(f"无法保存存储设置：{exc}", "SETTINGS_SAVE_FAILED") from exc
            return self.get()


class LocalModFinder:
    def __init__(self, settings: StorageSettings, catalog_path: Path | str, manager_dir: Path | str):
        self.settings = settings
        self.catalog_path = Path(catalog_path).resolve()
        self.manager_dir = Path(manager_dir).resolve()

    def _context(self):
        info = self.settings.get()
        catalog = json.loads(self.catalog_path.read_text(encoding="utf-8"))
        excluded = [Path(catalog["library_root"]), Path(catalog["addons_root"]), Path(info["inbox_path"]), self.manager_dir, self.catalog_path.parent / "L4D2模组方案库"]
        return info, catalog, excluded

    def scan(self) -> dict:
        info, catalog, excluded = self._context()
        roots = [_expand_directory(x) for x in info["local_search_dirs"]]
        items, errors, skipped_dirs = [], [], []
        scanned_files = 0
        seen_vpk = set()
        truncated = False
        skip_names = {".git", ".svn", "node_modules", "__pycache__", "$recycle.bin", "system volume information", "windowsapps", "winsxs"}
        max_items = 200
        for root in roots:
            if any(_under(root, ex) for ex in excluded):
                skipped_dirs.append({"path": str(root), "reason": "这是管理器方案库、收件目录或游戏 addons，已经由管理器管理"})
                continue
            if not root.exists() or not root.is_dir():
                errors.append(f"检索目录不存在或不可读取：{root}")
                continue
            try:
                for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
                    current = Path(dirpath)
                    kept = []
                    for name in dirnames:
                        child = current / name
                        if name.lower() in skip_names or any(_under(child, ex) for ex in excluded):
                            continue
                        kept.append(name)
                    dirnames[:] = kept
                    for name in filenames:
                        if not name.lower().endswith(".vpk"):
                            continue
                        path = current / name
                        key = _norm(path)
                        if key in seen_vpk:
                            continue
                        seen_vpk.add(key)
                        scanned_files += 1
                        try:
                            stat = path.stat()
                        except OSError:
                            continue
                        if len(items) >= max_items:
                            truncated = True
                            break
                        items.append({"path": str(path), "name": name, "directory": str(current),
                                      "size": stat.st_size, "modified": datetime.fromtimestamp(stat.st_mtime).isoformat(timespec="seconds")})
                    if truncated:
                        break
            except OSError as exc:
                errors.append(f"{root}: {exc}")
            if truncated:
                break
        return {"ok": True, "roots": info["local_search_dirs"], "items": items, "count": len(items),
                "scanned_vpk": scanned_files, "truncated": truncated, "max_items": max_items,
                "excluded_dirs": skipped_dirs, "errors": errors, "inbox_path": info["inbox_path"]}

    def import_files(self, paths: list[str]) -> dict:
        info, catalog, excluded = self._context()
        roots = [_expand_directory(x) for x in info["local_search_dirs"]]
        inbox = Path(info["inbox_path"])
        inbox.mkdir(parents=True, exist_ok=True)
        managed_hashes = {str(f.get("sha256")) for scheme in catalog.get("schemes", []) for mod in scheme.get("mods", []) for f in mod.get("files", []) if f.get("kind") == "vpk" and f.get("sha256")}
        inbox_hashes = {}
        try:
            for path in inbox.glob("*.vpk"):
                if path.is_file():
                    inbox_hashes[_sha256(path)] = path.name
        except OSError:
            pass
        imported, skipped, errors, seen = [], [], [], set()
        for raw in list(dict.fromkeys(str(p) for p in (paths or []) if isinstance(p, str)))[:100]:
            try:
                source = Path(raw).resolve(strict=True)
                key = _norm(source)
                if key in seen:
                    continue
                seen.add(key)
                if source.suffix.lower() != ".vpk" or not source.is_file():
                    skipped.append({"path": raw, "reason": "不是可读取的 .vpk 文件"})
                    continue
                if not any(_under(source, root) for root in roots) or any(_under(source, ex) for ex in excluded):
                    skipped.append({"path": raw, "reason": "不在已设置的本地检索目录内，或属于受管理目录"})
                    continue
                digest = _sha256(source)
                if digest in managed_hashes:
                    skipped.append({"path": raw, "reason": "方案库中已有内容完全相同的 VPK，无需重复导入"})
                    continue
                if digest in inbox_hashes:
                    skipped.append({"path": raw, "reason": f"收件目录里已经有相同内容：{inbox_hashes[digest]}"})
                    continue
                target = inbox / source.name
                if target.exists():
                    counter = 1
                    while True:
                        candidate = inbox / f"{source.stem} ({counter}){source.suffix}"
                        if not candidate.exists():
                            target = candidate
                            break
                        counter += 1
                temp = target.with_name(target.name + ".importing")
                try:
                    shutil.copy2(source, temp)
                    if _sha256(temp) != digest:
                        raise OSError("复制后的 SHA-256 校验不一致")
                    os.replace(temp, target)
                finally:
                    if temp.exists():
                        try:
                            temp.unlink()
                        except OSError:
                            pass
                inbox_hashes[digest] = target.name
                jpg_status = ""
                thumb = source.with_suffix(".jpg")
                if thumb.is_file():
                    thumb_target = target.with_suffix(".jpg")
                    if not thumb_target.exists():
                        try:
                            shutil.copy2(thumb, thumb_target)
                            jpg_status = "已复制同名缩略图"
                        except OSError:
                            jpg_status = "缩略图复制失败，VPK 已复制"
                    else:
                        jpg_status = "收件目录已有同名缩略图，未覆盖"
                imported.append({"source": str(source), "path": str(target), "name": target.name,
                                 "size": target.stat().st_size, "sha256": digest, "thumbnail": jpg_status})
            except (OSError, ValueError) as exc:
                errors.append({"path": raw, "error": str(exc)})
        return {"ok": True, "imported": imported, "imported_count": len(imported), "skipped": skipped, "errors": errors,
                "inbox_path": str(inbox)}
