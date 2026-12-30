#!/usr/bin/env python3
"""Evidence-first co-op crash triage for the local L4D2 mod manager.

This module is deliberately conservative:
  * it never labels a mod as the cause just because it exists;
  * a pasted engine error is classified by signature, then active mods are
    ranked by matching resource contents as *suspects only*;
  * only a direct mention of a mod id/filename/title is treated as strong
    evidence, and even then the UI asks before changing any mod;
  * a minidump is a context artifact. L4D2 assertion dumps do not reliably
    contain the assertion text, so they are not presented as a proven culprit.
"""

from __future__ import annotations

import hashlib
import json
import mmap
import os
import re
import struct
import subprocess
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _read_json(path: Path, default: Any) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


RULES: list[dict] = [
    {
        "id": "gpu_out_of_memory",
        "label": "显卡纹理/显存资源耗尽",
        "pattern": r"CreateD3DTexture\s*[:：]?\s*E_OUTOFMEMORY|D3DERR_OUTOFMEMORY|out of video memory",
        "explanation": "日志显示 Direct3D 创建纹理失败（E_OUTOFMEMORY）或显存耗尽。高分辨率角色/武器/地图材质、粒子和抗锯齿都会增加显存压力；这不是某一套模组冲突的专属错误。建议先减少纹理/模型密集模组、降低纹理与 Shader 画质和抗锯齿，再检查显卡驱动或关闭叠加层复测。",
        "categories": ["graphics"],
    },
    {
        "id": "process_out_of_memory",
        "label": "进程内存/地址空间耗尽",
        "pattern": r"OUT OF MEMORY!\s*attempted allocation size|attempted allocation size\s*:\s*\d+|std::bad_alloc|bad_alloc|E_OUTOFMEMORY",
        "explanation": "这是内存分配失败（日志常见 OUT OF MEMORY / attempted allocation size）。L4D2 是 32 位进程，大型战役和高分辨率材质模组会同时占住地址空间；不要把 -heapsize 设得过高。先减少大型模组、关闭其他占内存程序并复测，若仍发生在无模组基线上再查系统内存、页文件或驱动。",
        "categories": ["graphics", "model_material"],
    },
    {
        "id": "entity_overflow",
        "label": "实体、粒子或资源上限溢出",
        "pattern": r"ED_Alloc|no free edicts|CUtlLinkedList overflow|too many entities|max[_ ]?edicts|entity limit|Too many particle|particle system.*overflow|CUtlVector.*overflow|string table overflow",
        "explanation": "该报错表示引擎容量/资源表溢出。粒子、实体或脚本较多的模组可能提高占用，但不是任一模组的专属指纹；只按活跃模组的资源类型列为嫌疑，必须用减少模组的复测确认。",
        "categories": ["entity"],
    },
    {
        "id": "network_desync",
        "label": "联网同步、快照或预测表异常",
        "pattern": r"SV_WriteDelta|snapshot overflow|Can't write delta|SendTable|DataTable|CNetwork|CL_Move|bad server|reliable channel overflow|NetChan|netchannel|message too large|delta.*overflow|different protocol|protocol version",
        "explanation": "这是联网同步/快照类线索。它不能从本机文件直接证明是哪一个模组；联机崩溃更可能与所有玩家是否装同一套脚本、服务端规则或网络组件有关。脚本/模型类模组只能低置信度列为嫌疑。",
        "categories": ["script", "model_material"],
    },
    {
        "id": "model_material",
        "label": "模型、材质或资源加载失败",
        "pattern": r"model.{0,35}(not found|couldn't be loaded|failed to load|invalid|missing)|Can't find model|no such model|Model not precached|Can't find material|material.{0,25}not found|Failed to load.{0,60}\.(mdl|vmt|vtx|vvd|vtf)|bad model|materialsystem.{0,30}(error|fail)",
        "explanation": "报错指向模型/材质资源。替换模型、皮肤、武器、地图材质的模组是优先嫌疑，但仍可能是安装损坏、创意工坊未同步或游戏缓存，不等于已经锁定某个模组。",
        "categories": ["model_material"],
    },
    {
        "id": "script_error",
        "label": "VScript / 脚本错误",
        "pattern": r"SCRIPT ERROR|VScript|vscript|Lua error|Squirrel runtime|scripts/vscripts|\.nut\b.*(error|fail)",
        "explanation": "报错或堆栈提到了脚本。若堆栈里出现具体脚本路径，应优先核对提供同路径的活跃模组；仅有 SCRIPT ERROR 字样时只能列为嫌疑。",
        "categories": ["script"],
    },
    {
        "id": "audio_failure",
        "label": "音频设备或语音组件异常",
        "pattern": r"XAudio|DirectSound|vaudio|mss32|audio device.{0,30}(fail|error|unavailable)|sound device.{0,30}(fail|error)|sample rate.{0,20}(fail|error)",
        "explanation": "线索指向音频/语音组件。它可能来自模组声音资源，也可能来自 Nahimic 等音效钩子或驱动；这不属于可从 VPK 冲突直接定位的问题。",
        "categories": ["audio"],
    },
    {
        "id": "graphics_failure",
        "label": "图形设备或着色器异常",
        "pattern": r"Direct3D|d3d9|D3DERR_INVALIDCALL|CreateD3DTexture|device lost|vertex buffer|index buffer|failed to create.{0,25}texture|shader.{0,25}(error|failed)|out of video memory|video driver",
        "explanation": "线索指向显卡/渲染。材质、粒子、模型模组可能增加显存或着色器负担，但驱动、叠加层同样常见；资源类型匹配只能当作低置信度嫌疑。",
        "categories": ["graphics"],
    },
    {
        "id": "access_violation",
        "label": "内存访问冲突（0xC0000005）",
        "pattern": r"0xc0000005|EXCEPTION_ACCESS_VIOLATION|access violation|访问冲突",
        "explanation": "这是 Windows 的访问冲突异常，能说明程序访问了无效内存，但通常不能仅凭异常代码确定是哪一个模组。Faulting module 若为 client.dll / engine.dll 只代表引擎组件崩溃，仍需按最近启用变化与无模组基线复测定位。",
        "categories": [],
    },
    {
        "id": "windows_exception",
        "label": "Windows 致命异常（非访问冲突）",
        "pattern": r"0xc0000409|0xc00000fd|0xc0000374|STATUS_STACK_BUFFER_OVERRUN|stack overflow|heap corruption",
        "explanation": "这是 Windows 报告的其他致命异常代码，可能来自游戏引擎、驱动或注入组件。它本身不会告诉我们具体模组，仍需结合转储里的第三方模块和可逆复测。",
        "categories": [],
    },
    {
        "id": "addoninfo_corruption",
        "label": "模组 addoninfo.txt 损坏或解析失败",
        "pattern": r"KeyValues Error:[^\r\n]*addoninfo\.txt",
        "explanation": "模组的 addoninfo.txt 在挂载时无法解析（例如括号不匹配、截断或编码异常）。日志若带完整 VPK 路径通常可直接对应到活跃模组；建议更新或停用该模组，并保留文件。这不是两个模组之间的资源冲突。",
        "categories": [],
    },
    {
        "id": "material_corruption",
        "label": "材质 VMT 损坏或 Shader/Proxy 不兼容",
        "pattern": r"KeyValues Error:|RecursiveLoadFromBuffer|LoadFromBuffer:\s*missing|got EOF instead of keyname|Error in \.VMT file|uses unknown shader|proxy \"[^\"]+\" (?:not found|unable to initialize)|Flag \"\$[^\"]+\" is multiply defined in material|Unable to load sprite material",
        "explanation": "日志列出了无法解析的 VMT 文件、未知 shader 或缺失 proxy。这类错误可以直接按日志中的材质文件路径匹配到活跃 VPK；先停用或更新包含这些材质的模组。若同时存在 OOM/显存错误，资源耗尽仍是需要优先处理的致命问题；材质错误并不等于唯一根因。",
        "categories": ["model_material"],
    },
    {
        "id": "generic_assert",
        "label": "引擎断言但没有具体错误文本",
        "pattern": r"assert|assertion failed|fatal error",
        "explanation": "只有通用断言字样，没有能映射到文件的错误信息。这类报错必须用基线/二分复测，不能仅凭这些字眼自动关某个模组。",
        "categories": [],
    },
]


def classify_text(text: str) -> dict | None:
    for rule in RULES:
        match = re.search(rule["pattern"], text, re.I)
        if match:
            start = max(0, match.start() - 50)
            end = min(len(text), match.end() + 90)
            return {"id": rule["id"], "label": rule["label"], "explanation": rule["explanation"],
                    "matched": match.group(0)[:120], "excerpt": text[start:end].replace("\r", " ").replace("\n", " ").strip(),
                    "categories": rule["categories"]}
    return None


def _clip_log_text(text: str, limit: int = 60000, head: int = 18000) -> str:
    """Keep the startup head, the fatal tail and key error lines from the middle."""
    if len(text) <= limit:
        return text
    if limit < 2000:
        head_len = max(0, limit // 2)
        marker = "\n...[中间省略]...\n"
        tail_len = max(0, limit - head_len - len(marker))
        return text[:head_len] + marker + (text[-tail_len:] if tail_len else "")
    head_len = max(0, min(head, limit // 3))
    tail_len = max(2000, limit // 2)
    marker_head = "\n...[中间省略，保留关键报错行]...\n"
    marker_tail = "\n...[关键报错摘录结束，以下为日志末尾]...\n"
    budget = limit - head_len - tail_len - len(marker_head) - len(marker_tail)
    start = head_len
    if start and text[start - 1] != "\n":
        newline = text.find("\n", start)
        start = len(text) if newline < 0 else newline + 1
    end = max(start, len(text) - tail_len)
    key_pattern = re.compile(
        r"(?i)E_OUTOFMEMORY|OUT OF MEMORY|D3DERR_|CreateD3DTexture|KeyValues Error|RecursiveLoadFromBuffer|"
        r"missing \{|got EOF|unknown shader|proxy|Unable to load|Error in \.VMT|assert|fatal|exception|"
        r"ED_Alloc|SCRIPT ERROR|Host_Error")
    oom_pattern = re.compile(r"(?i)E_OUTOFMEMORY|OUT OF MEMORY|D3DERR_|CreateD3DTexture")
    priority_lines: list[tuple[int, str]] = []
    seen: set[str] = set()
    for raw in text[start:end].splitlines():
        line = raw.strip()
        if not line or line in seen or not key_pattern.search(line):
            continue
        seen.add(line)
        if len(line) > 600:
            line = line[:600] + "…"
        priority_lines.append((0 if oom_pattern.search(line) else 1, line))
    # Keep OOM/graphics failures first, then material errors, both in log order.
    priority_lines.sort(key=lambda item: item[0])
    chosen: list[str] = []
    used = 0
    for _priority, line in priority_lines:
        if used + len(line) + 1 > budget:
            continue
        chosen.append(line)
        used += len(line) + 1
    if not chosen:
        marker = "\n...[中间省略]...\n"
        return text[:head_len] + marker + text[-tail_len:]
    return text[:head_len] + marker_head + "\n".join(chosen) + marker_tail + text[-tail_len:]


def material_error_paths(text: str) -> set[str]:
    """Extract VMT paths named by Source material/KeyValues error lines."""
    paths: set[str] = set()
    suffixes = ".,;:!?)]}"
    for match in re.finditer(r"(?i)materials/[^\s\"'<>]+?\.vmt", text):
        path = match.group(0).replace("\\", "/").lower().rstrip(suffixes)
        if path:
            paths.add(path)
    for match in re.finditer(r'(?i)\bmaterial\s+"([^"]+)"', text):
        name = match.group(1).strip().replace("\\", "/").lower().rstrip(suffixes)
        if not name:
            continue
        if not name.startswith("materials/"):
            name = "materials/" + name
        if not name.endswith(".vmt"):
            name += ".vmt"
        paths.add(name)
    return paths


def _short_module(path: str) -> str:
    return path.replace("/", "\\").rsplit("\\", 1)[-1].lower()


def inspect_minidump(path: Path) -> dict:
    """Read headers, modules, exception summary and OOM markers without executing the dump."""
    result = {
        "readable": False, "modules_count": 0, "third_party": [], "note": "",
        "exception_code": "", "exception_address": "", "exception_module": "",
        "oom_allocation": None, "heapsize_kb": 0,
    }
    try:
        with path.open("rb") as file:
            with mmap.mmap(file.fileno(), 0, access=mmap.ACCESS_READ) as data:
                if len(data) < 32 or data[:4] != b"MDMP":
                    result["note"] = "没有可识别的 MDMP 头。"
                    return result
                count, directory_rva = struct.unpack_from("<II", data, 8)
                if count > 4096 or directory_rva + count * 12 > len(data):
                    result["note"] = "转储目录不完整。"
                    return result
                streams: dict[int, tuple[int, int]] = {}
                for index in range(count):
                    kind, size, rva = struct.unpack_from("<III", data, directory_rva + index * 12)
                    if size and rva + size <= len(data):
                        streams[kind] = (rva, size)
                exception_address = 0
                if 6 in streams:
                    er, esize = streams[6]
                    if esize >= 168:
                        code, _flags = struct.unpack_from("<II", data, er + 8)
                        exception_address = struct.unpack_from("<Q", data, er + 24)[0]
                        result["exception_code"] = f"0x{code:08X}"
                        if exception_address:
                            result["exception_address"] = f"0x{exception_address:x}"
                oom = re.search(rb"OUT OF MEMORY!\s*attempted allocation size:\s*(\d+)", data, re.I)
                if oom:
                    result["oom_allocation"] = int(oom.group(1))
                heapsize = re.search(rb"-heapsize\s+(\d+)", data, re.I)
                if heapsize:
                    result["heapsize_kb"] = int(heapsize.group(1))
                if 4 not in streams:
                    result["note"] = "没有模块列表，无法检查已加载组件。"
                    return result
                rva, _size = streams[4]
                number = struct.unpack_from("<I", data, rva)[0]
                if number > 20000:
                    result["note"] = "模块列表长度异常。"
                    return result
                found: dict[str, str] = {}
                modules: list[tuple[int, int, str]] = []
                for index in range(number):
                    entry = rva + 4 + index * 108
                    if entry + 108 > len(data):
                        break
                    base, image_size = struct.unpack_from("<QI", data, entry)
                    name_rva = struct.unpack_from("<I", data, entry + 20)[0]
                    if name_rva + 4 > len(data):
                        continue
                    length = struct.unpack_from("<I", data, name_rva)[0]
                    if length > 1024 or name_rva + 4 + length > len(data):
                        continue
                    name = bytes(data[name_rva + 4:name_rva + 4 + length]).decode("utf-16-le", "replace")
                    low = _short_module(name)
                    full_path = name.lower()
                    modules.append((base, image_size, low))
                    label = None
                    if "gameoverlayrenderer" in low:
                        label = "Steam 游戏叠加层"
                    elif "nahimic" in full_path or "a-volute" in full_path:
                        label = "Nahimic 音效组件"
                    elif low.startswith("nvspcap") or "nvidia" in low:
                        label = "NVIDIA 叠加层或驱动组件"
                    elif any(token in low for token in ("obs", "rtss", "discord", "medal", "overwolf", "razer")):
                        label = low
                    if label:
                        found[label] = label
                result.update(readable=True, modules_count=number, third_party=list(found.values()))
                if exception_address:
                    for base, image_size, low in modules:
                        if base <= exception_address < base + max(image_size, 1):
                            result["exception_module"] = low
                            break
                if not found:
                    result["note"] = "可读取模块列表，没有识别到常见第三方叠加层/音效注入模块。"
                else:
                    result["note"] = "这些是非游戏自带组件，只是背景线索，不能说明它们导致了本次退出。"
                return result
    except (OSError, ValueError, struct.error) as exc:
        result["note"] = f"无法解析转储：{type(exc).__name__}。"
        return result


class CrashDiagnostics:
    def __init__(self, game_root: Path | str, manager_dir: Path | str, catalog_path: Path | str, cache_path: Path | str,
                 event_provider=None, steam_dump_dirs: list[Path | str] | None = None):
        self.game_root = Path(game_root)
        self.manager_dir = Path(manager_dir)
        self.catalog_path = Path(catalog_path)
        self.cache_path = Path(cache_path)
        self.event_provider = event_provider
        self.steam_dump_dirs = [Path(p) for p in steam_dump_dirs] if steam_dump_dirs is not None else None
        self._event_cache: tuple[float, list[dict], str] | None = None
        self.state_path = self.manager_dir / "diagnostics_state.json"
        self.lock = threading.RLock()
        stored = _read_json(self.state_path, {})
        if not isinstance(stored, dict) or stored.get("schema") != 1:
            stored = {}
        # Config baselines and dump caches belong to one bound game directory.
        # When the binding changes (for example after "更改游戏目录"), old
        # baselines must not be mixed with the new installation's crash dumps.
        # Legacy state without game_root is discarded conservatively as well.
        root_key = os.path.normcase(os.path.normpath(str(self.game_root)))
        stored_root = str(stored.get("game_root") or "").strip()
        same_root = bool(stored_root) and os.path.normcase(os.path.normpath(stored_root)) == root_key
        configs = stored.get("configs", []) if same_root else []
        dumps = stored.get("dumps", {}) if same_root else {}
        self.data = {
            "schema": 1,
            "game_root": str(self.game_root),
            "configs": configs if isinstance(configs, list) else [],
            "dumps": dumps if isinstance(dumps, dict) else {},
        }

    # ---------------------------------------------------------- config timeline
    def addonlist(self) -> dict[str, str]:
        path = self.game_root / "left4dead2" / "addonlist.txt"
        try:
            raw = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return {}
        return {name.lower(): value for name, value in re.findall(r'"([^"]+\.vpk)"\s+"([01])"', raw, re.I)}

    def _active_mods(self, state: dict) -> list[dict]:
        mods = []
        for scheme in state.get("schemes", []):
            for mod in scheme.get("mods", []):
                if mod.get("active"):
                    mods.append({"id": str(mod.get("id", "")), "title": mod.get("title", ""),
                                 "vpk_filename": mod.get("vpk_filename", ""), "scheme": scheme.get("key", ""),
                                 "game_enabled": bool(mod.get("game_enabled", mod.get("active", False)))})
        return sorted(mods, key=lambda m: m["vpk_filename"].lower())

    def observe(self, state: dict) -> dict:
        if not isinstance(state, dict) or state.get("app_id") != "l4d2-mod-manager":
            return {"recorded": False}
        mods = self._active_mods(state)
        signature = hashlib.sha256(json.dumps([state.get("mode"), state.get("active_key"), [(m["vpk_filename"], m["id"], m["scheme"], m["game_enabled"]) for m in mods]], ensure_ascii=False).encode("utf-8")).hexdigest()
        with self.lock:
            configs = self.data["configs"]
            if configs and configs[-1].get("signature") == signature:
                return {"recorded": False, "config_id": signature[:12], "recorded_at": configs[-1]["recorded_at"]}
            rec = {"signature": signature, "config_id": signature[:12], "recorded_at": _now(),
                   "timestamp": time.time(), "mode": state.get("mode"), "active_key": state.get("active_key"),
                   "base_key": state.get("base_key"), "active_vpk_count": len(mods),
                   "effective_vpk_count": sum(1 for m in mods if m["game_enabled"]), "active_mods": mods}
            configs.append(rec)
            self.data["configs"] = configs[-60:]
            self._save()
            return {"recorded": True, "config_id": rec["config_id"], "recorded_at": rec["recorded_at"]}

    def _save(self) -> None:
        try:
            self.manager_dir.mkdir(parents=True, exist_ok=True)
            temp = self.state_path.with_suffix(".tmp")
            temp.write_text(json.dumps(self.data, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(temp, self.state_path)
        except OSError:
            pass

    # --------------------------------------------------------------- crash files
    def _steam_dump_paths(self) -> list[Path]:
        if self.steam_dump_dirs is not None:
            return self.steam_dump_dirs
        try:
            from first_run import _steam_roots_from_registry
            roots = _steam_roots_from_registry()
        except Exception:
            roots = []
        paths: list[Path] = []
        seen: set[str] = set()
        for root, _label in roots:
            folder = Path(root) / "dumps"
            key = os.path.normcase(os.path.normpath(str(folder)))
            if key not in seen:
                seen.add(key)
                paths.append(folder)
        return paths

    def dumps(self) -> tuple[list[dict], int]:
        items = []
        failed = 0
        name_re = re.compile(r"^left4dead2_(assert|crash)_(\d{14})_(\d+)\.mdmp$", re.I)
        try:
            files = list(self.game_root.glob("*.mdmp"))
        except OSError:
            files = []
        for path in files:
            match = name_re.match(path.name)
            if not match:
                if path.name.lower().startswith("(failed)left4dead2"):
                    failed += 1
                continue
            try:
                stat = path.stat()
            except OSError:
                continue
            if stat.st_size <= 0:
                failed += 1
                continue
            try:
                stamp = datetime.strptime(match.group(2), "%Y%m%d%H%M%S")
                epoch = stamp.timestamp()
            except ValueError:
                continue
            items.append({"name": path.name, "kind": match.group(1).lower(), "timestamp": epoch,
                          "time": stamp.isoformat(sep=" ", timespec="seconds"), "size": stat.st_size,
                          "mtime_ns": stat.st_mtime_ns, "_path": str(path), "source": "game"})
        steam_re = re.compile(r"^crash_left4dead2\.exe_(\d{14})_(\d+)\.dmp$", re.I)
        for folder in self._steam_dump_paths():
            try:
                if not folder.is_dir():
                    continue
                files = list(folder.glob("crash_left4dead2.exe_*.dmp"))
            except OSError:
                continue
            for path in files:
                match = steam_re.match(path.name)
                if not match:
                    continue
                try:
                    stat = path.stat()
                except OSError:
                    continue
                if stat.st_size <= 0:
                    continue
                try:
                    stamp = datetime.strptime(match.group(1), "%Y%m%d%H%M%S")
                    epoch = stamp.timestamp()
                except ValueError:
                    continue
                items.append({"name": path.name, "kind": "crash", "timestamp": epoch,
                              "time": stamp.isoformat(sep=" ", timespec="seconds"), "size": stat.st_size,
                              "mtime_ns": stat.st_mtime_ns, "_path": str(path), "source": "steam"})
        # A crash can produce both a game .mdmp and a Steam .dmp. Prefer the
        # game dump for the same second because it carries the fuller context;
        # a 0-byte (failed) game dump is already absent, so Steam covers it.
        # Game dumps win on a same-second collision; Steam fills timestamps the
        # game did not leave a dump for (for example a 0-byte "(failed)" file).
        game_items = {item["timestamp"]: item for item in items if item.get("source") == "game"}
        steam_items = {item["timestamp"]: item for item in items if item.get("source") == "steam"}
        merged = {**steam_items, **game_items}
        items = sorted(merged.values(), key=lambda d: d["timestamp"], reverse=True)
        return items, failed

    def _dump_context(self, item: dict) -> dict:
        key = f"v3|{item['name']}|{item['size']}|{item['mtime_ns']}"
        with self.lock:
            cached = self.data["dumps"].get(key)
        if not cached:
            cached = inspect_minidump(Path(item["_path"]))
            with self.lock:
                self.data["dumps"][key] = cached
                if len(self.data["dumps"]) > 30:
                    self.data["dumps"] = dict(list(self.data["dumps"].items())[-30:])
                self._save()
        return cached

    # -------------------------------------------------------------- risk profile
    def _profiles(self, active_mods: list[dict]) -> dict[str, dict]:
        catalog = _read_json(self.catalog_path, {})
        cache_all = _read_json(self.cache_path, {})
        cache = cache_all.get("vpk", {}) if isinstance(cache_all, dict) else {}
        by_id: dict[str, dict] = {}
        for scheme in catalog.get("schemes", []):
            for mod in scheme.get("mods", []):
                by_id[str(mod.get("id", ""))] = mod
        profiles = {}
        for active in active_mods:
            mod = by_id.get(active["id"], {})
            fingerprint = next((f.get("sha256") for f in mod.get("files", []) if f.get("kind") == "vpk"), None)
            info = cache.get(fingerprint, {}) if fingerprint else {}
            entries = info.get("entries", {}) if isinstance(info, dict) else {}
            names: set[str] = set()
            m = {"particles": 0, "maps": 0, "vscripts": 0, "scripts": 0, "models": 0, "materials": 0, "sounds": 0, "entries": len(entries)}
            for name in entries:
                low = name.lower().replace("\\", "/").lstrip("/")
                names.add(low)
                if low.endswith(".pcf") or low.startswith("particles/"):
                    m["particles"] += 1
                if low.startswith("maps/") and low.endswith(".bsp"):
                    m["maps"] += 1
                if low.startswith("scripts/vscripts/") or low.endswith(".nut"):
                    m["vscripts"] += 1
                elif low.startswith("scripts/") and low.endswith(".txt"):
                    m["scripts"] += 1
                if low.startswith("models/"):
                    m["models"] += 1
                if low.startswith("materials/"):
                    m["materials"] += 1
                if low.startswith("sound/"):
                    m["sounds"] += 1
            m["_entry_names"] = frozenset(names)
            profiles[active["id"]] = m
        return profiles

    @staticmethod
    def _score(category: str, metric: dict) -> tuple[float, list[str]]:
        reasons: list[str] = []
        score = 0.0
        if category == "entity":
            score = metric["particles"] * 8 + metric["maps"] * 14 + metric["vscripts"] * 3 + metric["scripts"] * 0.25
            if metric["particles"]:
                reasons.append(f"{metric['particles']} 个粒子资源（.pcf/particles）")
            if metric["maps"]:
                reasons.append(f"{metric['maps']} 张自定义地图（.bsp）")
            if metric["vscripts"]:
                reasons.append(f"{metric['vscripts']} 个 VScript 资源")
            if metric["scripts"]:
                reasons.append(f"{metric['scripts']} 个脚本文本")
        elif category == "model_material":
            score = metric["models"] * 0.05 + metric["materials"] * 0.005
            if metric["models"]:
                reasons.append(f"{metric['models']} 个模型目录文件")
            if metric["materials"]:
                reasons.append(f"{metric['materials']} 个材质目录文件")
        elif category == "script":
            score = metric["vscripts"] * 20 + metric["scripts"] * 2
            if metric["vscripts"]:
                reasons.append(f"{metric['vscripts']} 个 VScript 资源")
            if metric["scripts"]:
                reasons.append(f"{metric['scripts']} 个脚本文本")
        elif category == "audio":
            score = metric["sounds"] * 0.02
            if metric["sounds"]:
                reasons.append(f"{metric['sounds']} 个声音目录文件")
        elif category == "graphics":
            score = metric["materials"] * 0.01 + metric["particles"] * 4 + metric["models"] * 0.03
            if metric["materials"]:
                reasons.append(f"{metric['materials']} 个材质目录文件")
            if metric["particles"]:
                reasons.append(f"{metric['particles']} 个粒子资源")
            if metric["models"]:
                reasons.append(f"{metric['models']} 个模型目录文件")
        return score, reasons

    def _exact_suspects(self, text: str, active_mods: list[dict]) -> list[dict]:
        lowered = text.casefold()
        found = []
        for mod in active_mods:
            needles = [str(mod["id"]), str(mod["vpk_filename"])]
            title = (mod.get("title") or "").strip()
            if len(title) >= 5:
                needles.append(title)
            hit = next((n for n in needles if n and n.casefold() in lowered), None)
            if hit:
                line = next((raw.strip() for raw in text.splitlines() if hit.casefold() in raw.casefold()), "")
                found.append({**mod, "confidence": "strong", "score": 100,
                              "reasons": [f"报错文本直接包含该活跃模组标识：{hit}" + (f"（{line[:180]}）" if line else "")]})
        return found

    def _material_suspects(self, text: str, active_mods: list[dict],
                           profiles: dict[str, dict]) -> tuple[list[dict], set[str]]:
        paths = material_error_paths(text)
        if not paths:
            return [], paths
        scored: list[tuple[int, dict]] = []
        for mod in active_mods:
            entries = profiles.get(mod["id"], {}).get("_entry_names", frozenset())
            matched = sorted(paths & entries)
            if not matched:
                continue
            shown = "、".join(matched[:6])
            more = f" 等共 {len(matched)} 个" if len(matched) > 6 else ""
            scored.append((len(matched), {**mod, "confidence": "material", "score": 100,
                                          "reasons": [f"日志报错材质存在于该活跃模组的 VPK：{shown}{more}"]}))
        scored.sort(key=lambda pair: (-pair[0], pair[1]["id"]))
        return [item for _count, item in scored], paths

    def _evidence_text(self, text: str, active_mods: list[dict], profiles: dict[str, dict]) -> dict:
        exact = self._exact_suspects(text, active_mods)
        rule = classify_text(text)
        material, paths = self._material_suspects(text, active_mods, profiles)
        if exact:
            merged: dict[str, dict] = {item["id"]: item for item in exact}
            for item in material:
                if item["id"] in merged:
                    for reason in item["reasons"]:
                        if reason not in merged[item["id"]]["reasons"]:
                            merged[item["id"]]["reasons"].append(reason)
                else:
                    merged[item["id"]] = item
            suspects = list(merged.values())
            parts = []
            if rule:
                parts.append(f"匹配到错误特征「{rule['label']}」")
            parts.append(f"报错文本直接点名了 {len(exact)} 个活跃模组")
            if material:
                parts.append(f"另有 {len(material)} 个活跃模组提供日志报错的材质路径（VMT）")
            result = {
                "quality": "strong", "category": "named_in_error",
                "label": rule["label"] if rule else "报错直接点名了模组",
                "summary": "；".join(parts) + "。直接点名和路径命中都比资源数量排序更强，但仍需停用复测；同时留意 OOM、驱动或叠加层等独立线索。",
                "explanation": ((rule["explanation"] + " ") if rule else "") +
                               "报错文本直接提到了这些活跃模组的编号、文件名或标题，请核对原始报错行后按方案处理；同名标题可能被其他内容偶然提及，因此路径命中与复测仍很重要。",
                "suspects": suspects,
            }
            if rule:
                result.update(matched=rule["matched"], excerpt=rule["excerpt"])
            return result
        if material:
            if rule:
                lead = f"匹配到错误特征「{rule['label']}」；日志出现 {len(paths)} 个报错材质路径，其中 {len(material)} 个属于当前活跃模组。"
                category, label = rule["id"], rule["label"]
            else:
                lead = f"日志出现 {len(paths)} 个报错材质路径，其中 {len(material)} 个属于当前活跃模组。"
                category, label = "material_path", "材质报错路径命中活跃模组"
            result = {
                "quality": "path", "category": category, "label": label,
                "summary": lead + "下方按日志路径精确命中列出，请优先停用这些模组后复测；路径命中只证明该 VPK 提供了报错文件，不等于已证明它是唯一根因。",
                "explanation": ((rule["explanation"] + " ") if rule else "") +
                               "材质路径匹配比按资源数量猜测更强，但仍需通过停用/恢复复测确认；同时要处理转储和日志中独立出现的 OOM、驱动或叠加层线索。",
                "suspects": material,
            }
            if rule:
                result.update(matched=rule["matched"], excerpt=rule["excerpt"])
            return result
        if not rule:
            return {"quality": "none", "category": "unknown", "label": "未匹配到已知报错特征",
                    "summary": "没有可用的特征映射，因此不会自动把任何模组列为冲突。可复制完整报错/堆栈，或使用无模组基线复测。",
                    "explanation": "未知报错不等于不是模组问题，只是当前证据不足以指出是哪一个。", "suspects": []}
        suspects = []
        for category in rule["categories"]:
            for mod in active_mods:
                score, reasons = self._score(category, profiles[mod["id"]])
                if score > 0 and reasons:
                    suspects.append({**mod, "confidence": "heuristic", "score": round(score, 2), "reasons": reasons})
        merged: dict[str, dict] = {}
        for item in suspects:
            if item["id"] in merged:
                merged[item["id"]]["score"] += item["score"]
                for reason in item["reasons"]:
                    if reason not in merged[item["id"]]["reasons"]:
                        merged[item["id"]]["reasons"].append(reason)
            else:
                merged[item["id"]] = item
        suspects = sorted(merged.values(), key=lambda s: s["score"], reverse=True)[:8]
        for item in suspects:
            item["score"] = min(95, round(100 * item["score"] / max(suspects[0]["score"], 1))) if suspects else 0
        if rule["categories"]:
            summary = ("匹配到错误特征；下方是按活跃模组中同类资源数量排列的嫌疑，不是已证实的根因。"
                       if suspects else "匹配到错误特征，但活跃模组中没有明显的同类资源可列。不能据此关闭任何模组，请做基线复测。")
        else:
            summary = "匹配到通用断言，但无法从这句话可靠映射到某个模组，因此不生成点名嫌疑。"
        return {"quality": "heuristic" if suspects else "insufficient", "category": rule["id"], "label": rule["label"],
                "summary": summary, "explanation": rule["explanation"], "matched": rule["matched"], "excerpt": rule["excerpt"],
                "suspects": suspects}

    # ------------------------------------------------------- automatic evidence
    def _query_windows_events(self) -> list[dict]:
        if os.name != "nt":
            raise OSError("Windows 事件日志仅 Windows 可用")
        script = (
            "[Console]::OutputEncoding=[System.Text.UTF8Encoding]::new($false);$OutputEncoding=[Console]::OutputEncoding;"
            "$ErrorActionPreference='Stop';"
            "$rows=@(Get-WinEvent -FilterHashtable @{LogName='Application';Id=1000,1001,1002,1003,1004;StartTime=(Get-Date).AddDays(-30)} -ErrorAction Stop | "
            "Where-Object {$_.Message -match '(?i)left4dead2|Left 4 Dead 2'} | Select-Object -First 20);"
            "if($rows.Count -eq 0){Write-Output '[]'}else{"
            "$out=@($rows | ForEach-Object {[pscustomobject]@{time=$_.TimeCreated.ToString('o');id=[int]$_.Id;provider=[string]$_.ProviderName;message=[string]$_.Message}});"
            "ConvertTo-Json -InputObject $out -Compress -Depth 4}"
        )
        proc = subprocess.run(
            ["powershell.exe", "-NoLogo", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", script],
            capture_output=True, timeout=20, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if proc.returncode != 0:
            error = proc.stderr.decode("utf-8", "replace").strip().splitlines()
            raise OSError(error[-1][:200] if error else "PowerShell 事件查询失败")
        raw = proc.stdout.decode("utf-8-sig", "replace").strip() or "[]"
        data = json.loads(raw)
        if isinstance(data, dict):
            data = [data]
        return data if isinstance(data, list) else []

    def _events(self, force: bool = False) -> tuple[list[dict], str]:
        now = time.monotonic()
        if self._event_cache and not force and now - self._event_cache[0] < 30:
            return self._event_cache[1], self._event_cache[2]
        try:
            rows = self.event_provider() if self.event_provider else self._query_windows_events()
            self._event_cache = (now, list(rows or []), "")
            return self._event_cache[1], ""
        except Exception as exc:
            message = str(exc) if isinstance(exc, (OSError, ValueError)) else type(exc).__name__
            self._event_cache = (now, [], message[:200])
            return [], message

    def _scan_local_logs(self) -> tuple[list[dict], int, int]:
        items: list[dict] = []
        scanned = 0
        skipped = 0
        seen: set[Path] = set()
        candidates: list[tuple[Path, str]] = []
        game_dirs = [self.game_root, self.game_root / "left4dead2"]
        for folder in game_dirs:
            try:
                for path in folder.iterdir():
                    if path.is_file() and path.suffix.lower() in {".log", ".txt"} and re.search(r"(?i)crash|error|console|assert|traceback|debug|\.log$", path.name):
                        candidates.append((path, "game"))
            except OSError:
                continue
        for folder in [self.game_root / "logs", self.game_root / "left4dead2" / "logs",
                       self.game_root / "left4dead2" / "crashlogs", self.game_root / "left4dead2" / "log"]:
            try:
                if folder.is_dir():
                    for path in folder.rglob("*"):
                        if path.is_file() and path.suffix.lower() in {".log", ".txt", ".wer"} and len(candidates) < 120:
                            candidates.append((path, "game"))
            except OSError:
                continue
        for base in (os.environ.get("ProgramData", r"C:\ProgramData"),):
            for name in ("ReportArchive", "ReportQueue"):
                root = Path(base) / "Microsoft" / "Windows" / "WER" / name
                try:
                    dirs = [d for d in root.iterdir() if d.is_dir() and "left4dead2" in d.name.lower()]
                except OSError:
                    continue
                for directory in dirs[:20]:
                    wer = directory / "Report.wer"
                    try:
                        stat = wer.stat()
                    except OSError:
                        skipped += 1
                        continue
                    candidates.append((wer, "wer"))
                    scanned += 1
        for path, origin in candidates:
            try:
                resolved = path.resolve()
                if resolved in seen or not resolved.is_file():
                    continue
                seen.add(resolved)
                stat = resolved.stat()
                if stat.st_size <= 0 or stat.st_size > 4 * 1024 * 1024:
                    continue
                raw = resolved.read_bytes()
                if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
                    text = raw.decode("utf-16", "replace")
                else:
                    try:
                        text = raw.decode("utf-8-sig")
                    except UnicodeDecodeError:
                        text = raw.decode("gb18030", "replace")
                text = text.strip()
                if not text:
                    continue
                scanned += 1
                eligible = bool(re.search(
                    r"(?i)ED_Alloc|assert|fatal|error|exception|crash|failed|0xc000|host_error|traceback|access violation|"
                    r"SCRIPT ERROR|KeyValues|RecursiveLoadFromBuffer|got EOF instead of keyname|unknown shader|proxy|"
                    r"E_OUTOFMEMORY|OUT OF MEMORY|CreateD3DTexture|D3DERR|Unable to load", text))
                kind = "wer_report" if origin == "wer" else ("error_log" if eligible else "text_log")
                label = "WER 崩溃报告" if origin == "wer" else ("游戏文本日志（含错误线索）" if eligible else "游戏文本日志（未见报错关键词）")
                items.append({"id": f"file:{resolved}", "source": "wer" if origin == "wer" else "local_log",
                              "name": resolved.name, "time": datetime.fromtimestamp(stat.st_mtime).isoformat(timespec="seconds"),
                              "timestamp": stat.st_mtime, "kind": kind, "label": label, "eligible": eligible,
                              "text": _clip_log_text(text), "summary": re.sub(r"\s+", " ", text[-900:]).strip()[:280]})
            except OSError:
                skipped += 1
        return items, scanned, skipped

    def collect_auto_logs(self, force: bool = False) -> dict:
        events, event_error = self._events(force)
        items = []
        for index, event in enumerate(events):
            try:
                ident = int(event.get("id") or 0)
            except (TypeError, ValueError):
                ident = 0
            message = str(event.get("message") or "").strip()[:20000]
            if not message:
                continue
            stamp_raw = str(event.get("time") or "")
            try:
                stamp = datetime.fromisoformat(stamp_raw.replace("Z", "+00:00")).timestamp()
            except ValueError:
                stamp = time.time()
            upper = message.upper()
            leak = "RADAR_PRE_LEAK" in upper or "RESOURCE_LEAK" in upper or "资源泄漏" in message
            crash = bool(re.search(r"(?i)FAULTING APPLICATION|APPCRASH|EXCEPTION CODE|0XC000|FAULTING MODULE|错误模块|异常代码", message))
            eligible = bool((ident in {1000, 1002} or crash) and not leak)
            if leak:
                kind, label = "resource_leak", "资源泄漏监控（非崩溃）"
            elif eligible:
                kind, label = "windows_crash", "Windows 应用崩溃事件"
            else:
                kind, label = "windows_event", "Windows 错误报告事件"
            items.append({"id": f"event:{ident}:{stamp_raw}", "source": "windows_event",
                          "name": f"{event.get('provider') or 'Windows'} · 事件 {ident}", "time": stamp_raw,
                          "timestamp": stamp, "kind": kind, "label": label, "eligible": eligible,
                          "text": message, "summary": re.sub(r"\s+", " ", message)[:300]})
        files, scanned, skipped = self._scan_local_logs()
        items.extend(files)
        items.sort(key=lambda item: float(item.get("timestamp") or 0), reverse=True)
        # Prefer a recognisable error signature; otherwise newest eligible crash log/event.
        eligible_items = [item for item in items if item.get("eligible")]
        recognised = [item for item in eligible_items if classify_text(item["text"])]
        selected = recognised[0] if recognised else (eligible_items[0] if eligible_items else None)
        for item in items:
            item["selected"] = bool(selected and item["id"] == selected["id"])
            rule = classify_text(item["text"])
            item["classification"] = rule["label"] if rule else ""
        return {"items": items, "selected_id": selected["id"] if selected else None, "used": bool(selected),
                "windows_error": event_error, "local_files_scanned": scanned, "wer_skipped": skipped,
                "summary": f"检索到 {len(events)} 条与 L4D2 相关的 Windows 事件、{len(files)} 个本地文本日志/WER 报告；其中 {len(eligible_items)} 条可用于自动分析。",
                "checked_at": _now()}

    # -------------------------------------------------------------------- report
    def diagnose(self, state: dict, text: str = "", dump_name: str | None = None, max_text: int = 60000,
                 force_scan: bool = False) -> dict:
        self.observe(state)
        raw_text = str(text or "")
        manual_text = bool(raw_text.strip())
        # Keep both ends of a large pasted/imported log; engine failures and
        # the final material errors are usually in the tail.
        text = _clip_log_text(raw_text, max_text) if manual_text else ""
        auto_scan = self.collect_auto_logs(force_scan)
        selected_auto = next((item for item in auto_scan["items"] if item["selected"]), None)
        auto_used = False
        if not manual_text and selected_auto:
            text = selected_auto["text"]
            auto_used = True
        auto_scan["used"] = auto_used
        auto_scan["manual_text"] = manual_text
        active_mods = self._active_mods(state)
        addon_flags = self.addonlist()
        disabled = [mod for mod in active_mods if addon_flags.get(mod["vpk_filename"].lower()) == "0"]
        missing_flags = [mod for mod in active_mods if mod["vpk_filename"].lower() not in addon_flags]
        # addonlist value 0 means the file is present on disk but disabled for
        # the game, so never rank it as a suspected loaded mod.
        loaded_mods = [mod for mod in active_mods if addon_flags.get(mod["vpk_filename"].lower()) != "0"]
        profiles = self._profiles(loaded_mods)
        evidence = self._evidence_text(text, loaded_mods, profiles)
        items, failed = self.dumps()
        selected = next((d for d in items if d["name"] == dump_name), items[0] if items else None)
        warnings: list[str] = []
        dump_info = None
        with self.lock:
            configs = list(self.data["configs"])
        current_rec = configs[-1] if configs else None
        if selected:
            context = self._dump_context(selected)
            prior = [r for r in configs if float(r.get("timestamp", 0)) <= selected["timestamp"] + 1.0]
            if not prior:
                link, link_text = "before_baseline", "早于诊断基线，不能与当前模组对应；需要复现一次新崩溃再排查。"
                warnings.append("最新转储早于本排查功能的配置记录基线，是旧配置/旧时段的证据，不能拿来归因当前方案。")
            else:
                recorded = prior[-1]
                if current_rec and recorded.get("signature") == current_rec.get("signature"):
                    link, link_text = "current_config", "转储产生后、最近一次配置记录与当前一致；只能说明是在这套模组下发生的，尚不能定位模组。"
                else:
                    link, link_text = "older_config", "转储对应的配置与当前不同；应按当时的模组集合做复测。"
                    warnings.append("最新转储对应的是较早的模组配置，不是当前的启用集合。")
            if context.get("third_party"):
                warnings.append("转储加载了第三方组件：" + "、".join(context["third_party"]) + "。它们也可能造成闪退，不能只看模组。")
            if context.get("oom_allocation"):
                warnings.append(f"转储记录了内存分配失败：attempted allocation size {context['oom_allocation']} 字节。这是进程内存/地址空间压力的直接线索，不能据此定位单一模组。")
            if int(context.get("heapsize_kb") or 0) >= 4000000:
                warnings.append(f"转储对应的启动参数包含 -heapsize {context['heapsize_kb']}；对 32 位 L4D2 这是过高的堆预留，会压缩可用地址空间，建议从 Steam 启动项移除。")
            dump_info = {**{k: selected[k] for k in ("name", "kind", "time", "size")},
                         "source": selected.get("source", "game"),
                         "readable": context.get("readable"), "modules_count": context.get("modules_count", 0),
                         "third_party": context.get("third_party", []), "note": context.get("note", ""),
                         "exception_code": context.get("exception_code", ""),
                         "exception_address": context.get("exception_address", ""),
                         "exception_module": context.get("exception_module", ""),
                         "oom_allocation": context.get("oom_allocation"),
                         "heapsize_kb": context.get("heapsize_kb", 0),
                         "config_link": link, "config_link_text": link_text}
            if selected["timestamp"] < time.time() - 86400:
                warnings.append("最新转储已超过24小时，请以刚刚复现的新报错为准。")
        if auto_used:
            warnings.insert(0, f"已自动采用本机证据：{selected_auto['label']}（{selected_auto['name']}）。你仍可粘贴/导入其他日志覆盖自动结果。")
        elif not manual_text:
            warnings.append("未提供报错文本，且本机未检索到可用于分析的 L4D2 崩溃文本日志；.mdmp 是二进制转储，不会未经证据生成模组嫌疑。可粘贴或导入日志。")

        addon_info = {"present": bool(addon_flags), "enabled_count": sum(1 for m in active_mods if addon_flags.get(m["vpk_filename"].lower()) == "1"),
                      "disabled_count": len(disabled), "disabled": disabled, "missing_count": len(missing_flags),
                      "note": ""}
        if disabled:
            addon_info["note"] = "这些 VPK 在 addons 顶层，但游戏 addonlist.txt 把启用值记为 0；游戏可能不会加载它们。管理器把它们算作已启用是文件层面的统计，不代表游戏内确实开启。下面的报错嫌疑只在未被标 0 的模组中筛选。"
            warnings.append(f"启用状态不一致：addonlist.txt 把 {len(disabled)} 个已放入的模组标为 0（禁用）。")

        suspects = evidence.get("suspects", [])
        suspect_ids = {s["id"] for s in suspects}
        recommendations = []
        concrete_mods = [
            {"id": s["id"], "title": s.get("title", ""), "vpk_filename": s.get("vpk_filename", "")}
            for s in suspects if s.get("confidence") in {"strong", "material"}
        ]
        if concrete_mods:
            recommendations.append({
                "id": "disable_suspects",
                "title": f"仅关闭本次报错模组（{len(concrete_mods)} 个）",
                "action": "disable_selected",
                "payload": {"ids": [m["id"] for m in concrete_mods]},
                "tone": "primary",
                "removes": concrete_mods,
                "targets": concrete_mods,
                "target_label": "将关闭的报错模组",
                "description": (
                    f"只停用日志已直接点名或材质路径命中的 {len(concrete_mods)} 个活跃模组，"
                    f"其余仍在 addons 的模组保持不动；不包含仅按资源类型排序的“仅嫌疑”项。"
                    f"请完全退出游戏后再执行；停用后先测试这几个模组的变化。"
                    f"如果仍闪退，再使用“全部停用”做干净基线。"
                ),
            })
        active_theme = state.get("active_key") if state.get("mode") == "active" and state.get("active_key") and state.get("active_key") != state.get("base_key") else None
        if active_theme:
            theme = next((s for s in state.get("schemes", []) if s.get("key") == active_theme), None)
            theme_mods = [{"id": str(m["id"]), "title": m.get("title", ""), "vpk_filename": m.get("vpk_filename", "")} for m in (theme or {}).get("mods", [])]
            targets = [m for m in theme_mods if m["id"] in suspect_ids]
            remaining = [m for m in suspects if m.get("scheme") != active_theme]
            recommendations.append({"id": "base_only", "title": f"只保留通用底座，关闭主题{active_theme}", "action": "activate", "payload": {"key": state.get("base_key", "通用")},
                                    "tone": "primary", "removes": theme_mods, "targets": targets, "remaining_risk": [m["id"] for m in remaining],
                                    "description": f"把主题{active_theme}的 {len(theme_mods)} 个专属模组移回方案库，{state.get('base_scheme_mod_count', 26)} 个通用底座原地保留。只关闭主题{active_theme}，不会删除模组。" +
                                                   (f" 其中命中本次嫌疑 {len(targets)} 个。" if targets else " 这个动作会关闭整套主题，并不能保证通用底座里的模组没问题。")})
        if state.get("active_vpk_count", 0) > 0:
            recommendations.append({"id": "all_off", "title": "全部停用模组，做干净基线复测", "action": "disable", "payload": {},
                                    "tone": "baseline", "removes": [{"id": m["id"], "title": m["title"], "vpk_filename": m["vpk_filename"]} for m in active_mods],
                                    "description": "把当前全部模组移回方案库。请完全退出游戏后再执行；然后不启用任何模组进一次联机。若仍闪退，就不应继续关模组，而要排查游戏完整性、Nahimic、NVIDIA、Steam 叠加层或驱动。"})
        if not recommendations:
            recommendations.append({"id": "none", "title": "当前没有可停用的模组", "action": "none", "payload": {}, "description": "当前未启用任何模组；如果仍闪退，请按非模组故障排查。", "tone": "muted"})
        # Prefer a baseline first when nothing specific can be attributed; otherwise
        # suggest the narrower theme-off test first.
        recommended = "all_off" if evidence["quality"] in {"none", "insufficient"} else (recommendations[0]["id"] if recommendations else "none")
        if recommended == "base_only" and any(s["scheme"] == state.get("base_key") for s in suspects) and not any(s["scheme"] == active_theme for s in suspects):
            recommended = "all_off"
        active_key = state.get("active_key")
        theme_rec = next((s for s in state.get("schemes", []) if s.get("key") == active_key), None)
        label = ("未启用（OFF）" if state.get("mode") == "off" else
                 ("仅通用底座" if state.get("mode") == "active" and active_key == state.get("base_key") else
                  (f"通用底座 + {theme_rec.get('folder', active_key)}" if state.get("mode") == "active" and theme_rec else
                   (f"自定义启用（{state.get('effective_vpk_count', len(loaded_mods))} 个实际启用）" if state.get("mode") in {"custom", "mixed"} and active_mods else
                    (active_key or "未启用")))))
        config = {"mode": state.get("mode"), "active_key": state.get("active_key"), "base_key": state.get("base_key"),
                  "label": label,
                  "active_vpk_count": len(active_mods), "effective_vpk_count": len(loaded_mods), "game_running": bool(state.get("game_running")),
                  "blocking": bool(state.get("blocking")), "recorded_at": (current_rec or {}).get("recorded_at"),
                  "baseline_count": len(configs)}
        return {"generated_at": _now(), "game_root": str(self.game_root),
                "config": config, "addonlist": addon_info, "auto_scan": auto_scan,
                "text_source": "manual" if manual_text else ("auto" if auto_used else "none"),
                "dumps": {"count": len(items), "failed_count": failed, "latest": dump_info,
                          "available": [{k: d[k] for k in ("name", "kind", "time", "size", "source")} for d in items[:8]]},
                "evidence": evidence, "warnings": warnings,
                "recommendations": recommendations, "recommended_id": recommended}
