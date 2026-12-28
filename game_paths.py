"""Shared inspection and normalization for L4D2 game-root paths."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class GameIssue:
    code: str
    message: str

    def as_dict(self) -> dict:
        return {"code": self.code, "message": self.message}


@dataclass(frozen=True)
class GameRootInspection:
    input_path: str
    root: Path
    exe: Path
    game_dir: Path
    addons: Path
    input_kind: str
    is_absolute: bool
    root_exists: bool
    exe_exists: bool
    game_dir_exists: bool
    addons_exists: bool
    valid: bool
    issues: tuple[GameIssue, ...]
    warnings: tuple[GameIssue, ...]

    def as_dict(self) -> dict:
        return {
            "input": self.input_path,
            "root": str(self.root),
            "exe": str(self.exe),
            "game_dir": str(self.game_dir),
            "addons": str(self.addons),
            "input_kind": self.input_kind,
            "is_absolute": self.is_absolute,
            "root_exists": self.root_exists,
            "exe_exists": self.exe_exists,
            "game_dir_exists": self.game_dir_exists,
            "addons_exists": self.addons_exists,
            "valid": self.valid,
            "issues": [issue.as_dict() for issue in self.issues],
            "warnings": [issue.as_dict() for issue in self.warnings],
        }


def clean_path_text(raw) -> str:
    """Trim paths, including the quotes added by Explorer's Copy-as-path."""
    value = str(raw or "").strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in {'"', "'"}:
        value = value[1:-1].strip()
    return value


def normalize_game_root_input(raw) -> tuple[Path, str, bool]:
    """Accept a root, left4dead2/addons folder, or the executable itself.

    Returns ``(normalized_path, input_kind, was_absolute)``.  This helper never
    touches the filesystem beyond resolving the spelling of an absolute path.
    """
    text = clean_path_text(raw)
    if not text:
        raise ValueError("game root is empty")
    expanded = Path(os.path.expandvars(os.path.expanduser(text)))
    name = expanded.name.lower()
    if name == "left4dead2.exe":
        root, kind = expanded.parent, "executable"
    elif name == "left4dead2":
        root, kind = expanded.parent, "left4dead2_folder"
    elif name == "addons" and expanded.parent.name.lower() == "left4dead2":
        root, kind = expanded.parent.parent, "addons_folder"
    else:
        root, kind = expanded, "root"
    is_absolute = root.is_absolute()
    if is_absolute:
        try:
            root = root.resolve(strict=False)
        except OSError:
            pass
    return root, kind, is_absolute


def inspect_game_root(raw, normalize: bool = True) -> GameRootInspection:
    """Inspect a candidate using the canonical L4D2 on-disk layout.

    A valid root has ``left4dead2.exe`` next to the ``left4dead2`` folder.
    ``left4dead2\\addons`` is reported separately as a warning because setup can
    create it; the game files themselves must already be present.
    """
    text = clean_path_text(raw)
    if not text:
        raise ValueError("game root is empty")
    if normalize:
        root, kind, is_absolute = normalize_game_root_input(text)
    else:
        candidate = Path(os.path.expandvars(os.path.expanduser(text)))
        is_absolute = candidate.is_absolute()
        try:
            root = candidate.resolve(strict=False) if is_absolute else candidate
        except OSError:
            root = candidate
        kind = "root"

    exe = root / "left4dead2.exe"
    game_dir = root / "left4dead2"
    addons = game_dir / "addons"
    root_exists = root.is_dir()
    exe_exists = exe.is_file()
    game_dir_exists = game_dir.is_dir()
    addons_exists = addons.is_dir()
    issues: list[GameIssue] = []
    warnings: list[GameIssue] = []
    if not is_absolute:
        issues.append(GameIssue("NOT_ABSOLUTE", "请填写完整的绝对路径。"))
    elif not root_exists:
        issues.append(GameIssue("ROOT_MISSING", f"目录不存在：{root}"))
    else:
        if not game_dir_exists:
            issues.append(GameIssue("GAME_DIR_MISSING", "所选目录缺少 left4dead2 文件夹。"))
        if not exe_exists:
            issues.append(GameIssue("EXE_MISSING", "所选目录缺少 left4dead2.exe。"))
    valid = bool(is_absolute and root_exists and game_dir_exists and exe_exists)
    if valid and not addons_exists:
        warnings.append(GameIssue("ADDONS_MISSING", "left4dead2\\addons 还不存在，初始化时会自动创建。"))
    return GameRootInspection(
        input_path=str(raw or ""),
        root=root,
        exe=exe,
        game_dir=game_dir,
        addons=addons,
        input_kind=kind,
        is_absolute=is_absolute,
        root_exists=root_exists,
        exe_exists=exe_exists,
        game_dir_exists=game_dir_exists,
        addons_exists=addons_exists,
        valid=valid,
        issues=tuple(issues),
        warnings=tuple(warnings),
    )
