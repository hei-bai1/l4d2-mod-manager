#!/usr/bin/env python3
"""Per-mod conflict feedback and guarded activation on top of ModManagerCore."""

from __future__ import annotations

import json
import threading
from collections import defaultdict
from datetime import datetime
from pathlib import Path

from manager_core import ManagerError


class ModControl:
    def __init__(self, catalog_path: Path | str, cache_path: Path | str):
        self.catalog_path = Path(catalog_path)
        self.cache_path = Path(cache_path)
        self.lock = threading.RLock()
        self.signature = None
        self.graph: dict | None = None

    @staticmethod
    def _sig(path: Path):
        try:
            stat = path.stat()
            return stat.st_mtime_ns, stat.st_size
        except OSError:
            return None

    def _refresh(self) -> dict:
        with self.lock:
            signature = (self._sig(self.catalog_path), self._sig(self.cache_path))
            if self.graph is not None and signature == self.signature:
                return self.graph
            catalog = json.loads(self.catalog_path.read_text(encoding="utf-8"))
            cache_all = json.loads(self.cache_path.read_text(encoding="utf-8"))
            cache = cache_all.get("vpk", {})
            mods: dict[str, dict] = {}
            entries: dict[str, dict] = {}
            for scheme in catalog["schemes"]:
                for mod in scheme["mods"]:
                    sha = next((f["sha256"] for f in mod["files"] if f["kind"] == "vpk"), None)
                    info = cache.get(sha, {})
                    entries[mod["id"]] = {p: v for p, v in info.get("entries", {}).items()
                                          if p not in {"addoninfo.txt", "addonimage.jpg"}}
                    mods[mod["id"]] = {"id": mod["id"], "title": mod["title"], "vpk_filename": mod["vpk_filename"],
                                       "scheme": scheme["key"], "folder": scheme["folder"],
                                       "slots": mod.get("slots", [])}
            edges: dict[tuple[str, str], dict] = {}

            def edge(a: str, b: str) -> dict:
                key = tuple(sorted((a, b)))
                return edges.setdefault(key, {"reasons": [], "paths": []})

            owners: dict[str, list[str]] = defaultdict(list)
            for ident, mod in mods.items():
                for slot in mod["slots"]:
                    owners[slot].append(ident)
            for slot, ids in owners.items():
                for i, a in enumerate(ids):
                    for b in ids[i + 1:]:
                        reason = f"同槽位：{slot}"
                        if reason not in edge(a, b)["reasons"]:
                            edge(a, b)["reasons"].append(reason)
            ids = list(mods)
            for i, a in enumerate(ids):
                ea = entries[a]
                for b in ids[i + 1:]:
                    eb = entries[b]
                    diff = sorted(p for p in (ea.keys() & eb.keys()) if ea[p].get("sha256") != eb[p].get("sha256"))
                    if diff:
                        item = edge(a, b)
                        item["reasons"].append(f"改写相同内部文件 {len(diff)} 个")
                        item["paths"] = diff[:12]
            conflicts: dict[str, list[dict]] = {ident: [] for ident in mods}
            for (a, b), item in edges.items():
                for left, right in ((a, b), (b, a)):
                    other = mods[right]
                    conflicts[left].append({"id": right, "title": other["title"], "scheme": other["scheme"],
                                            "folder": other["folder"], "reasons": item["reasons"], "paths": item["paths"]})
            for ident in conflicts:
                conflicts[ident].sort(key=lambda c: (c["scheme"], c["title"].lower(), c["id"]))
            conflicting = {ident for ident, rows in conflicts.items() if rows}
            graph = {"generated_at": datetime.now().isoformat(timespec="seconds"),
                     "stats": {"mods": len(mods), "edges": len(edges), "conflicting_mods": len(conflicting),
                               "universal_mods": len(mods) - len(conflicting)},
                     "mods": {ident: {**mods[ident], "conflict_count": len(conflicts[ident]), "conflicts": conflicts[ident]}
                              for ident in mods}}
            self.graph, self.signature = graph, signature
            return graph

    def report(self) -> dict:
        graph = self._refresh()
        return {"ok": True, "generated_at": graph["generated_at"], "stats": graph["stats"], "mods": graph["mods"]}

    @staticmethod
    def _state_rows(state: dict) -> dict[str, dict]:
        return {m["id"]: m for scheme in state.get("schemes", []) for m in scheme.get("mods", [])}

    def disable_selected(self, core, mod_ids: list[str]) -> dict:
        """Disable exactly the requested active mods, leaving every other file alone."""
        ids = [str(m) for m in mod_ids if str(m)]
        if not ids:
            raise ManagerError("缺少要停用的报错模组列表。", "BAD_REQUEST")
        with core.lock:
            state = core.scan()
            if state["game_running"]:
                raise ManagerError("检测到《求生之路2》正在运行，请先完全退出游戏再调整模组。", "GAME_RUNNING")
            if state["blocking"]:
                raise ManagerError(core._blocking_message(state), "BLOCKED_STATE")
            rows = self._state_rows(state)
            unknown = set(ids) - set(rows)
            if unknown:
                raise ManagerError(f"未知模组：{'、'.join(sorted(unknown))}", "UNKNOWN_MOD")
            active_physical = {i for i, r in rows.items() if r.get("active")}
            targets = set(ids) & active_physical
            if not targets:
                return {"ok": True, "message": "这些模组都已处于停用状态，无需重复操作。",
                        "state": state, "changed": False, "disabled": []}
            selected = active_physical - targets
            flag_off = {rows[i]["vpk_filename"] for i in targets} | {
                r["vpk_filename"] for i, r in rows.items()
                if i not in targets and not r.get("game_enabled", r.get("active", False))
            }
            result = core.apply_selection(selected, flag_on=set(), flag_off=flag_off)
            disabled = [{"id": i, "title": rows[i]["title"]} for i in sorted(targets)]
            names = "、".join(f"「{rows[i]['title']}」" for i in sorted(targets)[:5])
            more = f" 等 {len(targets)} 个" if len(targets) > 5 else ""
            result["message"] = f"已仅停用 {len(disabled)} 个报错模组：{names}{more}。{result.get('message', '')}"
            result["changed"] = True
            result["disabled"] = disabled
            return result

    def set_enabled(self, core, mod_id: str, enabled: bool, replace_conflicts: bool = False,
                    force_conflicts: bool = False) -> dict:
        if replace_conflicts and force_conflicts:
            raise ManagerError("不能同时选择“关闭冲突项”和“强制保留冲突项”，请二选一。", "BAD_CONFLICT_MODE")
        graph = self._refresh()
        info = graph["mods"].get(str(mod_id))
        if not info:
            raise ManagerError(f"未知模组：{mod_id}", "UNKNOWN_MOD")
        with core.lock:
            state = core.scan()
            if state["game_running"]:
                raise ManagerError("检测到《求生之路2》正在运行，请先完全退出游戏再调整模组。", "GAME_RUNNING")
            if state["blocking"]:
                raise ManagerError(core._blocking_message(state), "BLOCKED_STATE")
            rows = self._state_rows(state)
            row = rows[mod_id]
            # Older synthetic fixtures may omit game_enabled; treat a present
            # VPK with no addonlist entry as enabled (the game default).
            row_enabled = bool(row.get("game_enabled", row.get("active", False)))
            active_physical = {i for i, r in rows.items() if r.get("active")}
            loaded = {i for i, r in rows.items() if r.get("active") and r.get("game_enabled", True)}
            if enabled:
                if bool(row.get("active")) and row_enabled:
                    return {"ok": True, "message": f"「{info['title']}」已经处于启用状态。", "state": state,
                            "changed": False, "conflicts_resolved": []}
                active_conflicts = [c for c in info["conflicts"] if c["id"] in loaded]
                if active_conflicts and not replace_conflicts and not force_conflicts:
                    names = "、".join(f"「{c['title']}」" for c in active_conflicts[:5])
                    more = f" 等 {len(active_conflicts)} 个" if len(active_conflicts) > 5 else ""
                    details = {"mod": {"id": mod_id, "title": info["title"]}, "conflicts": active_conflicts,
                               "all_conflicts": info["conflicts"]}
                    raise ManagerError(f"冲突：启用「{info['title']}」会与当前已启用的 {names}{more} 冲突。请先停用冲突项，或选择“关闭冲突项后启用”。",
                                       "MOD_CONFLICT", details)
                disable_ids = {c["id"] for c in active_conflicts} if replace_conflicts else set()
                selected = (active_physical - disable_ids) | {mod_id}
                flag_off = {rows[i]["vpk_filename"] for i in disable_ids}
                # Initialize never-written entries for inactive library mods to
                # 0, while leaving other active-but-flagged-off mods untouched
                # (they are already 0) and loaded active mods at their value.
                flag_off |= {r["vpk_filename"] for i, r in rows.items()
                             if i != mod_id and not r.get("game_enabled", r.get("active", False))}
                result = core.apply_selection(selected, flag_on={row["vpk_filename"]}, flag_off=flag_off)
                resolved = [{"id": i, "title": rows[i]["title"]} for i in sorted(disable_ids)]
                preserved = [{"id": c["id"], "title": c["title"], "reasons": c.get("reasons", [])} for c in active_conflicts] if force_conflicts else []
                if resolved:
                    extra = "已自动停用冲突项：" + "、".join(f"「{x['title']}」" for x in resolved) + "。"
                elif preserved:
                    extra = "已强制同时启用，保留冲突项：" + "、".join(f"「{x['title']}」" for x in preserved) + "。两套冲突资源会同时加载，可能出现闪退或效果被覆盖。"
                else:
                    extra = ""
                if row.get("active") and not row_enabled:
                    extra += "文件原本已在 addons，本次只把游戏 addonlist 标记设为1。"
                result["message"] = f"已启用模组「{info['title']}」。{extra}"
                result["changed"] = True
                result["conflicts_resolved"] = resolved
                result["conflicts_preserved"] = preserved
                return result

            if not row.get("active"):
                return {"ok": True, "message": f"「{info['title']}」已经在方案库中待命。", "state": state,
                        "changed": False, "conflicts_resolved": []}
            if not row_enabled:
                return {"ok": True, "message": f"「{info['title']}」已被游戏标记为停用（addonlist=0），无需再次关闭。",
                        "state": state, "changed": False, "conflicts_resolved": []}
            selected = active_physical - {mod_id}
            flag_off = {row["vpk_filename"]} | {r["vpk_filename"] for i, r in rows.items()
                                                if i != mod_id and not r.get("game_enabled", r.get("active", False))}
            result = core.apply_selection(selected, flag_on=set(), flag_off=flag_off)
            result["message"] = f"已停用模组「{info['title']}」。"
            result["changed"] = True
            result["conflicts_resolved"] = []
            return result
