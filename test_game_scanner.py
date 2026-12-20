import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import game_scanner
from diagnose_game import main


class GameScannerTests(unittest.TestCase):
    def make_game(self, root):
        exe = root / "OBF" / "Binaries" / "Win64" / "OBF-Win64-Shipping.exe"
        paks = root / "OBF" / "Content" / "Paks"
        paks.mkdir(parents=True)
        exe.parent.mkdir(parents=True)
        exe.write_bytes(b"fixture")
        (paks / "global.utoc").write_bytes(b"fixture")
        (paks / "global.ucas").write_bytes(b"fixture")
        (paks / "pakchunk0-WindowsNoEditor.pak").write_bytes(b"fixture")
        (paks / "pakchunk0-WindowsNoEditor.sig").write_bytes(b"fixture")
        return exe, paks

    def test_detects_shipping_executable_and_pak_iostore_files(self):
        with tempfile.TemporaryDirectory(prefix="LingoForge test ") as temp:
            root = Path(temp) / "Breeders of the Nephelym"
            exe, paks = self.make_game(root)

            report = game_scanner.scan_game(root, probe_retoc=False)

            self.assertTrue(report.directory_exists)
            self.assertEqual((exe.relative_to(root).as_posix(),), report.executables)
            self.assertEqual((paks.relative_to(root).as_posix(),), report.paks_directories)
            self.assertEqual(4, len(report.package_files))
            self.assertIsNone(report.engine_version)
            self.assertFalse(report.engine_version_confirmed)

    def test_scanner_does_not_read_or_modify_asset_content(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            self.make_game(root)
            content = root / "OBF" / "Content" / "Paks" / "global.ucas"
            before = content.read_bytes()

            game_scanner.scan_game(root, probe_retoc=False)

            self.assertEqual(before, content.read_bytes())

    def test_missing_folder_is_reported_without_exception(self):
        with tempfile.TemporaryDirectory() as temp:
            missing = Path(temp) / "does not exist"
            report = game_scanner.scan_game(missing, probe_retoc=False)
            self.assertFalse(report.directory_exists)
            self.assertEqual((), report.package_files)

    def test_retoc_probe_uses_fixed_shell_free_commands_and_limits_output(self):
        with tempfile.TemporaryDirectory() as temp:
            exe = Path(temp) / "retoc.exe"
            exe.write_bytes(b"fixture")
            completed = type("Completed", (), {"stdout": "x" * 2000, "stderr": "", "returncode": 0})()
            with patch("game_scanner.subprocess.run", return_value=completed) as run:
                result = game_scanner.diagnose_retoc(exe)

            self.assertTrue(result.available)
            self.assertEqual(3, run.call_count)
            for call in run.call_args_list:
                args, kwargs = call
                self.assertFalse(kwargs["shell"])
                self.assertEqual(game_scanner.PROBE_TIMEOUT_SECONDS, kwargs["timeout"])
                self.assertNotIn("--aes-key", args[0])
            self.assertEqual(game_scanner.MAX_PROBE_OUTPUT_CHARS, len(result.commands[0].output))

    def test_path_match_is_reported_without_running_executable(self):
        with tempfile.TemporaryDirectory() as temp:
            exe = Path(temp) / "retoc.exe"
            exe.write_bytes(b"fixture")
            with patch("game_scanner.shutil.which", return_value=str(exe)), patch(
                "game_scanner.subprocess.run"
            ) as run:
                result = game_scanner.diagnose_retoc()
            self.assertTrue(result.available)
            self.assertFalse(result.probed)
            self.assertIn("no se ejecutó", result.error)
            run.assert_not_called()

    def test_retoc_probe_timeout_is_reported_and_other_probes_continue(self):
        with tempfile.TemporaryDirectory() as temp:
            exe = Path(temp) / "retoc.exe"
            exe.write_bytes(b"fixture")
            with patch(
                "game_scanner.subprocess.run",
                side_effect=[game_scanner.subprocess.TimeoutExpired("retoc", 10),
                             type("Completed", (), {"stdout": "help", "stderr": "", "returncode": 0})(),
                             type("Completed", (), {"stdout": "help", "stderr": "", "returncode": 0})()],
            ):
                result = game_scanner.diagnose_retoc(exe)
            self.assertEqual(3, len(result.commands))
            self.assertIn("Timeout", result.commands[0].error)
            self.assertEqual(0, result.commands[1].return_code)

    def test_json_cli_emits_machine_readable_report(self):
        with tempfile.TemporaryDirectory() as temp:
            self.make_game(Path(temp))
            with patch("builtins.print") as print_mock:
                code = main([temp, "--json"])
            payload = json.loads(print_mock.call_args.args[0])
            self.assertEqual(0, code)
            self.assertTrue(payload["directory_exists"])
            self.assertFalse(payload["engine_version_confirmed"])

    def test_invalid_root_returns_nonzero(self):
        with tempfile.TemporaryDirectory() as temp:
            with patch("builtins.print"):
                code = main([str(Path(temp) / "missing"), "--json"])
            self.assertEqual(2, code)

    def test_discovers_steam_game_from_library_manifests(self):
        with tempfile.TemporaryDirectory(prefix="Steam Libraries ") as temp:
            steam = Path(temp) / "Steam"
            library = Path(temp) / "Juegos secundarios"
            (steam / "steamapps").mkdir(parents=True)
            app = library / "steamapps" / "common" / "Breeders of the Nephelym"
            app.mkdir(parents=True)
            (steam / "steamapps" / "libraryfolders.vdf").write_text(
                '"libraryfolders" { "0" { "path" "' + str(steam).replace("\\", "\\\\") + '" } '
                '"1" { "path" "' + str(library).replace("\\", "\\\\") + '" } }',
                encoding="utf-8",
            )
            (library / "steamapps" / "appmanifest_12345.acf").write_text(
                '"AppState" { "appid" "12345" "name" "Breeders of the Nephelym" '
                '"installdir" "Breeders of the Nephelym" }',
                encoding="utf-8",
            )

            installs = game_scanner.discover_steam_games(
                "Breeders of the Nephelym", steam_roots=(steam,)
            )

            self.assertEqual(1, len(installs))
            self.assertEqual("12345", installs[0].app_id)
            self.assertEqual(str(app.resolve()), installs[0].install_path)
            self.assertEqual(str(library.resolve()), installs[0].library_path)

    def test_steam_discovery_requires_exact_manifest_name_and_existing_install(self):
        with tempfile.TemporaryDirectory() as temp:
            steam = Path(temp)
            steamapps = steam / "steamapps"
            steamapps.mkdir()
            (steamapps / "appmanifest_1.acf").write_text(
                '"AppState" { "name" "Breeders of the Nephelym Demo" "installdir" "Demo" }',
                encoding="utf-8",
            )
            (steamapps / "appmanifest_2.acf").write_text(
                '"AppState" { "name" "Breeders of the Nephelym" "installdir" "Missing" }',
                encoding="utf-8",
            )
            self.assertEqual(
                (),
                game_scanner.discover_steam_games(
                    "Breeders of the Nephelym", steam_roots=(steam,)
                ),
            )


if __name__ == "__main__":
    unittest.main()
