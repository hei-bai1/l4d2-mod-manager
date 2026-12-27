"""First-run detection and empty catalog initialization for fresh installations."""

from __future__ import annotations

import json
import os
import re
from datetime import datetime
from pathlib import Path

from local_mods import README_TEXT


class SetupError(Exception):
    def __init__(self, message: str, code: str = "SETUP_ERROR"):
        super().__init__(message)
        self.message = message
        self.code = code


def _candidate(path: Path, source: str) -> dict | None:
    path = path.expanduser()
    addons = path / "left4dead2" / "addons"
    if not (path / "left4dead2").is_dir() or not (addons.is_dir() or (path / "left4dead2" / "left4dead2.exe").is_file()):
        return None
    return {"found": True, "game_root": str(path.resolve()), "addons_root": str(addons.resolve()), "source": source,
            "addons_exists": addons.is_dir()}


def detect_l4d2() -> dict:
    """Find L4D2 from Steam registry/VDF/common locations without writes."""
    candidates: list[tuple[Path, str]] = []
    steam_roots: list[tuple[Path, str]] = []
    if os.name == "nt":
        try:
            import winreg  # type: ignore
            for hive, view, label in ((winreg.HKEY_CURRENT_USER, "HKCU", "Steam 注册表"), (winreg.HKEY_LOCAL_MACHINE, "HKLM", "Steam 注册表")):
                try:
                    with winreg.OpenKey(hive, r"Software\Valve\Steam") as key:
                        value, _ = winreg.QueryValueEx(key, "SteamPath")
                        if value:
                            steam_roots.append((Path(str(value)), label))
                except OSError:
                    pass
        except ImportError:
            pass
    for root, label in steam_roots:
        candidates.append((root / "steamapps" / "common" / "Left 4 Dead 2", label))
        vdf = root / "steamapps" / "libraryfolders.vdf"
        try:
            text = vdf.read_text(encoding="utf-8", errors="replace")
            for match in re.finditer(r'"path"\s+"([^"]+)"', text):
                library = Path(match.group(1).replace("\\\\", "\\"))
                candidates.append((library / "steamapps" / "common" / "Left 4 Dead 2", "Steam 库配置"))
        except OSError:
            pass
    for variable in ("ProgramFiles(x86)", "ProgramFiles"):
        base = os.environ.get(variable)
        if base:
            candidates.append((Path(base) / "Steam" / "steamapps" / "common" / "Left 4 Dead 2", "Steam 默认安装位置"))
    for letter in ("C", "D", "E", "F", "G", "H"):
        for folder in ("SteamLibrary", "Steam", "Games", "游戏"):
            candidates.append((Path(f"{letter}:/") / folder / "steamapps" / "common" / "Left 4 Dead 2", "常见 Steam 库位置"))
    seen = set()
    for path, source in candidates:
        key = os.path.normcase(os.path.normpath(str(path)))
        if key in seen:
            continue
        seen.add(key)
        found = _candidate(path, source)
        if found:
            return found
    return {"found": False, "game_root": "", "addons_root": "", "source": "", "addons_exists": False}


def _absolute(raw: str, label: str) -> Path:
    value = str(raw or "").strip().strip('"')
    if not value:
        raise SetupError(f"请填写{label}。", "BAD_PATH")
    path = Path(os.path.expandvars(os.path.expanduser(value)))
    if not path.is_absolute():
        raise SetupError(f"{label}必须是绝对路径：{value}", "BAD_PATH")
    return path.resolve(strict=False)


def _overlap(a: Path, b: Path) -> bool:
    na, nb = os.path.normcase(os.path.normpath(str(a))), os.path.normcase(os.path.normpath(str(b)))
    try:
        return os.path.commonpath([na, nb]) in {na, nb}
    except ValueError:
        return False


def create_initial_catalog(manager_dir: Path | str, catalog_path: Path | str, game_root: str,
                           library_root: str = "", inbox_path: str = "") -> dict:
    """Validate user-selected paths and create an empty, portable catalog."""
    manager = Path(manager_dir).resolve()
    catalog_path = Path(catalog_path).resolve()
    if catalog_path.exists():
        raise SetupError("管理器已经初始化过。为避免覆盖现有方案目录，不会重新初始化。", "ALREADY_INITIALIZED")
    root = _absolute(game_root, "L4D2 游戏根目录")
    if root.name.lower() == "left4dead2" and (root / "addons").is_dir():
        root = root.parent
    if root.name.lower() == "addons" and root.parent.name.lower() == "left4dead2":
        root = root.parent.parent
    game_dir = root / "left4dead2"
    addons = game_dir / "addons"
    if not game_dir.is_dir() or not ((game_dir / "left4dead2.exe").is_file() or addons.is_dir()):
        raise SetupError("没有在所选目录找到 Left 4 Dead 2。请填写包含 left4dead2 文件夹的游戏根目录，例如 …\\steamapps\\common\\Left 4 Dead 2。", "GAME_NOT_FOUND")
    try:
        addons.mkdir(exist_ok=True)
    except OSError as exc:
        raise SetupError(f"无法访问游戏 addons 目录：{exc}", "ADDONS_UNWRITABLE") from exc
    library = _absolute(library_root, "模组方案库目录") if str(library_root or "").strip() else root / "L4D2模组方案库"
    inbox = _absolute(inbox_path, "下载/收件目录") if str(inbox_path or "").strip() else root / "L4D2新模组待导入"
    if _overlap(library, addons) or _overlap(inbox, addons):
        raise SetupError("方案库或收件目录不能位于 addons 内，也不能包含 addons。", "BAD_PATH")
    if _overlap(library, inbox) or library == inbox:
        raise SetupError("方案库目录与下载/收件目录必须是两个独立的文件夹，不能相同或互相包含。", "BAD_PATH")
    if _overlap(library, manager) or _overlap(inbox, manager):
        raise SetupError("方案库和收件目录不能与管理器程序目录重叠。", "BAD_PATH")
    try:
        library.mkdir(parents=True, exist_ok=True)
        (library / "通用模组").mkdir(exist_ok=True)
        inbox.mkdir(parents=True, exist_ok=True)
        readme = inbox / "使用说明.txt"
        if not readme.exists():
            readme.write_text(README_TEXT, encoding="utf-8-sig")
    except OSError as exc:
        raise SetupError(f"无法创建所选目录，请选择有写入权限的位置：{exc}", "PATH_CREATE_FAILED") from exc
    catalog = {
        "schema": 2, "app_id": "l4d2-mod-manager", "auto_generated": True,
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "addons_root": str(addons), "library_root": str(library), "inbox_path": str(inbox),
        "base_key": "通用", "schemes": [{
            "key": "通用", "folder": "通用模组",
            "description": "自动收拢的通用底座：与当前模组库中任何模组都不冲突的模组。",
            "mod_count": 0, "vpk_bytes": 0, "mods": [],
        }], "excluded": [], "organizer_stats": {"universal_mods": 0, "conflicting_mods": 0, "edges": 0, "schemes": 0},
    }
    temp = catalog_path.with_name(catalog_path.name + ".setup.tmp")
    try:
        temp.write_text(json.dumps(catalog, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(temp, catalog_path)
    except OSError as exc:
        try:
            temp.unlink(missing_ok=True)
        except OSError:
            pass
        raise SetupError(f"无法保存初始化配置：{exc}", "CATALOG_WRITE_FAILED") from exc
    return catalog
