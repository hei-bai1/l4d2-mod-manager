from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from game_launcher import GameLaunchError, _steam_install_for, launch_game  # noqa: E402


class GameLaunchTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.game = self.root / "game"
        self.game.mkdir()
        (self.game / "left4dead2.exe").write_bytes(b"MZ test")

    def tearDown(self):
        self.tmp.cleanup()

    def test_steam_install_match_requires_the_bound_game_root(self):
        steam_root = self.root / "steam"
        steam_root.mkdir()
        steam_exe = steam_root / "steam.exe"
        steam_exe.write_bytes(b"MZ steam")
        library = self.root / "library"
        install = library / "steamapps" / "common" / "Left 4 Dead 2"
        install.mkdir(parents=True)
        (install / "left4dead2.exe").write_bytes(b"MZ game")
        with mock.patch("game_launcher._steam_roots_from_registry", return_value=[(steam_root, "test")]), \
                mock.patch("game_launcher._steam_libraries", return_value=[(library, "test")]), \
                mock.patch("game_launcher._read_appmanifest", return_value={"installdir": "Left 4 Dead 2"}):
            self.assertEqual(_steam_install_for(install), steam_exe)
            self.assertIsNone(_steam_install_for(self.game))

    def test_steam_launch_uses_applaunch_550(self):
        steam_root = self.root / "steam"
        steam_root.mkdir()
        steam_exe = steam_root / "steam.exe"
        steam_exe.write_bytes(b"MZ steam")
        calls = []
        def fake_popen(args, **kwargs):
            calls.append((args, kwargs))
        result = launch_game(self.game, running_fn=lambda: False, popen=fake_popen,
                             steam_finder=lambda _root: steam_exe)
        self.assertEqual(result["mode"], "steam")
        self.assertEqual(calls[0][0][1:], ["-applaunch", "550"])
        self.assertEqual(calls[0][0][0], str(steam_exe))
        self.assertEqual(calls[0][1]["cwd"], str(steam_root))

    def test_non_steam_install_launches_bound_executable_directly(self):
        calls = []
        def fake_popen(args, **kwargs):
            calls.append((args, kwargs))
        result = launch_game(self.game, running_fn=lambda: False, popen=fake_popen,
                             steam_finder=lambda _root: None)
        self.assertEqual(result["mode"], "direct")
        self.assertEqual(calls[0][0], [str(self.game / "left4dead2.exe")])
        self.assertEqual(calls[0][1]["cwd"], str(self.game))

    def test_steam_failure_falls_back_to_direct_executable(self):
        calls = []
        steam_exe = self.root / "steam.exe"
        def fake_popen(args, **kwargs):
            calls.append(args)
            if len(calls) == 1:
                raise OSError("steam failed")
        result = launch_game(self.game, running_fn=lambda: False, popen=fake_popen,
                             steam_finder=lambda _root: steam_exe)
        self.assertEqual(result["mode"], "direct")
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[1], [str(self.game / "left4dead2.exe")])

    def test_running_missing_exe_and_spawn_failure_are_reported(self):
        with self.assertRaises(GameLaunchError) as running:
            launch_game(self.game, running_fn=lambda: True, steam_finder=lambda _root: None)
        self.assertEqual(running.exception.code, "GAME_RUNNING")
        missing = self.root / "missing"
        missing.mkdir()
        with self.assertRaises(GameLaunchError) as absent:
            launch_game(missing, running_fn=lambda: False, steam_finder=lambda _root: None)
        self.assertEqual(absent.exception.code, "GAME_EXE_MISSING")
        def fail(args, **kwargs):
            raise OSError("blocked")
        with self.assertRaises(GameLaunchError) as failed:
            launch_game(self.game, running_fn=lambda: False, popen=fail, steam_finder=lambda _root: None)
        self.assertEqual(failed.exception.code, "LAUNCH_FAILED")


if __name__ == "__main__":
    unittest.main(verbosity=2)
