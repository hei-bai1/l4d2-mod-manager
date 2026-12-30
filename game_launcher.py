"""Launch the currently bound Left 4 Dead 2 installation."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path
from typing import Callable

from first_run import _read_appmanifest, _steam_libraries, _steam_roots_from_registry
from manager_core import default_game_running

L4D2_STEAM_APP_ID = "550"


class GameLaunchError(Exception):
    def __init__(self, message: str, code: str = "LAUNCH_FAILED"):
        super().__init__(message)
        self.message = message
        self.code = code


def _norm(path: Path | str) -> str:
    return os.path.normcase(os.path.normpath(str(Path(path).resolve())))


def _steam_install_for(game_root: Path) -> Path | None:
    """Return steam.exe only when the bound root matches that Steam library's L4D2."""
    try:
        target = _norm(game_root)
        for steam_root, _label in _steam_roots_from_registry():
            steam_root = Path(steam_root)
            steam_exe = steam_root / "steam.exe"
            if not steam_exe.is_file():
                continue
            for library, _source in _steam_libraries(steam_root):
                manifest = _read_appmanifest(Path(library))
                if not manifest:
                    continue
                install = Path(library) / "steamapps" / "common" / manifest["installdir"]
                if _norm(install) == target:
                    return steam_exe
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return None


def _spawn(args: list[str], cwd: Path, popen: Callable) -> None:
    kwargs = {
        "cwd": str(cwd),
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
        "close_fds": True,
    }
    if os.name == "nt":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    popen(args, **kwargs)


def launch_game(game_root: Path | str, *, running_fn: Callable[[], bool] | None = None,
                popen: Callable | None = None, steam_finder: Callable[[Path], Path | None] | None = None) -> dict:
    if os.name != "nt":
        raise GameLaunchError("启动游戏仅支持 Windows。", "LAUNCH_UNSUPPORTED")
    root = Path(game_root)
    executable = root / "left4dead2.exe"
    if not root.is_dir() or not executable.is_file():
        raise GameLaunchError(
            "当前绑定的游戏目录里找不到 left4dead2.exe，不能启动。请先检查游戏目录。",
            "GAME_EXE_MISSING",
        )
    running = running_fn or default_game_running
    try:
        already_running = bool(running())
    except Exception:
        already_running = False
    if already_running:
        raise GameLaunchError(
            "检测到《求生之路2》已经在运行，不需要重复启动。",
            "GAME_RUNNING",
        )
    spawn = popen or subprocess.Popen
    steam_exe = (steam_finder or _steam_install_for)(root)
    if steam_exe:
        try:
            _spawn([str(steam_exe), "-applaunch", L4D2_STEAM_APP_ID], Path(steam_exe).parent, spawn)
            return {
                "ok": True,
                "mode": "steam",
                "message": "正在通过 Steam 启动《求生之路2》，请稍等游戏窗口出现。",
                "executable": str(steam_exe),
            }
        except OSError:
            # Steam's launcher failed to start; the bound executable is still
            # a valid fallback (for example a portable/Steam-less installation).
            pass
    try:
        _spawn([str(executable)], root, spawn)
    except OSError as exc:
        raise GameLaunchError(f"无法启动《求生之路2》：{exc}", "LAUNCH_FAILED") from exc
    return {
        "ok": True,
        "mode": "direct",
        "message": "正在直接启动《求生之路2》，请稍等游戏窗口出现。",
        "executable": str(executable),
    }
