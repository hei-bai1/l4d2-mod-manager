#!/usr/bin/env python3
"""Safe file-operation core for the L4D2 local mod manager.

The manager uses plain files in the scheme folders as the inactive library and
moves a complete scheme (VPK + paired thumbnails) in/out of addons root.
Everything is reversible by moving files back; no mod contents are modified.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import threading
import time
from datetime import datetime
from pathlib import Path

from game_paths import inspect_game_root


class ManagerError(Exception):
    def __init__(self, message: str, code: str = "MANAGER_ERROR", details=None):
        super().__init__(message)
        self.message = message
        self.code = code
        self.details = details


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while chunk := f.read(8 * 1024 * 1024):
            h.update(chunk)
    return h.hexdigest()


def default_game_running() -> bool:
    if os.name != "nt":
        return False
    try:
        # pythonw has no console of its own. Without CREATE_NO_WINDOW, Windows
        # allocates a visible console window for tasklist.exe on every poll,
        # causing a terminal to flash briefly in the top-left corner.
        creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        proc = subprocess.run(
            ["tasklist", "/FI", "IMAGENAME eq left4dead2.exe", "/NH"],
            capture_output=True,
            timeout=8,
            creationflags=creation_flags,
        )
        text = proc.stdout.decode("mbcs", errors="ignore").lower()
        return "left4dead2.exe" in text
    except Exception:
        # If process inspection is unavailable, do not block all operations;
        # the UI still reminds the user to exit the game.
        return False


class ModManagerCore:
    def __init__(self, catalog: dict, history_path: Path | None = None, game_running_fn=default_game_running):
        self.catalog = catalog
        self.addons = Path(catalog["addons_root"])
        self.library = Path(catalog["library_root"])
        self.inbox = Path(catalog.get("inbox_path", self.library.parent / "L4D2新模组待导入"))
        self.addonlist_path = self.addons.parent / "addonlist.txt"
        self.game_running_fn = game_running_fn
        self.lock = threading.RLock()
        self.history_path = history_path or (Path(__file__).resolve().parent / "history.jsonl")
        self._download_index: dict[str, str] = {}
        self._download_index_key: tuple[int, int] | None = None
        self.schemes = catalog["schemes"]
        self.by_key = {s["key"]: s for s in self.schemes}
        self.by_folder = {s["folder"]: s for s in self.schemes}
        self.base_key = catalog.get("base_key")
        if self.base_key not in self.by_key:
            raise ValueError("catalog 缺少通用底座方案")
        self.files: dict[str, dict] = {}
        self.mods_by_id: dict[str, tuple[dict, dict]] = {}
        self.vpk_names: set[str] = set()
        for scheme in self.schemes:
            folder = self.library / scheme["folder"]
            for mod in scheme["mods"]:
                self.mods_by_id[mod["id"]] = (scheme, mod)
                for f in mod["files"]:
                    if f["filename"] in self.files:
                        raise ValueError(f"Duplicate filename in catalog: {f['filename']}")
                    meta = {
                        **f,
                        "scheme_key": scheme["key"],
                        "scheme_folder": scheme["folder"],
                        "mod_id": mod["id"],
                        "mod_title": mod["title"],
                        "home": folder / f["filename"],
                    }
                    self.files[f["filename"]] = meta
                    if f["kind"] == "vpk":
                        self.vpk_names.add(f["filename"])

    def _download_index_by_filename(self) -> dict[str, str]:
        """Map downloaded VPK basenames to their latest download time.

        The history is append-only and may also contain activate/organize rows.
        Reading it lets the read-only mod list mark files that came through this
        manager's downloader without writing any extra state into the catalog.
        """
        try:
            stat = self.history_path.stat()
        except OSError:
            self._download_index = {}
            self._download_index_key = None
            return {}
        key = (stat.st_mtime_ns, stat.st_size)
        if key == self._download_index_key:
            return self._download_index
        found: dict[str, str] = {}
        try:
            with self.history_path.open("r", encoding="utf-8") as handle:
                for line in handle:
                    try:
                        row = json.loads(line)
                    except ValueError:
                        continue
                    if not isinstance(row, dict) or row.get("action") != "download":
                        continue
                    raw_path = row.get("path")
                    if not isinstance(raw_path, str) or not raw_path.strip():
                        continue
                    name = Path(raw_path).name.lower()
                    stamp = str(row.get("time") or "")
                    if name and (name not in found or stamp > found[name]):
                        found[name] = stamp
        except OSError:
            found = {}
        self._download_index = found
        self._download_index_key = key
        return found

    # ------------------------------------------------------------------ scan
    def scan(self) -> dict:
        with self.lock:
            if not self.addons.is_dir():
                raise ManagerError(f"找不到 addons 目录：{self.addons}", "ADDONS_MISSING")
            if not self.library.is_dir():
                raise ManagerError(f"找不到方案库：{self.library}", "LIBRARY_MISSING")
            root_entries = {p.name: p for p in self.addons.iterdir() if p.is_file()}
            root_all_vpk = {p.name for p in self.addons.iterdir() if p.is_file() and p.suffix.lower() == ".vpk"}
            flag_entries, _raw_addonlist = self._read_addonlist()
            flags_lower = {name.lower(): value for name, value in flag_entries.items()}

            valid_root: set[str] = set()
            valid_home: set[str] = set()
            modified: list[str] = []
            duplicates: list[str] = []
            missing: list[str] = []
            for name, meta in self.files.items():
                rp = self.addons / name
                hp = Path(meta["home"])
                rexists = name in root_entries
                hexists = hp.is_file()
                rsize = rp.stat().st_size if rexists else None
                hsize = hp.stat().st_size if hexists else None
                rvalid = rexists and rsize == meta["size"]
                hvalid = hexists and hsize == meta["size"]
                if rexists and not rvalid:
                    modified.append(name)
                elif rexists:
                    valid_root.add(name)
                if hexists and not hvalid:
                    modified.append(name)
                elif hexists:
                    valid_home.add(name)
                if rexists and hexists:
                    duplicates.append(name)
                if not rexists and not hexists:
                    missing.append(name)

            foreign_vpks = sorted(n for n in root_all_vpk if n not in self.vpk_names)
            foreign_vpks += sorted(n for n in root_all_vpk if n in self.vpk_names and n in modified and n not in foreign_vpks)
            root_valid_vpks = {n for n in valid_root if n in self.vpk_names}
            base = self.by_key[self.base_key]
            base_vpk = {m["vpk_filename"] for m in base["mods"]}
            base_active = base_vpk.issubset(root_valid_vpks)
            clean = not foreign_vpks and not duplicates and not missing and not modified
            active_key = None
            if clean and root_valid_vpks == base_vpk:
                active_key = self.base_key
            if clean:
                for s in self.schemes:
                    if s["key"] == self.base_key:
                        continue
                    theme_vpk = {m["vpk_filename"] for m in s["mods"]}
                    if root_valid_vpks == base_vpk | theme_vpk:
                        active_key = s["key"]
            if active_key is not None:
                mode = "active"
            elif clean and root_valid_vpks:
                # A clean, valid hand-picked subset (for example base + two
                # theme mods). It is intentional, not a damaged/mixed state.
                mode = "custom"
            elif not foreign_vpks and not valid_root and not modified and not duplicates:
                mode = "off" if not missing else "degraded"
            elif foreign_vpks and not valid_root and not root_valid_vpks:
                mode = "unknown"
            else:
                mode = "mixed"

            scheme_states = []
            effective_vpk_count = 0
            downloads = self._download_index_by_filename()
            for s in self.schemes:
                want_vpk = {m["vpk_filename"] for m in s["mods"]}
                want_all = {f["filename"] for m in s["mods"] for f in m["files"]}
                vr = len(want_vpk & valid_root)
                if s["key"] == self.base_key:
                    status = "active" if base_active else ("partial" if vr or any((self.addons / n).is_file() for n in want_all) else "inactive")
                elif active_key == s["key"]:
                    status = "active"
                elif vr or any((self.addons / n).is_file() for n in want_all):
                    status = "partial"
                else:
                    status = "inactive"
                mod_rows = []
                for m in s["mods"]:
                    is_active = m["vpk_filename"] in valid_root
                    flag = flags_lower.get(m["vpk_filename"].lower())
                    game_enabled = bool(is_active and flag != "0")
                    if game_enabled:
                        effective_vpk_count += 1
                    downloaded_at = downloads.get(m["vpk_filename"].lower(), "")
                    mod_rows.append({
                        "id": m["id"],
                        "title": m["title"],
                        "vpk_filename": m["vpk_filename"],
                        "jpg_filename": m.get("jpg_filename"),
                        "active": is_active,
                        "game_enabled": game_enabled,
                        "game_flag": flag,
                        "downloaded": bool(downloaded_at),
                        "downloaded_at": downloaded_at,
                    })
                scheme_states.append({
                    "key": s["key"],
                    "folder": s["folder"],
                    "description": s["description"],
                    "mod_count": s["mod_count"],
                    "vpk_bytes": s["vpk_bytes"],
                    "status": status,
                    "active_vpks": vr,
                    "active_files": len(want_all & valid_root),
                    "total_files": len(want_all),
                    "mods": mod_rows,
                })
            running = bool(self.game_running_fn())
            blocking = bool(foreign_vpks or modified or duplicates or missing)
            game_root = self.addons.parent.parent
            game_inspection = inspect_game_root(game_root, normalize=False)
            return {
                "app_id": "l4d2-mod-manager",
                "generated_at": self.catalog.get("generated_at"),
                "game_root": str(game_root),
                "game_root_valid": game_inspection.valid,
                "game_root_issues": [issue.as_dict() for issue in game_inspection.issues],
                "game_root_warnings": [warning.as_dict() for warning in game_inspection.warnings],
                "addons_root": str(self.addons),
                "library_root": str(self.library),
                "inbox_path": str(self.inbox),
                "base_key": self.base_key,
                "base_active": base_active,
                "game_running": running,
                "mode": mode,
                "active_key": active_key,
                "active_file_count": len(valid_root),
                "active_vpk_count": len(root_valid_vpks),
                "effective_vpk_count": effective_vpk_count,
                "total_mod_count": sum(s["mod_count"] for s in self.schemes),
                "total_vpk_count": len(self.vpk_names),
                "schemes": scheme_states,
                "anomalies": {
                    "foreign_vpks": foreign_vpks,
                    "modified": sorted(set(modified)),
                    "duplicates": sorted(duplicates),
                    "missing": sorted(missing),
                },
                "blocking": blocking,
            }

    # ------------------------------------------------------------- utilities
    def _scheme(self, key: str) -> dict:
        s = self.by_key.get(key) or self.by_folder.get(key)
        if not s:
            raise ManagerError(f"未知方案：{key}", "UNKNOWN_SCHEME")
        return s

    # ---------------------------------------------------------- game flags
    def _read_addonlist(self) -> tuple[dict[str, str], str | None]:
        try:
            raw = self.addonlist_path.read_text(encoding="utf-8", errors="replace")
        except FileNotFoundError:
            return {}, None
        except OSError as exc:
            raise ManagerError(f"无法读取游戏 addonlist.txt：{exc}", "ADDONLIST_READ_FAILED") from exc
        entries = {name: value for name, value in re.findall(r'"([^"]+\.vpk)"\s+"([01])"', raw, re.I)}
        return entries, raw

    def _sync_addonlist(self, on_names: set[str] | None = None, off_names: set[str] | None = None) -> dict | None:
        """Update only L4D2's enable flags, atomically, with a rollback snapshot.

        The catalog's VPK names are the only allowed keys. Unknown entries from
        the user's addonlist are preserved as-is. No mod content is touched.
        """
        on_names = {n for n in (on_names or set()) if n in self.vpk_names}
        off_names = {n for n in (off_names or set()) if n in self.vpk_names}
        if not on_names and not off_names:
            return None
        entries, old = self._read_addonlist()
        before = dict(entries)
        for name in on_names:
            entries[name] = "1"
        for name in off_names:
            entries[name] = "0"
        if entries == before:
            return None
        lines = ['"AddonList"', "{"]
        lines.extend(f'\t"{name}"\t\t"{value}"' for name, value in entries.items())
        lines.append("}")
        text = "\n".join(lines) + "\n"
        tmp = self.addonlist_path.with_name(self.addonlist_path.name + ".manager.tmp")
        try:
            self.addonlist_path.parent.mkdir(parents=True, exist_ok=True)
            tmp.write_text(text, encoding="utf-8", newline="\n")
            os.replace(tmp, self.addonlist_path)
        except OSError as exc:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
            raise ManagerError(f"无法更新游戏启用标记 addonlist.txt：{exc}", "ADDONLIST_WRITE_FAILED") from exc
        return {"existed": old is not None, "old": old}

    def _restore_addonlist(self, backup: dict | None) -> None:
        if not backup:
            return
        try:
            if backup.get("existed"):
                self.addonlist_path.write_text(backup.get("old") or "", encoding="utf-8", newline="\n")
            else:
                self.addonlist_path.unlink(missing_ok=True)
        except OSError:
            pass

    def _check_hash(self, path: Path, meta: dict) -> None:
        if not path.is_file():
            raise ManagerError(f"文件缺失：{path}", "FILE_MISSING")
        if path.stat().st_size != meta["size"] or sha256_file(path) != meta["sha256"]:
            raise ManagerError(f"文件内容与清单不一致，已停止操作：{path.name}", "HASH_MISMATCH")

    def _move_verified(self, src: Path, dst: Path, meta: dict) -> None:
        self._check_hash(src, meta)
        if dst.exists():
            raise ManagerError(f"目标位置已有同名文件，拒绝覆盖：{dst}", "DEST_EXISTS")
        dst.parent.mkdir(parents=True, exist_ok=True)
        os.rename(src, dst)
        if not dst.is_file() or dst.stat().st_size != meta["size"]:
            raise ManagerError(f"移动后校验失败：{dst}", "POST_MOVE_FAILED")

    def _rollback_moves(self, ops: list[tuple[Path, Path]]) -> None:
        for src, dst in reversed(ops):
            try:
                if dst.exists() and not src.exists():
                    src.parent.mkdir(parents=True, exist_ok=True)
                    os.rename(dst, src)
            except Exception:
                pass

    def _log(self, action: str, before: str | None, after: str | None, moved: int, message: str) -> None:
        try:
            row = {
                "time": datetime.now().isoformat(timespec="seconds"),
                "action": action,
                "before": before,
                "after": after,
                "moved_files": moved,
                "message": message,
            }
            with self.history_path.open("a", encoding="utf-8") as f:
                f.write(json.dumps(row, ensure_ascii=False) + "\n")
        except Exception:
            pass

    def _blocking_message(self, st: dict) -> str:
        a = st["anomalies"]
        parts = []
        if a["foreign_vpks"]:
            parts.append("addons 顶层有未管理的 VPK：" + "、".join(a["foreign_vpks"][:5]))
        if a["modified"]:
            parts.append("文件大小与清单不符：" + "、".join(a["modified"][:5]))
        if a["duplicates"]:
            parts.append("同一文件同时出现在方案库和 addons：" + "、".join(a["duplicates"][:5]))
        if a["missing"]:
            parts.append("找不到方案库或 addons 中的文件：" + "、".join(a["missing"][:5]))
        return "；".join(parts) + "。请先把这些文件放到正确位置再切换。"

    # ------------------------------------------------------------- mutations
    def activate(self, key: str) -> dict:
        with self.lock:
            scheme = self._scheme(key)
            st = self.scan()
            if st["game_running"]:
                raise ManagerError("检测到《求生之路2》正在运行，请先完全退出游戏再切换方案。", "GAME_RUNNING")
            if st["blocking"]:
                raise ManagerError(self._blocking_message(st), "BLOCKED_STATE")
            after_key = scheme["key"]
            is_base_only = after_key == self.base_key
            if st["active_key"] == after_key:
                msg = f"当前已经只启用「{scheme['folder']}」，无需切换。" if is_base_only else f"已经是「通用底座 + {scheme['folder']}」，无需切换。"
                return {"ok": True, "message": msg, "state": st}
            started = time.time()
            previous = st["active_key"]
            ops: list[tuple[Path, Path]] = []
            flag_backup = None
            moved = 0
            selected_mods = list(scheme["mods"])
            if not is_base_only:
                selected_mods = list(self.by_key[self.base_key]["mods"]) + selected_mods
            desired = {f["filename"] for m in selected_mods for f in m["files"]}
            try:
                # Return files that do not belong to the target selection first.
                # Shared 通用 files that are already active stay in place.
                for name, meta in self.files.items():
                    rp, hp = self.addons / name, Path(meta["home"])
                    if rp.is_file() and name not in desired:
                        if hp.exists():
                            raise ManagerError(f"方案库中已存在同名文件：{hp}", "DEST_EXISTS")
                        self._move_verified(rp, hp, meta)
                        ops.append((rp, hp))
                        moved += 1
                # Bring missing files of the selection to addons root.
                for mod in selected_mods:
                    for f in mod["files"]:
                        meta = self.files[f["filename"]]
                        src, dst = Path(meta["home"]), self.addons / f["filename"]
                        if dst.is_file():
                            continue
                        self._move_verified(src, dst, meta)
                        ops.append((src, dst))
                        moved += 1
                after = self.scan()
                if after["active_key"] != after_key:
                    raise ManagerError("切换后状态核对不一致，正在恢复原状态。", "POST_VERIFY_FAILED")
                on_vpks = {m["vpk_filename"] for m in selected_mods}
                flag_backup = self._sync_addonlist(on_vpks, self.vpk_names - on_vpks)
                after = self.scan()
            except Exception:
                self._rollback_moves(ops)
                self._restore_addonlist(flag_backup)
                raise
            elapsed = time.time() - started
            if is_base_only:
                msg = f"已仅启用「通用模组」：{scheme['mod_count']} 个无冲突模组已在 addons 顶层。"
            else:
                base_count = self.by_key[self.base_key]["mod_count"]
                msg = f"已启用「通用底座 + {scheme['folder']}」：{base_count} 个通用模组＋{scheme['mod_count']} 个主题模组，共 {len(selected_mods)} 个 VPK 已在 addons 顶层。"
            self._log("activate", previous, after_key, moved, msg)
            return {"ok": True, "message": msg, "state": after, "elapsed_sec": round(elapsed, 2)}

    def disable_all(self) -> dict:
        with self.lock:
            st = self.scan()
            if st["game_running"]:
                raise ManagerError("检测到《求生之路2》正在运行，请先完全退出游戏再停用。", "GAME_RUNNING")
            if st["mode"] == "off" and st["active_file_count"] == 0:
                return {"ok": True, "message": "当前没有已启用方案，addons 顶层没有本工具管理的模组文件。", "state": st}
            previous = st["active_key"]
            ops: list[tuple[Path, Path]] = []
            moved_vpks: set[str] = set()
            flag_backup = None
            skipped: list[str] = []
            try:
                for name, meta in self.files.items():
                    rp, hp = self.addons / name, Path(meta["home"])
                    if not rp.is_file():
                        continue
                    if hp.exists() or rp.stat().st_size != meta["size"] or sha256_file(rp) != meta["sha256"]:
                        skipped.append(name)
                        continue
                    os.rename(rp, hp)
                    ops.append((rp, hp))
                    if meta["kind"] == "vpk":
                        moved_vpks.add(meta["filename"])
                after = self.scan()
                if after["active_vpk_count"] or after["active_file_count"]:
                    raise ManagerError("停用后仍检测到受管理文件，正在恢复原状态。", "POST_VERIFY_FAILED")
                flag_backup = self._sync_addonlist(set(), moved_vpks)
                after = self.scan()
            except Exception:
                self._rollback_moves(ops)
                self._restore_addonlist(flag_backup)
                raise
            msg = f"已停用：移回方案库 {len(ops)} 个文件。"
            if skipped:
                msg += f" 另有 {len(skipped)} 个文件被修改或存在副本，未自动移动，请人工检查。"
            if after["anomalies"]["foreign_vpks"]:
                msg += " 顶层仍有非本管理器管理的 VPK，已原样保留。"
            self._log("disable", previous, None, len(ops), msg)
            return {"ok": True, "message": msg, "state": after}

    def apply_selection(self, selected_mod_ids: set[str], flag_on: set[str] | None = None,
                        flag_off: set[str] | None = None) -> dict:
        """Make exactly selected_mod_ids physically active, with verified rollback.

        Conflict policy lives in ModControl; this method is the safe file/flag
        primitive for hand-picked selections. It never deletes a mod.
        """
        with self.lock:
            selected_ids = {str(i) for i in selected_mod_ids}
            unknown = selected_ids - set(self.mods_by_id)
            if unknown:
                raise ManagerError(f"未知模组：{'、'.join(sorted(unknown))}", "UNKNOWN_MOD")
            st = self.scan()
            if st["game_running"]:
                raise ManagerError("检测到《求生之路2》正在运行，请先完全退出游戏再调整模组。", "GAME_RUNNING")
            if st["blocking"]:
                raise ManagerError(self._blocking_message(st), "BLOCKED_STATE")
            started = time.time()
            previous = st["active_key"] or ("自定义" if st["active_vpk_count"] else None)
            selected_mods = [self.mods_by_id[i][1] for i in sorted(selected_ids)]
            desired = {f["filename"] for m in selected_mods for f in m["files"]}
            ops: list[tuple[Path, Path]] = []
            moved = 0
            flag_backup = None
            try:
                for name, meta in self.files.items():
                    rp, hp = self.addons / name, Path(meta["home"])
                    if rp.is_file() and name not in desired:
                        if hp.exists():
                            raise ManagerError(f"方案库中已存在同名文件：{hp}", "DEST_EXISTS")
                        self._move_verified(rp, hp, meta)
                        ops.append((rp, hp))
                        moved += 1
                for mod in selected_mods:
                    for f in mod["files"]:
                        meta = self.files[f["filename"]]
                        src, dst = Path(meta["home"]), self.addons / f["filename"]
                        if dst.is_file():
                            continue
                        self._move_verified(src, dst, meta)
                        ops.append((src, dst))
                        moved += 1
                after = self.scan()
                actual_ids = {m["id"] for s in after["schemes"] for m in s["mods"] if m["active"]}
                if actual_ids != selected_ids or after["blocking"]:
                    raise ManagerError("调整后的启用集合与目标不一致，正在恢复原状态。", "POST_VERIFY_FAILED")
                if flag_on is not None or flag_off is not None:
                    flag_backup = self._sync_addonlist(flag_on or set(), flag_off or set())
                    after = self.scan()
            except Exception:
                self._rollback_moves(ops)
                self._restore_addonlist(flag_backup)
                raise
            if after["active_key"] == self.base_key:
                label = "仅通用底座"
            elif after["active_key"]:
                label = f"通用底座 + {self.by_key[after['active_key']]['folder']}"
            elif selected_mods:
                label = f"自定义启用 {len(selected_mods)} 个模组"
            else:
                label = "全部停用"
            msg = f"已更新：{label}。当前 {after['active_vpk_count']} 个 VPK 在 addons，游戏启用标记为 1 的有 {after['effective_vpk_count']} 个。"
            self._log("mod_toggle", previous, after["active_key"] or ("自定义" if after["active_vpk_count"] else None), moved, msg)
            return {"ok": True, "message": msg, "state": after, "elapsed_sec": round(time.time() - started, 2)}

    def open_path(self, target: str) -> dict:
        if target == "addons":
            path = self.addons
        elif target == "library":
            path = self.library
        elif target == "inbox":
            path = self.inbox
        else:
            raise ManagerError("只能打开 addons、方案库或待导入文件夹。", "BAD_OPEN_TARGET")
        if target == "inbox":
            path.mkdir(parents=True, exist_ok=True)
        if not path.is_dir():
            raise ManagerError(f"目录不存在：{path}", "OPEN_MISSING")
        if os.name == "nt":
            os.startfile(str(path))  # type: ignore[attr-defined]
        else:
            raise ManagerError("当前系统不支持在资源管理器中打开。", "OPEN_UNSUPPORTED")
        return {"ok": True, "message": f"已在资源管理器中打开：{path}"}
