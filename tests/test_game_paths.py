from __future__ import annotations

import json
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from first_run import (  # noqa: E402
    SetupError,
    _detect_l4d2,
    _resolve_game_root,
    create_initial_catalog,
    detect_l4d2,
)
from game_paths import clean_path_text, inspect_game_root, normalize_game_root_input  # noqa: E402
from manager_core import ModManagerCore  # noqa: E402


def _make_game(root: Path, *, exe: bool = True, game_dir: bool = True, addons: bool = True) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    if game_dir:
        (root / "left4dead2").mkdir(exist_ok=True)
        if addons:
            (root / "left4dead2" / "addons").mkdir(exist_ok=True)
    if exe:
        (root / "left4dead2.exe").write_bytes(b"MZ-test")
    return root


def _vdf_path(path: Path) -> str:
    return str(path).replace("\\", "\\\\")


def _write_library_folders(steam_root: Path, libraries: list[Path]) -> None:
    (steam_root / "steamapps").mkdir(parents=True, exist_ok=True)
    rows = []
    for index, library in enumerate(libraries):
        rows.append(f'\t"{index}"\n\t{{\n\t\t"path"\t\t"{_vdf_path(library)}"\n\t}}')
    (steam_root / "steamapps" / "libraryfolders.vdf").write_text(
        '"libraryfolders"\n{\n' + "\n".join(rows) + "\n}\n", encoding="utf-8")


def _write_appmanifest(library: Path, installdir: str, stateflags: str = "4") -> Path:
    steamapps = library / "steamapps"
    steamapps.mkdir(parents=True, exist_ok=True)
    manifest = steamapps / "appmanifest_550.acf"
    manifest.write_text(
        '"AppState"\n{\n\t"appid"\t\t"550"\n\t"name"\t\t"Left 4 Dead 2"\n'
        f'\t"StateFlags"\t\t"{stateflags}"\n\t"installdir"\t\t"{installdir}"\n}}\n',
        encoding="utf-8",
    )
    return manifest


class GamePathTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.game = _make_game(self.root / "Left 4 Dead 2")
        self.left = self.game / "left4dead2"
        self.addons = self.left / "addons"

    def tearDown(self):
        self.tmp.cleanup()

    def test_clean_path_text_handles_explorer_quotes_and_whitespace(self):
        self.assertEqual(clean_path_text(f'  "{self.game}"  '), str(self.game))
        self.assertEqual(clean_path_text(f"  '{self.game}'  "), str(self.game))
        self.assertEqual(clean_path_text(str(self.game)), str(self.game))
        self.assertEqual(clean_path_text(None), "")

    def test_root_subfolders_executable_and_quotes_all_normalize_to_the_game_root(self):
        cases = [
            (str(self.game), "root"),
            (str(self.game) + "\\", "root"),
            (f'"{self.game}"', "root"),
            (str(self.left), "left4dead2_folder"),
            (str(self.addons), "addons_folder"),
            (str(self.game / "left4dead2.exe"), "executable"),
            (f'  "{self.game / "left4dead2.exe"}"  ', "executable"),
        ]
        for raw, kind in cases:
            with self.subTest(raw=raw):
                inspection = inspect_game_root(raw)
                self.assertTrue(inspection.valid)
                self.assertEqual(inspection.input_kind, kind)
                self.assertEqual(inspection.root, self.game.resolve())
                self.assertTrue(inspection.exe_exists)
                self.assertTrue(inspection.game_dir_exists)
                self.assertTrue(inspection.addons_exists)
                self.assertEqual(inspection.issues, ())

    def test_missing_parts_are_reported_as_structured_issues(self):
        no_exe = _make_game(self.root / "NoExe", exe=False)
        inspection = inspect_game_root(no_exe)
        self.assertFalse(inspection.valid)
        self.assertTrue(inspection.root_exists)
        self.assertTrue(inspection.game_dir_exists)
        self.assertFalse(inspection.exe_exists)
        self.assertEqual([issue.code for issue in inspection.issues], ["EXE_MISSING"])

        no_game_dir = _make_game(self.root / "NoGameDir", game_dir=False)
        inspection = inspect_game_root(no_game_dir)
        self.assertFalse(inspection.valid)
        self.assertFalse(inspection.game_dir_exists)
        self.assertTrue(inspection.exe_exists)
        self.assertEqual([issue.code for issue in inspection.issues], ["GAME_DIR_MISSING"])

        # The v2.12.x mistake: an executable nested inside left4dead2\ must not
        # satisfy the root-executable requirement.
        nested = self.root / "Nested"
        nested_left = nested / "left4dead2"
        nested_left.mkdir(parents=True)
        (nested_left / "left4dead2.exe").write_bytes(b"MZ-test")
        inspection = inspect_game_root(nested)
        self.assertFalse(inspection.valid)
        self.assertEqual([issue.code for issue in inspection.issues], ["EXE_MISSING"])

        missing = self.root / "Missing" / "Left 4 Dead 2"
        inspection = inspect_game_root(missing)
        self.assertFalse(inspection.valid)
        self.assertFalse(inspection.root_exists)
        self.assertFalse(inspection.exe_exists)
        self.assertFalse(inspection.game_dir_exists)
        self.assertEqual([issue.code for issue in inspection.issues], ["ROOT_MISSING"])

    def test_missing_addons_is_only_a_warning(self):
        game = _make_game(self.root / "NoAddons", addons=False)
        inspection = inspect_game_root(game)
        self.assertTrue(inspection.valid)
        self.assertFalse(inspection.addons_exists)
        self.assertEqual(inspection.issues, ())
        self.assertEqual([warning.code for warning in inspection.warnings], ["ADDONS_MISSING"])

    def test_relative_and_empty_paths_are_not_valid(self):
        inspection = inspect_game_root("relative\\Left 4 Dead 2")
        self.assertFalse(inspection.valid)
        self.assertFalse(inspection.is_absolute)
        self.assertEqual([issue.code for issue in inspection.issues], ["NOT_ABSOLUTE"])
        for raw in ("", "   ", None):
            with self.assertRaises(ValueError):
                inspect_game_root(raw)
        with self.assertRaises(ValueError):
            normalize_game_root_input("")

    def test_resolve_game_root_accepts_all_forms_with_clear_failures(self):
        expected = self.game.resolve()
        for raw in (str(self.game / "left4dead2.exe"), str(self.left), str(self.addons), f'"{self.game}"'):
            self.assertEqual(_resolve_game_root(raw), expected, raw)
        no_exe = _make_game(self.root / "Bad", exe=False)
        with self.assertRaises(SetupError) as ctx:
            _resolve_game_root(str(no_exe))
        self.assertEqual(ctx.exception.code, "GAME_NOT_FOUND")
        self.assertIn("left4dead2.exe", ctx.exception.message)
        with self.assertRaises(SetupError) as relative:
            _resolve_game_root("relative\\path")
        self.assertEqual(relative.exception.code, "BAD_PATH")
        with self.assertRaises(SetupError) as missing:
            _resolve_game_root(str(self.root / "NoSuchDirectory"))
        self.assertEqual(missing.exception.code, "GAME_NOT_FOUND")
        self.assertIn("目录不存在", missing.exception.message)

    def test_manager_state_exposes_root_issue_codes(self):
        manager = self.root / "manager"
        manager.mkdir()
        catalog_path = manager / "catalog.json"
        catalog = create_initial_catalog(manager, catalog_path, str(self.game))
        core = ModManagerCore(catalog, history_path=manager / "history.jsonl", game_running_fn=lambda: False)
        state = core.scan()
        self.assertTrue(state["game_root_valid"])
        self.assertEqual(state["game_root_issues"], [])
        (self.game / "left4dead2.exe").unlink()
        state = core.scan()
        self.assertFalse(state["game_root_valid"])
        self.assertEqual([issue["code"] for issue in state["game_root_issues"]], ["EXE_MISSING"])
        self.assertEqual(state["game_root_warnings"], [])

    def test_diagnostics_record_rejected_manifest_candidate_with_reason(self):
        steam = self.root / "Steam"
        library = self.root / "SteamLibrary"
        stale = library / "steamapps" / "common" / "Left 4 Dead 2"
        (stale / "left4dead2" / "addons").mkdir(parents=True)
        manifest = _write_appmanifest(library, "Left 4 Dead 2")
        _write_library_folders(steam, [steam, library])
        candidates, diagnostics = _detect_l4d2(steam_roots=[(steam, "单元测试 Steam")], include_fallbacks=False)
        self.assertEqual(candidates, [])
        self.assertEqual(diagnostics["valid"], 0)
        self.assertGreaterEqual(diagnostics["rejected"], 1)
        self.assertEqual(len(diagnostics["manifest_checks"]), 2)
        found = [check for check in diagnostics["manifest_checks"] if check["exists"]]
        self.assertEqual(len(found), 1)
        self.assertTrue(found[0]["parsed"])
        self.assertEqual((found[0]["installdir"], found[0]["stateflags"]), ("Left 4 Dead 2", "4"))
        attempts = [attempt for attempt in diagnostics["attempts"] if attempt["kind"] == "manifest"]
        self.assertEqual(len(attempts), 1)
        attempt = attempts[0]
        self.assertEqual(attempt["status"], "rejected")
        self.assertTrue(attempt["root_exists"])
        self.assertFalse(attempt["exe_exists"])
        self.assertIn("EXE_MISSING", [issue["code"] for issue in attempt["issues"]])
        self.assertEqual(Path(attempt["manifest"]), manifest.resolve())

    def test_diagnostics_count_valid_duplicate_and_rejected_attempts(self):
        steam = self.root / "Steam"
        library = self.root / "SteamLibrary"
        game = _make_game(library / "steamapps" / "common" / "Left 4 Dead 2")
        _write_appmanifest(library, "Left 4 Dead 2")
        _write_library_folders(steam, [steam, library])
        candidates, diagnostics = _detect_l4d2(steam_roots=[(steam, "单元测试 Steam")], include_fallbacks=False)
        self.assertEqual([Path(item["game_root"]) for item in candidates], [game.resolve()])
        self.assertEqual(diagnostics["valid"], 1)
        self.assertGreaterEqual(diagnostics["duplicates"], 1)
        self.assertTrue({"valid", "duplicate", "rejected"} <= {item["status"] for item in diagnostics["attempts"]})
        self.assertEqual(diagnostics["checked"], len(diagnostics["attempts"]))
        self.assertEqual(
            diagnostics["valid"] + diagnostics["rejected"] + diagnostics["duplicates"],
            diagnostics["checked"],
        )
        self.assertEqual((diagnostics["manifests_found"], diagnostics["manifests_parsed"]), (1, 1))
        self.assertFalse(diagnostics["include_fallbacks"])

    def test_detect_l4d2_exposes_diagnostics_without_changing_candidate_shape(self):
        diagnostics = {"checked": 0, "attempts": []}
        with patch("first_run._detect_l4d2", return_value=([], diagnostics)):
            empty = detect_l4d2()
        self.assertFalse(empty["found"])
        self.assertEqual(empty["candidates"], [])
        self.assertIs(empty["diagnostics"], diagnostics)
        candidate = {"found": True, "game_root": "C:/Game", "addons_root": "C:/Game/left4dead2/addons", "source": "unit"}
        with patch("first_run._detect_l4d2", return_value=([candidate], diagnostics)):
            result = detect_l4d2()
        self.assertTrue(result["found"])
        self.assertEqual(result["game_root"], "C:/Game")
        self.assertEqual(result["candidates"], [candidate])
        self.assertIs(result["diagnostics"], diagnostics)


def _copy_app(destination: Path) -> None:
    for item in ROOT.iterdir():
        if item.is_file() and item.suffix == ".py":
            shutil.copy2(item, destination / item.name)
        elif item.name == "web":
            shutil.copytree(item, destination / "web", ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))


class GamePathApiTests(unittest.TestCase):
    """Exercise the real handler in a disposable copy so live data is untouched."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.app_dir = self.root / "manager"
        self.app_dir.mkdir()
        _copy_app(self.app_dir)
        self.game = _make_game(self.root / "Left 4 Dead 2")
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            self.port = sock.getsockname()[1]
        self.base = f"http://127.0.0.1:{self.port}"
        self.proc = subprocess.Popen(
            [sys.executable, "-X", "utf8", "app.py", "--no-browser", "--port", str(self.port)],
            cwd=str(self.app_dir), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        token_file = self.app_dir / "session.token"
        deadline = time.time() + 15
        while time.time() < deadline:
            if self.proc.poll() is not None:
                self.fail(f"manager exited early with code {self.proc.returncode}")
            if token_file.is_file():
                try:
                    with urllib.request.urlopen(self.base + "/api/ping", timeout=0.5) as response:
                        if json.loads(response.read().decode("utf-8")).get("app_id") == "l4d2-mod-manager":
                            break
                except Exception:
                    pass
            time.sleep(0.1)
        else:
            self.fail("manager did not start in time")
        self.token = token_file.read_text(encoding="utf-8").strip()

    def tearDown(self):
        try:
            self._request("/api/shutdown", {})
        except Exception:
            pass
        try:
            self.proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait(timeout=5)
        self.tmp.cleanup()

    def _request(self, path: str, payload=None, token: str | None = None):
        data = json.dumps(payload).encode("utf-8") if payload is not None else None
        headers = {"X-Manager-Token": self.token if token is None else token}
        if data is not None:
            headers.update({"Content-Type": "application/json", "Origin": self.base})
        request = urllib.request.Request(
            self.base + path, data=data, headers=headers, method="POST" if data is not None else "GET")
        try:
            with urllib.request.urlopen(request, timeout=5) as response:
                return response.status, json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read().decode("utf-8"))

    def test_validate_is_available_before_initialization_and_never_writes_catalog(self):
        status, body = self._request("/api/setup/status")
        self.assertEqual(status, 200)
        self.assertFalse(body["initialized"])
        self.assertIn("diagnostics", body["detected"])
        for raw in (
            str(self.game),
            str(self.game / "left4dead2"),
            str(self.game / "left4dead2" / "addons"),
            str(self.game / "left4dead2.exe"),
            f'"{self.game}"',
        ):
            status, body = self._request("/api/game/validate", {"game_root": raw})
            with self.subTest(raw=raw):
                self.assertEqual((status, body["ok"]), (200, True))
                self.assertTrue(body["check"]["valid"])
                self.assertEqual(body["check"]["root"], str(self.game.resolve()))
        status, body = self._request("/api/game/validate", {"game_root": str(self.root / "Missing")})
        self.assertEqual((status, body["check"]["valid"]), (200, False))
        self.assertIn("ROOT_MISSING", [issue["code"] for issue in body["check"]["issues"]])
        status, body = self._request("/api/game/validate", {"game_root": "   "})
        self.assertEqual((status, body["code"]), (409, "BAD_PATH"))
        status, body = self._request("/api/game/validate", {"game_root": str(self.game)}, token="wrong-token")
        self.assertEqual((status, body["code"]), (403, "BAD_TOKEN"))
        self.assertFalse((self.app_dir / "catalog.json").exists())


if __name__ == "__main__":
    unittest.main(verbosity=2)
