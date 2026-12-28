"""First-run detection, empty catalog initialization, and game-root rebinding.

Game detection is based on Steam's own records (``appmanifest_550.acf`` in every
library listed by ``libraryfolders.vdf``) instead of "the first folder that looks
like L4D2".  Every automatic candidate must contain a real
``left4dead2.exe`` in the game root.  A wrong binding made during first-run setup can
be corrected later with :func:`rebind_catalog` without touching mod contents.
"""

from __future__ import annotations

import json
import os
import shutil
from datetime import datetime
from pathlib import Path

from game_paths import GameRootInspection, clean_path_text, inspect_game_root
from local_mods import README_TEXT


class SetupError(Exception):
    def __init__(self, message: str, code: str = "SETUP_ERROR"):
        super().__init__(message)
        self.message = message
        self.code = code


L4D2_APP_ID = "550"
L4D2_GAME_NAME = "Left 4 Dead 2"
LIBRARY_FOLDER = "L4D2模组方案库"
INBOX_FOLDER = "L4D2新模组待导入"


def _norm(path: Path | str) -> str:
    return os.path.normcase(os.path.normpath(str(path)))


# --------------------------------------------------------------------- Valve VDF
class VdfError(ValueError):
    """Raised when a Valve KeyValues text is truncated or malformed."""


def _vdf_tokens(text: str):
    """Yield ``'{'``, ``'}'`` or ``("s", string)`` tokens from Valve KeyValues."""
    i, n = 0, len(text)
    while i < n:
        c = text[i]
        if c in " \t\r\n":
            i += 1
            continue
        if c == "/" and i + 1 < n and text[i + 1] == "/":
            while i < n and text[i] not in "\r\n":
                i += 1
            continue
        if c in "{}":
            yield c
            i += 1
            continue
        if c == '"':
            j = i + 1
            buf: list[str] = []
            closed = False
            while j < n:
                ch = text[j]
                if ch == "\\" and j + 1 < n:
                    nxt = text[j + 1]
                    buf.append({"n": "\n", "t": "\t", "\\": "\\", '"': '"'}.get(nxt, nxt))
                    j += 2
                    continue
                if ch == '"':
                    closed = True
                    break
                buf.append(ch)
                j += 1
            if not closed:
                raise VdfError("VDF 引号没有闭合")
            yield ("s", "".join(buf))
            i = j + 1
            continue
        j = i
        while j < n and text[j] not in ' \t\r\n{}"':
            j += 1
        yield ("s", text[i:j])
        i = j


def parse_valve_vdf(text: str) -> dict:
    """Parse Valve KeyValues text into a case-folded nested dict (stdlib only)."""
    tokens = list(_vdf_tokens(text))
    pos = 0

    def is_string(token) -> bool:
        return isinstance(token, tuple) and len(token) == 2 and token[0] == "s"

    def read_block(expect_close: bool) -> dict:
        nonlocal pos
        result: dict = {}
        while pos < len(tokens):
            token = tokens[pos]
            if token == "}":
                if not expect_close:
                    raise VdfError("VDF 多余的 }")
                pos += 1
                return result
            if token == "{":
                raise VdfError("VDF 意外的 {")
            if not is_string(token):
                raise VdfError("VDF 键名无效")
            key = token[1].strip().lower()
            pos += 1
            if pos >= len(tokens):
                raise VdfError("VDF 键缺少值")
            value = tokens[pos]
            if value == "{":
                pos += 1
                result[key] = read_block(True)
            elif is_string(value):
                result[key] = value[1]
                pos += 1
            else:
                raise VdfError("VDF 键缺少值")
        if expect_close:
            raise VdfError("VDF 缺少闭合 }")
        return result

    return read_block(False)


# ------------------------------------------------------------------ game detection
def _steam_roots_from_registry() -> list[tuple[Path, str]]:
    """Steam roots from the Windows registry (no writes, no subprocesses)."""
    roots: list[tuple[Path, str]] = []
    seen: set[str] = set()
    if os.name != "nt":
        return roots
    try:
        import winreg  # type: ignore
    except ImportError:
        return roots
    for hive, label in ((winreg.HKEY_CURRENT_USER, "Steam 注册表 (HKCU)"),
                        (winreg.HKEY_LOCAL_MACHINE, "Steam 注册表 (HKLM)")):
        for key_path in (r"Software\Valve\Steam", r"Software\WOW6432Node\Valve\Steam"):
            try:
                with winreg.OpenKey(hive, key_path) as key:
                    value, _ = winreg.QueryValueEx(key, "SteamPath")
            except OSError:
                continue
            if not value:
                continue
            path = Path(str(value))
            norm = _norm(path)
            if norm in seen:
                continue
            seen.add(norm)
            roots.append((path, label))
    return roots


def _steam_libraries(steam_root: Path) -> list[tuple[Path, str]]:
    """Return ``(library_path, source)`` for a Steam root and its libraries."""
    steam_root = Path(steam_root)
    libraries: list[tuple[Path, str]] = []
    seen: set[str] = set()

    def add(path: Path, source: str) -> None:
        key = _norm(path)
        if key in seen:
            return
        seen.add(key)
        libraries.append((path, source))

    add(steam_root, "Steam 主库")
    vdf = steam_root / "steamapps" / "libraryfolders.vdf"
    try:
        text = vdf.read_text(encoding="utf-8-sig", errors="replace")
    except OSError:
        return libraries
    try:
        parsed = parse_valve_vdf(text)
    except VdfError:
        return libraries
    table = parsed.get("libraryfolders")
    if not isinstance(table, dict):
        return libraries
    for key, value in table.items():
        if not str(key).isdigit():
            continue
        raw = value.get("path") if isinstance(value, dict) else value if isinstance(value, str) else None
        if isinstance(raw, str) and raw.strip():
            add(Path(raw.strip()), "Steam 库配置")
    return libraries


def _read_appmanifest(library: Path) -> dict | None:
    """Read L4D2's appmanifest in one Steam library; returns None when absent."""
    manifest = Path(library) / "steamapps" / f"appmanifest_{L4D2_APP_ID}.acf"
    if not manifest.is_file():
        return None
    try:
        parsed = parse_valve_vdf(manifest.read_text(encoding="utf-8-sig", errors="replace"))
    except (OSError, VdfError):
        return None
    app = parsed.get("appstate")
    if not isinstance(app, dict):
        return None
    appid = str(app.get("appid", L4D2_APP_ID)).strip()
    if appid and appid != L4D2_APP_ID:
        return None
    installdir = str(app.get("installdir", "")).strip()
    if not installdir:
        return None
    return {
        "installdir": installdir,
        "stateflags": str(app.get("stateflags", "")).strip(),
        "manifest": manifest,
    }


def _candidate(path: Path, source: str, manifest: Path | str | None = None) -> dict | None:
    """Accept a game directory only when the root contains left4dead2.exe."""
    try:
        inspection = inspect_game_root(path, normalize=False)
    except ValueError:
        return None
    if not inspection.valid:
        return None
    addons = inspection.addons
    return {
        "found": True,
        "game_root": str(inspection.root),
        "addons_root": str(addons.resolve()),
        "source": source,
        "addons_exists": addons.is_dir(),
        "has_exe": True,
        "manifest": str(manifest) if manifest else "",
    }


def _attempt_record(inspection: GameRootInspection, status: str, *, source: str, kind: str,
                    manifest: Path | str | None, stateflags: str, library: Path | str) -> dict:
    """One checked location, with the facts the UI needs to explain the result."""
    return {
        "path": str(inspection.root),
        "source": source,
        "kind": kind,
        "manifest": str(manifest) if manifest else "",
        "stateflags": stateflags,
        "library": str(library) if library else "",
        "status": status,
        "valid": inspection.valid,
        "root_exists": inspection.root_exists,
        "exe_exists": inspection.exe_exists,
        "game_dir_exists": inspection.game_dir_exists,
        "addons_exists": inspection.addons_exists,
        "issues": [issue.as_dict() for issue in inspection.issues],
        "warnings": [warning.as_dict() for warning in inspection.warnings],
    }


def _detect_l4d2(steam_roots: list[tuple[Path, str]] | None = None,
                 include_fallbacks: bool = True) -> tuple[list[dict], dict]:
    """Find installs and return ``(candidates, diagnostics)``.

    Every location that was considered is recorded in ``diagnostics`` with the
    filesystem facts and whether it was accepted, rejected, or skipped as a
    duplicate.  The public helpers keep their original return shapes.
    """
    roots = list(steam_roots) if steam_roots is not None else _steam_roots_from_registry()
    libraries: list[tuple[Path, str]] = []
    seen_libs: set[str] = set()
    for root, label in roots:
        for library, library_source in _steam_libraries(Path(root)):
            key = _norm(library)
            if key in seen_libs:
                continue
            seen_libs.add(key)
            libraries.append((library, f"{label} · {library_source}"))

    diagnostics: dict = {
        "steam_roots": [{"path": str(root), "source": label} for root, label in roots],
        "libraries": [{"path": str(library), "source": label} for library, label in libraries],
        "manifest_checks": [],
        "attempts": [],
        "include_fallbacks": bool(include_fallbacks),
        "checked": 0,
        "valid": 0,
        "rejected": 0,
        "duplicates": 0,
        "manifests_found": 0,
        "manifests_parsed": 0,
    }
    found: list[dict] = []
    seen_games: set[str] = set()

    def add(path: Path, source: str, manifest: Path | str | None = None, priority: int = 5,
            stateflags: str = "", kind: str = "candidate", library: Path | str = "") -> None:
        try:
            inspection = inspect_game_root(path, normalize=False)
        except ValueError:
            return
        status = "rejected"
        if inspection.valid:
            key = _norm(inspection.root)
            if key in seen_games:
                status = "duplicate"
            else:
                seen_games.add(key)
                addons = inspection.addons
                found.append({
                    "found": True,
                    "game_root": str(inspection.root),
                    "addons_root": str(addons.resolve()),
                    "source": source,
                    "addons_exists": addons.is_dir(),
                    "has_exe": True,
                    "manifest": str(manifest) if manifest else "",
                    "_priority": priority,
                })
                status = "valid"
        diagnostics["attempts"].append(_attempt_record(
            inspection, status, source=source, kind=kind, manifest=manifest,
            stateflags=stateflags, library=library,
        ))

    # 1) Authoritative: appmanifest_550.acf in every listed Steam library.
    for library, label in libraries:
        manifest = _read_appmanifest(library)
        manifest_path = Path(library) / "steamapps" / f"appmanifest_{L4D2_APP_ID}.acf"
        manifest_exists = manifest_path.is_file()
        check = {
            "library": str(library),
            "source": label,
            "path": str(manifest_path),
            "exists": manifest_exists,
            "parsed": bool(manifest),
            "installdir": manifest["installdir"] if manifest else "",
            "stateflags": manifest["stateflags"] if manifest else "",
        }
        if manifest_exists and not manifest:
            check["error"] = "清单无法解析或缺少 installdir"
        diagnostics["manifest_checks"].append(check)
        if not manifest:
            continue
        game_path = library / "steamapps" / "common" / manifest["installdir"]
        priority = 0 if manifest["stateflags"] == "4" else 1
        add(game_path, label + " · appmanifest_550.acf", manifest["manifest"], priority,
            stateflags=manifest["stateflags"], kind="manifest", library=library)
    # 2) Common folder in Steam libraries (still requires left4dead2.exe).
    for library, label in libraries:
        add(library / "steamapps" / "common" / L4D2_GAME_NAME, label + " · steamapps/common",
            None, 2, kind="common", library=library)
    # 3) Last resort: well-known locations, each validated the same way.
    if include_fallbacks:
        for variable in ("ProgramFiles(x86)", "ProgramFiles"):
            base = os.environ.get(variable)
            if base:
                add(Path(base) / "Steam" / "steamapps" / "common" / L4D2_GAME_NAME,
                    "Steam 默认安装位置", None, 3, kind="fallback")
        for letter in ("C", "D", "E", "F", "G", "H"):
            for folder in ("SteamLibrary", "Steam", "Games", "游戏"):
                add(Path(f"{letter}:/") / folder / "steamapps" / "common" / L4D2_GAME_NAME,
                    "常见 Steam 库位置", None, 4, kind="fallback")

    attempts = diagnostics["attempts"]
    diagnostics["checked"] = len(attempts)
    diagnostics["valid"] = sum(1 for attempt in attempts if attempt["status"] == "valid")
    diagnostics["rejected"] = sum(1 for attempt in attempts if attempt["status"] == "rejected")
    diagnostics["duplicates"] = sum(1 for attempt in attempts if attempt["status"] == "duplicate")
    diagnostics["manifests_found"] = sum(1 for check in diagnostics["manifest_checks"] if check["exists"])
    diagnostics["manifests_parsed"] = sum(1 for check in diagnostics["manifest_checks"] if check["parsed"])
    found.sort(key=lambda item: (item.get("_priority", 9), item["source"].lower(), item["game_root"].lower()))
    for item in found:
        item.pop("_priority", None)
    return found, diagnostics


def detect_l4d2_candidates(steam_roots: list[tuple[Path, str]] | None = None,
                            include_fallbacks: bool = True) -> list[dict]:
    """Find every plausible L4D2 install, preferring Steam's appmanifest data.

    ``steam_roots`` and ``include_fallbacks`` are injectable for tests so the
    detector never depends on the host's registry during unit tests.
    """
    candidates, _diagnostics = _detect_l4d2(steam_roots, include_fallbacks)
    return candidates


def detect_l4d2() -> dict:
    """First discovered installation plus every candidate for explicit selection."""
    candidates, diagnostics = _detect_l4d2()
    if not candidates:
        return {"found": False, "game_root": "", "addons_root": "", "source": "",
                "addons_exists": False, "has_exe": False, "candidates": [],
                "diagnostics": diagnostics}
    primary = dict(candidates[0])
    primary["candidates"] = candidates
    primary["diagnostics"] = diagnostics
    return primary


# --------------------------------------------------------------------- validation
def _absolute(raw: str, label: str) -> Path:
    value = str(raw or "").strip().strip('"')
    if not value:
        raise SetupError(f"请填写{label}。", "BAD_PATH")
    path = Path(os.path.expandvars(os.path.expanduser(value)))
    if not path.is_absolute():
        raise SetupError(f"{label}必须是绝对路径：{value}", "BAD_PATH")
    return path.resolve(strict=False)


def _resolve_game_root(raw: str, label: str = "L4D2 游戏根目录") -> Path:
    """Normalize a user-supplied game root using the shared L4D2 layout rules."""
    text = clean_path_text(raw)
    if not text:
        raise SetupError(f"请填写{label}。", "BAD_PATH")
    try:
        inspection = inspect_game_root(text)
    except ValueError as exc:
        raise SetupError(f"请填写{label}。", "BAD_PATH") from exc
    if not inspection.is_absolute:
        raise SetupError(f"{label}必须是绝对路径：{text}", "BAD_PATH")
    if inspection.valid:
        return inspection.root
    messages = {
        "ROOT_MISSING": f"所选目录不存在：{inspection.root}。请确认路径没有写错，或从 Steam 的“浏览本地文件”重新复制。",
        "GAME_DIR_MISSING": "所选目录里没有 left4dead2 文件夹，看起来不是完整安装的 L4D2。请选择同时包含 left4dead2.exe 和 left4dead2 文件夹的游戏根目录（例如 …\\steamapps\\common\\Left 4 Dead 2）。",
        "EXE_MISSING": "所选目录里没有 left4dead2.exe，看起来不是完整安装的 L4D2。如果你确认这里就是游戏目录，可在 Steam → 右键 Left 4 Dead 2 → 属性 → 已安装文件 → 验证游戏文件的完整性；也可以重新选择你实际启动游戏的根目录（同时包含 left4dead2.exe 和 left4dead2 文件夹的那一层）。",
    }
    detail = " ".join(messages.get(issue.code, issue.message) for issue in inspection.issues)
    raise SetupError(detail or "所选目录不是完整的 L4D2 安装。", "GAME_NOT_FOUND")


def _overlap(a: Path, b: Path) -> bool:
    na, nb = _norm(a), _norm(b)
    try:
        return os.path.commonpath([na, nb]) in {na, nb}
    except ValueError:
        return False


# ---------------------------------------------------------------- initialization
def create_initial_catalog(manager_dir: Path | str, catalog_path: Path | str, game_root: str,
                           library_root: str = "", inbox_path: str = "") -> dict:
    """Validate user-selected paths and create an empty, portable catalog."""
    manager = Path(manager_dir).resolve()
    catalog_path = Path(catalog_path).resolve()
    if catalog_path.exists():
        raise SetupError("管理器已经初始化过。为避免覆盖现有方案目录，不会重新初始化。", "ALREADY_INITIALIZED")
    root = _resolve_game_root(game_root)
    game_dir = root / "left4dead2"
    addons = game_dir / "addons"
    try:
        addons.mkdir(exist_ok=True)
    except OSError as exc:
        raise SetupError(f"无法访问游戏 addons 目录：{exc}", "ADDONS_UNWRITABLE") from exc
    library = _absolute(library_root, "模组方案库目录") if str(library_root or "").strip() else root / LIBRARY_FOLDER
    inbox = _absolute(inbox_path, "下载/收件目录") if str(inbox_path or "").strip() else root / INBOX_FOLDER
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
        "game_root": str(root),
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


# -------------------------------------------------------------------- rebinding
def _restore_moved_dirs(done: list[tuple[Path, Path]]) -> None:
    for src, dst in reversed(done):
        try:
            if dst.exists() and not src.exists():
                src.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(dst), str(src))
        except Exception:
            pass


def rebind_catalog(catalog_path: Path | str, game_root: str, game_running: bool = False) -> dict:
    """Point an initialized catalog at another L4D2 game root.

    Only the binding and default-located scheme library / inbox are moved.  A
    custom library or inbox outside the old game root stays exactly where it is.
    The caller must return active mods to the library first (``disable_all``)
    and refuse the operation while the game is running.
    """
    catalog_path = Path(catalog_path).resolve()
    if game_running:
        raise SetupError("检测到《求生之路2》正在运行，请先完全退出游戏再更改游戏目录。", "GAME_RUNNING")
    if not catalog_path.is_file():
        raise SetupError("管理器尚未初始化，没有可更改的目录绑定。", "NOT_INITIALIZED")
    try:
        original_raw = catalog_path.read_text(encoding="utf-8")
        catalog = json.loads(original_raw)
    except (OSError, ValueError) as exc:
        raise SetupError(f"无法读取目录配置：{exc}", "CATALOG_READ_FAILED") from exc
    if catalog.get("schema") != 2 or not isinstance(catalog.get("schemes"), list):
        raise SetupError("目录配置格式不受支持，未做任何更改。", "CATALOG_UNSUPPORTED")
    try:
        old_addons = Path(catalog["addons_root"])
        old_library = Path(catalog["library_root"])
        old_inbox_raw = str(catalog.get("inbox_path") or "").strip()
        old_inbox = Path(old_inbox_raw) if old_inbox_raw else None
    except (KeyError, TypeError) as exc:
        raise SetupError("目录配置缺少必要字段，未做任何更改。", "CATALOG_UNSUPPORTED") from exc
    old_root = Path(catalog.get("game_root") or old_addons.parent.parent)

    new_root = _resolve_game_root(game_root, "新的 L4D2 游戏根目录")
    if _norm(new_root) == _norm(old_root):
        raise SetupError("新目录与当前绑定的游戏目录相同，无需更改。", "SAME_GAME_ROOT")
    new_addons = new_root / "left4dead2" / "addons"
    try:
        new_addons.mkdir(exist_ok=True)
    except OSError as exc:
        raise SetupError(f"无法访问新游戏目录的 addons 文件夹：{exc}", "ADDONS_UNWRITABLE") from exc

    manager_dir = catalog_path.parent
    new_library = old_library
    new_inbox = old_inbox
    moves: list[tuple[Path, Path, str]] = []
    kept: list[str] = []

    if _norm(old_library) == _norm(old_root / LIBRARY_FOLDER):
        new_library = new_root / LIBRARY_FOLDER
        # If the old default library is already gone (game folder moved or
        # deleted), rebinding still works and recreates an empty library at the
        # new game root instead of leaving the user stuck with a dead binding.
        if old_library.is_dir() and _norm(new_library) != _norm(old_library):
            moves.append((old_library, new_library, "方案库"))
    else:
        if not old_library.is_dir():
            raise SetupError(f"找不到当前的方案库目录：{old_library}。未做任何更改。", "LIBRARY_MISSING")
        kept.append("方案库（自定义位置，未移动）")

    if old_inbox is not None:
        if _norm(old_inbox) == _norm(old_root / INBOX_FOLDER):
            new_inbox = new_root / INBOX_FOLDER
            if _norm(new_inbox) != _norm(old_inbox) and old_inbox.is_dir():
                moves.append((old_inbox, new_inbox, "收件目录"))
        else:
            kept.append("收件目录（自定义位置，未移动）")

    # Validate the prospective layout before touching any file.
    if _overlap(new_library, new_addons):
        raise SetupError("方案库目录不能位于游戏 addons 内，也不能包含 addons。未做任何更改。", "BAD_PATH")
    if new_inbox is not None and _overlap(new_inbox, new_addons):
        raise SetupError("收件目录不能位于游戏 addons 内，也不能包含 addons。未做任何更改。", "BAD_PATH")
    if new_inbox is not None and (_overlap(new_library, new_inbox) or _norm(new_library) == _norm(new_inbox)):
        raise SetupError("方案库目录与收件目录必须是两个独立的文件夹。未做任何更改。", "BAD_PATH")
    if _overlap(new_library, manager_dir) or (new_inbox is not None and _overlap(new_inbox, manager_dir)):
        raise SetupError("方案库和收件目录不能与管理器程序目录重叠。未做任何更改。", "BAD_PATH")
    for _src, dst, label in moves:
        if dst.exists():
            raise SetupError(f"新游戏目录下已经存在{label}文件夹，无法自动迁移：{dst}。请先重命名或移走它，再重试。", "REBIND_TARGET_EXISTS")

    done: list[tuple[Path, Path]] = []
    created_dirs: list[Path] = []
    try:
        for src, dst, _label in moves:
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(src), str(dst))
            done.append((src, dst))
        if new_inbox is not None and not new_inbox.exists():
            new_inbox.mkdir(parents=True, exist_ok=True)
            created_dirs.append(new_inbox)
        if not new_library.exists():
            new_library.mkdir(parents=True, exist_ok=True)
            created_dirs.append(new_library)
        (new_library / "通用模组").mkdir(exist_ok=True)
        if not new_addons.exists():
            new_addons.mkdir(parents=True, exist_ok=True)
            created_dirs.append(new_addons)
    except Exception as exc:
        _restore_moved_dirs(done)
        for path in created_dirs:
            try:
                path.rmdir()
            except OSError:
                pass
        raise SetupError(f"迁移方案库/收件目录失败：{exc}。已尽量恢复原位置，游戏目录未更改。", "REBIND_MOVE_FAILED") from exc

    new_catalog = dict(catalog)
    new_catalog.update({
        "game_root": str(new_root),
        "addons_root": str(new_addons),
        "library_root": str(new_library),
        "inbox_path": str(new_inbox) if new_inbox is not None else "",
        "generated_at": datetime.now().isoformat(timespec="seconds"),
    })
    try:
        temp = catalog_path.with_name(catalog_path.name + ".rebind.tmp")
        temp.write_text(json.dumps(new_catalog, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(temp, catalog_path)
    except OSError as exc:
        try:
            catalog_path.write_text(original_raw, encoding="utf-8")
        except OSError:
            pass
        _restore_moved_dirs(done)
        for path in created_dirs:
            try:
                path.rmdir()
            except OSError:
                pass
        raise SetupError(f"无法保存新的目录绑定：{exc}。已恢复原来的游戏目录与文件位置。", "REBIND_WRITE_FAILED") from exc

    moved_labels = "、".join(label for _, _, label in moves) if moves else "无默认目录需要迁移"
    message = f"已重新绑定游戏目录：{new_root}。已迁移：{moved_labels}。"
    if kept:
        message += "保留原自定义位置：" + "、".join(kept) + "。"
    return {
        "ok": True,
        "message": message,
        "catalog": new_catalog,
        "moved": [{"label": label, "from": str(src), "to": str(dst)} for src, dst, label in moves],
        "kept": kept,
    }
