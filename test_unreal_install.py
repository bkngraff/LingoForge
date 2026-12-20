import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from game_installation import detect_installation
from game_scanner import scan_game
from unreal_install import UnrealLocale


class UnrealDetectionTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        local = Path(temp.name).resolve()
        env = patch.dict(os.environ, LOCALAPPDATA=str(local))
        env.start()
        self.addCleanup(env.stop)
        self.root = local / "Game"
        self.config = local / "Example/Saved/Config"
        project = self.root / "Example"
        self.package = project / "Content/Paks/game.pak"
        for path in (project / "Binaries/Win64/Example-Win64-Shipping.exe", self.package):
            path.parent.mkdir(parents=True)
            path.touch()
        self.row = dict(archivo="Example/Content/UI.json", namespace="Example", key="Hello",
                        original="Hello", traduccion="Hola")

    def setup_config(self, platform):
        ini = self.config / platform / "Engine.ini"
        ini.parent.mkdir(parents=True)
        ini.write_bytes(b"[SystemSettings]\r\n")
        return ini

    def test_both_platforms(self):
        for platform in ("Windows", "WindowsNoEditor"):
            with self.subTest(platform=platform):
                ini = self.setup_config(platform)
                original = ini.read_bytes()
                result = detect_installation(self.root)
                self.assertEqual(result.method, "unreal")
                self.assertEqual(result.components, (ini,))
                self.assertEqual(scan_game(self.root).localization_method, result.method)
                self.assertEqual(ini.read_bytes(), original)
                adapter = UnrealLocale(ini)
                self.assertEqual(adapter.install([self.row]), 1)
                data = adapter.target.read_bytes()
                self.assertIn("Hola".encode("utf-16le"), data)
                self.assertNotIn("Nueva partida".encode("utf-16le"), data)
                self.assertIn(b"LocalizationPaths=", ini.read_bytes())
                self.assertTrue(adapter.restore())
                self.assertEqual(ini.read_bytes(), original)
                ini.unlink()

    def test_incomplete_or_ambiguous(self):
        self.assertEqual(detect_installation(self.root).method, "unreal_pending")
        self.setup_config("Windows")
        self.setup_config("WindowsNoEditor")
        self.assertEqual(detect_installation(self.root).method, "unreal_pending")
        self.package.unlink()
        self.assertEqual(detect_installation(self.root).method, "unknown")

    def test_other_game_and_existing_localization(self):
        ini = self.setup_config("Windows")
        adapter = UnrealLocale(ini)
        for path in ("OBF/Content/X.json", "Example/Content/../X.json"):
            with self.assertRaises(ValueError):
                adapter.install([dict(self.row, archivo=path)])
        ini.write_bytes(b"[Internationalization]\r\nLocalizationPaths=another")
        with self.assertRaises(ValueError):
            adapter.install([self.row])
        self.assertFalse(adapter.target.exists())
