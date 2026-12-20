from pathlib import Path
import os
import tempfile
import unittest
from unittest.mock import patch

from nephelym_install import NephelymLocale
from unreal_install import locres


class NativeTranslationTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        local = Path(temp.name)
        env = patch.dict(os.environ, LOCALAPPDATA=str(local))
        env.start()
        self.addCleanup(env.stop)
        self.adapter = NephelymLocale(local)
        self.adapter.ini.parent.mkdir(parents=True)
        self.original = b"[Core.System]\r\nPaths=Test\r\n"
        self.adapter.ini.write_bytes(self.original)
        self.row = dict(archivo="a.json", ruta_json="x", namespace="", key="abc",
                        original="New Game", traduccion="Nueva partida", localized_actual="")
        from csv_translation import write_csv_atomic
        write_csv_atomic(local / "juego.csv", [self.row])
        for name, result in [("_installation", (local, None, [])), ("_project_key", "."),
                             ("project_directory", local)]:
            mock = patch("nephelym_install." + name, return_value=result)
            mock.start()
            self.addCleanup(mock.stop)

    def test_crc_and_duplicates(self):
        data = locres([self.row, self.row])
        self.assertEqual(data.count(bytes.fromhex("d6a07531")), 1)
        with self.assertRaises(ValueError):
            locres([self.row, dict(self.row, traduccion="Otro")])

    def test_restore_preserves_settings(self):
        a = self.adapter
        self.assertEqual(a.install([self.row]), 1)
        self.assertEqual(a.backup.read_bytes(), self.original)
        extra = b"[Settings]\r\nx=1\r\n"
        a.ini.write_bytes(a.ini.read_bytes() + extra)
        self.assertTrue(a.restore())
        self.assertEqual(a.ini.read_bytes(), self.original + extra)
        self.assertFalse(a.target.exists())

    def test_changed_resource(self):
        a = self.adapter
        a.install([self.row])
        a.target.write_bytes(b"changed")
        with self.assertRaises(ValueError):
            a.restore()
        self.assertTrue(a.backup.is_file())

    def test_foreign_csv(self):
        with self.assertRaises(ValueError):
            self.adapter.install([dict(self.row, key="foreign")])
        self.assertEqual(self.adapter.ini.read_bytes(), self.original)

