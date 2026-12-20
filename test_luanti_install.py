from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from luanti_install import InstallError, LuantiLocale
from game_installation import detect_installation


class LuantiInstallTests(unittest.TestCase):
    def setUp(self):
        self.temporary = TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        root = Path(self.temporary.name)
        mod = root / "probe"
        locale = mod / "locale"
        locale.mkdir(parents=True)
        (mod / "mod.conf").write_text("name = probe\n", encoding="utf-8")
        (locale / "template.txt").write_text("# textdomain: probe\nHello, @1!=\n", encoding="utf-8")
        self.adapter = LuantiLocale.inspect(mod, "es", workspace=root / "backup")

    def translated(self):
        rows = self.adapter.catalog()
        rows[0]["traduccion"] = "Hola, @LUANTI_ARG_1@!"
        return rows

    def test_existing_locale_is_restored_byte_for_byte(self):
        original = b"# textdomain: probe\r\nHello, @1!=Buenas, @1!\r\n"
        self.adapter.target.write_bytes(original)
        rows = self.translated()
        self.assertEqual(self.adapter.install(rows), 1)
        self.assertIn(b"Hello, @1!=Hola, @1!", self.adapter.target.read_bytes())
        self.assertTrue(self.adapter.restore())
        self.assertEqual(self.adapter.target.read_bytes(), original)
        self.assertFalse(self.adapter.restore())

    def test_new_locale_is_removed_on_restore(self):
        self.adapter.install(self.translated())
        self.assertTrue(self.adapter.restore())
        self.assertFalse(self.adapter.target.exists())

    def test_wrong_csv_and_modified_installed_file_are_rejected(self):
        rows = self.translated()
        rows[0]["traduccion"] = "Hola"
        with self.assertRaises(InstallError):
            self.adapter.install(rows)
        self.assertFalse(self.adapter.target.exists())
        self.adapter.install(self.translated())
        outside_change = b"# textdomain: probe\nHello, @1!=Saludos, @1!\n"
        self.adapter.target.write_bytes(outside_change)
        with self.assertRaises(InstallError):
            self.adapter.restore()
        self.assertEqual(self.adapter.target.read_bytes(), outside_change)

    def test_stale_catalog_does_not_replace_newer_original(self):
        rows = self.translated()
        original = b"# textdomain: probe\nHello, @1!=Buenas, @1!\n"
        self.adapter.target.write_bytes(original)
        with self.assertRaises(InstallError):
            self.adapter.install(rows)
        self.assertEqual(self.adapter.target.read_bytes(), original)

    def test_installation_method_is_selected_from_the_folder(self):
        root = Path(self.temporary.name)
        self.assertEqual(detect_installation(root).method, "unknown")
        game = root / "game"
        mods = game / "mods"
        mods.mkdir(parents=True)
        (game / "game.conf").touch()
        mod = mods / "probe"
        self.adapter.folder.parent.rename(mod)
        detected = detect_installation(game)
        self.assertEqual(detected.method, "luanti_tr")
        self.assertEqual(detected.components, (mod.resolve(),))
        self.assertEqual(detect_installation(mod).components, detected.components)
        self.assertEqual(detected.editable_locale(detected.components[0], "es").domain, "probe")

        engine = root / "engine"
        (engine / "bin").mkdir(parents=True)
        (engine / "bin" / "luanti.exe").touch()
        (engine / "games").mkdir()
        game.rename(engine / "games" / "game")
        self.assertEqual(len(detect_installation(engine).components), 1)

        obf = root / "OBF"
        (obf / "Binaries" / "Win64").mkdir(parents=True)
        (obf / "Binaries" / "Win64" / "OBF-Win64-Shipping.exe").touch()
        (obf / "Content" / "Paks").mkdir(parents=True)
        self.assertEqual(detect_installation(root).method, "nephelym")
        with self.assertRaises(ValueError):
            detect_installation(root).editable_locale(mod, "es")

    def test_restore_remains_available_after_template_disappears(self):
        self.assertEqual(self.adapter.actions()[:3], (True, True, False))
        self.adapter.install(self.translated())
        self.assertEqual(self.adapter.actions()[:3], (True, False, True))
        (self.adapter.folder / "template.txt").unlink()
        self.assertEqual(self.adapter.actions()[:3], (False, False, True))
        self.assertTrue(self.adapter.restore())
