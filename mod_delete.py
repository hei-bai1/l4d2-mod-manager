"""Verified, rollback-capable permanent deletion of one managed mod.

Deletion is a two-step transaction: preview hashes the exact files and issues
a short-lived one-use ticket; commit requires that ticket, an explicit
confirmation phrase and the same file fingerprint. Catalog, addonlist and files
are rolled back together if any step fails.
"""

from __future__ import annotations

import hashlib
import json
import os
import secrets
import threading
import time
from datetime import datetime
from pathlib import Path

from manager_core import ManagerError, ModManagerCore


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _under(path: Path, root: Path) -> bool:
    a, b = os.path.normcase(os.path.normpath(str(path))), os.path.normcase(os.path.normpath(str(root)))
    try:
        return os.path.commonpath([a, b]) == b
    except ValueError:
        return False


class ModDeleter:
    def __init__(self, catalog_path: Path | str, manager_dir: Path | str, history_path: Path | str):
        self.catalog_path = Path(catalog_path)
        self.manager_dir = Path(manager_dir)
        self.history_path = Path(history_path)
        self.lock = threading.RLock()
        self.tickets: dict[str, dict] = {}

    @staticmethod
    def _find(catalog: dict, mod_id: str) -> tuple[dict, dict]:
        for scheme in catalog.get("schemes", []):
            for mod in scheme.get("mods", []):
                if str(mod.get("id")) == str(mod_id):
                    return scheme, mod
        raise ManagerError(f"未知模组：{mod_id}", "UNKNOWN_MOD")

    @staticmethod
    def _state_label(state: dict) -> str:
        if state.get("active_key"):
            return state["active_key"]
        if state.get("active_vpk_count"):
            return f"自定义启用{state['active_vpk_count']}个"
        return "全部停用"

    def _inspect(self, core: ModManagerCore, mod_id: str, state: dict | None = None) -> dict:
        state = state or core.scan()
        scheme, mod = self._find(core.catalog, mod_id)
        row = next((m for s in state["schemes"] for m in s["mods"] if str(m["id"]) == str(mod_id)), None)
        if row is None:
            raise ManagerError("方案清单与当前状态不一致，请刷新后重试。", "DELETE_STATE_MISMATCH")
        addons = core.addons.resolve()
        library = core.library.resolve()
        files = []
        for entry in mod.get("files", []):
            filename = str(entry.get("filename") or "")
            if not filename or Path(filename).name != filename:
                raise ManagerError("模组文件名异常，拒绝删除。", "DELETE_UNSAFE_PATH")
            meta = core.files.get(filename)
            if not meta:
                raise ManagerError(f"找不到文件清单项：{filename}", "DELETE_STATE_MISMATCH")
            expected_home = (library / scheme["folder"] / filename).resolve()
            home = Path(meta["home"]).resolve()
            if not _under(home, library) or home.parent != expected_home.parent:
                raise ManagerError("文件归属与方案库记录不一致，拒绝删除。", "DELETE_UNSAFE_PATH")
            root_copy = (addons / filename).resolve()
            home_exists, root_exists = home.is_file(), root_copy.is_file()
            if home_exists and root_exists:
                raise ManagerError(f"同一文件同时出现在方案库与 addons：{filename}。请先处理重复文件异常。", "BLOCKED_STATE")
            path = root_copy if root_exists else home if home_exists else None
            if path is None:
                raise ManagerError(f"找不到要删除的文件：{filename}", "DELETE_FILE_MISSING")
            if not _under(path, addons if root_exists else library):
                raise ManagerError("文件位置超出管理器准许目录，拒绝删除。", "DELETE_UNSAFE_PATH")
            try:
                stat = path.stat()
                if stat.st_size != int(entry.get("size", -1)) or _sha256(path) != entry.get("sha256"):
                    raise ManagerError(f"完整性校验失败：{filename} 的大小或 SHA-256 与目录记录不一致。为保护文件，拒绝删除。", "DELETE_INTEGRITY_FAILED")
            except OSError as exc:
                raise ManagerError(f"无法校验要删除的文件：{filename}：{exc}", "DELETE_INTEGRITY_FAILED") from exc
            files.append({"filename": filename, "kind": "VPK" if entry.get("kind") == "vpk" else "缩略图",
                          "path": str(path), "size": stat.st_size, "sha256": entry.get("sha256"), "active_location": root_exists})
        if not files or not any(f["kind"] == "VPK" for f in files):
            raise ManagerError("这个模组没有可验证的 VPK 文件，拒绝删除。", "DELETE_STATE_MISMATCH")
        payload = {"id": str(mod_id), "scheme": scheme["key"], "files": [[f["filename"], f["sha256"], f["size"], f["path"]] for f in files]}
        fingerprint = hashlib.sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()
        return {"scheme": scheme, "mod": mod, "row": row, "files": files, "fingerprint": fingerprint}

    def preview(self, core: ModManagerCore, mod_id: str) -> dict:
        with self.lock:
            state = core.scan()
            if state["game_running"]:
                raise ManagerError("检测到《求生之路2》正在运行，请先完全退出游戏再删除模组。", "GAME_RUNNING")
            if state["blocking"]:
                raise ManagerError(core._blocking_message(state), "BLOCKED_STATE")
            info = self._inspect(core, str(mod_id), state)
            now = time.time()
            self.tickets = {k: v for k, v in self.tickets.items() if v["expires"] > now}
            ticket = secrets.token_urlsafe(24)
            self.tickets[ticket] = {"id": str(mod_id), "fingerprint": info["fingerprint"], "expires": now + 300}
            mod, scheme, row, files = info["mod"], info["scheme"], info["row"], info["files"]
            return {"ok": True, "ticket": ticket, "expires_in": 300,
                    "preview": {"id": str(mod["id"]), "title": mod.get("title") or mod.get("vpk_filename"),
                                "vpk_filename": mod.get("vpk_filename"), "scheme": scheme["key"], "folder": scheme["folder"],
                                "active": bool(row.get("active")), "game_enabled": bool(row.get("game_enabled")),
                                "files": files, "total_bytes": sum(f["size"] for f in files),
                                "fingerprint_short": info["fingerprint"][:16]}}

    def commit(self, core: ModManagerCore, mod_id: str, ticket: str, confirmation: str) -> dict:
        if str(confirmation or "").strip() != "删除":
            raise ManagerError("确认文字不正确：请输入“删除”两个字确认。", "DELETE_NOT_CONFIRMED")
        with self.lock:
            found = self.tickets.get(str(ticket or ""))
            if not found or found["id"] != str(mod_id) or found["expires"] < time.time():
                raise ManagerError("删除验证已过期、已使用或与目标不符，请关闭窗口后重新点击删除并再次验证。", "DELETE_TICKET_INVALID")
            state = core.scan()
            if state["game_running"]:
                raise ManagerError("检测到《求生之路2》正在运行，请先完全退出游戏再删除模组。", "GAME_RUNNING")
            if state["blocking"]:
                raise ManagerError(core._blocking_message(state), "BLOCKED_STATE")
            info = self._inspect(core, str(mod_id), state)
            if info["fingerprint"] != found["fingerprint"]:
                raise ManagerError("删除前复核发现模组文件或位置已变化，已停止。请重新打开删除验证。", "DELETE_CHANGED")
            # Consume only after the target and ticket both re-verify.
            self.tickets.pop(str(ticket), None)
            mod, scheme, files = info["mod"], info["scheme"], info["files"]
            title = mod.get("title") or mod.get("vpk_filename") or str(mod_id)
            old_label = self._state_label(state)
            original_catalog = self.catalog_path.read_bytes()
            addonlist_path = core.addonlist_path
            original_addonlist = addonlist_path.read_bytes() if addonlist_path.exists() else None
            new_catalog = json.loads(original_catalog.decode("utf-8"))
            new_scheme = next(s for s in new_catalog["schemes"] if s["key"] == scheme["key"])
            new_scheme["mods"] = [m for m in new_scheme["mods"] if str(m.get("id")) != str(mod_id)]
            new_scheme["mod_count"] = len(new_scheme["mods"])
            new_scheme["vpk_bytes"] = sum(int(f.get("size", 0)) for m in new_scheme["mods"] for f in m.get("files", []) if f.get("kind") == "vpk")
            new_catalog.setdefault("organizer_stats", {})["universal_mods"] = sum(len(s.get("mods", [])) for s in new_catalog["schemes"] if s["key"] == core.base_key)
            new_catalog["organizer_stats"]["conflicting_mods"] = sum(len(s.get("mods", [])) for s in new_catalog["schemes"] if s["key"] != core.base_key)
            backups: list[tuple[Path, Path]] = []
            catalog_changed = False
            addon_changed = False
            try:
                # 1) Rename verified files aside (same directory => same volume).
                for item in files:
                    path = Path(item["path"])
                    backup = path.with_name(path.name + f".mgr-delete-{ticket[:8]}.bak")
                    if backup.exists():
                        raise ManagerError(f"临时备份名已存在：{backup.name}", "DELETE_TEMP_EXISTS")
                    os.replace(path, backup)
                    backups.append((path, backup))
                # 2) Remove only this mod's entries from addonlist; keep all others.
                entries, _raw = core._read_addonlist()
                removed = str(mod.get("vpk_filename") or "").lower()
                kept = [(name, value) for name, value in entries.items() if name.lower() != removed]
                if len(kept) != len(entries):
                    lines = ['"AddonList"', "{"] + [f'\t"{name}"\t\t"{value}"' for name, value in kept] + ["}", ""]
                    temp = addonlist_path.with_name(addonlist_path.name + ".delete.tmp")
                    temp.write_text("\n".join(lines), encoding="utf-8", newline="\n")
                    os.replace(temp, addonlist_path)
                    addon_changed = True
                # 3) Atomically update the catalog only after files/list were staged.
                temp_catalog = self.catalog_path.with_name(self.catalog_path.name + ".delete.tmp")
                temp_catalog.write_text(json.dumps(new_catalog, ensure_ascii=False, indent=2), encoding="utf-8")
                os.replace(temp_catalog, self.catalog_path)
                catalog_changed = True
                # 4) A fresh core reads the new catalog and verifies the physical result.
                after = ModManagerCore(new_catalog, history_path=self.history_path).scan()
                if after.get("blocking") or any(str(m["id"]) == str(mod_id) for s in after["schemes"] for m in s["mods"]):
                    raise ManagerError("删除后的状态校验未通过，正在回滚。", "POST_DELETE_VERIFY_FAILED")
                if any(path.exists() for path in (Path(item["path"]) for item in files)):
                    raise ManagerError("仍有待删除文件留在原位置，正在回滚。", "POST_DELETE_VERIFY_FAILED")
            except Exception as exc:
                # Best-effort rollback in reverse dependency order.
                if catalog_changed:
                    try:
                        tmp = self.catalog_path.with_name(self.catalog_path.name + ".rollback.tmp")
                        tmp.write_bytes(original_catalog); os.replace(tmp, self.catalog_path)
                    except OSError:
                        pass
                if addon_changed:
                    try:
                        if original_addonlist is None:
                            addonlist_path.unlink(missing_ok=True)
                        else:
                            tmp = addonlist_path.with_name(addonlist_path.name + ".rollback.tmp")
                            tmp.write_bytes(original_addonlist); os.replace(tmp, addonlist_path)
                    except OSError:
                        pass
                for original, backup in reversed(backups):
                    try:
                        if backup.exists() and not original.exists():
                            os.replace(backup, original)
                    except OSError:
                        pass
                if isinstance(exc, ManagerError):
                    raise
                raise ManagerError(f"删除没有完成，已尝试恢复原文件：{exc}", "DELETE_ROLLBACK") from exc
            # 5) Committed: remove staged backups. Failure here is reported but no longer corrupts catalog.
            cleanup_failures = []
            for _original, backup in backups:
                try:
                    backup.unlink()
                except OSError as exc:
                    cleanup_failures.append(f"{backup.name}: {exc}")
            message = f"已永久删除模组「{title}」：{len(files)} 个文件，释放 {sum(f['size'] for f in files)} 字节。"
            if cleanup_failures:
                message += f" 有 {len(cleanup_failures)} 个临时备份未能清理，请稍后手动删除同目录下的 .mgr-delete-*.bak。"
            core._log("delete_mod", old_label, self._state_label(after), len(files), message)
            return {"ok": True, "message": message, "state": after, "deleted": {"id": str(mod_id), "title": title,
                    "files": [{"filename": f["filename"], "kind": f["kind"], "size": f["size"], "sha256": f["sha256"]} for f in files]},
                    "freed_bytes": sum(f["size"] for f in files), "cleanup_failures": cleanup_failures}
