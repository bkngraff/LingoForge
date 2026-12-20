import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import ue4_builder


class AssetNameTests(unittest.TestCase):
    def test_asset_filter_accepts_json_paths_from_csv_on_windows_and_posix(self):
        self.assertEqual("DemoPrompt", ue4_builder._asset_filter("DemoWidget/Default/DemoPrompt.json"))
        self.assertEqual("DemoPrompt", ue4_builder._asset_filter(r"DemoWidget\Default\DemoPrompt.json"))

    def test_empty_asset_name_is_refused(self):
        with self.assertRaises(ue4_builder.UnrealBuildError):
            ue4_builder._asset_filter("folder/.json")

    def test_tool_version_mismatch_is_refused(self):
        executable = Path("retoc.exe")
        with patch("ue4_builder._run", return_value=b"retoc_cli 0.1.6\n"):
            with self.assertRaisesRegex(ue4_builder.UnrealBuildError, "requiere retoc_cli 0.1.5"):
                ue4_builder._require_tool_version(executable, ue4_builder.RETOC_VERSION)


class SafetyTests(unittest.TestCase):
    def test_csv_row_with_lost_variable_is_refused_before_tool_invocation(self):
        row = {
            "archivo": "Dialogue/Test.json",
            "key": "key-1",
            "original": "Hello @BREEDER_NAME@",
            "traduccion": "Hola",
        }
        with patch("ue4_builder.build_single_asset_overlay") as build:
            with self.assertRaises(ue4_builder.UnrealBuildError):
                ue4_builder.build_csv_row_overlay(
                    ".", ".", row=row, retoc_exe="retoc.exe", repak_exe="repak.exe", output_parent="out"
                )
        build.assert_not_called()

    def test_output_inside_game_installation_is_refused(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "Game"
            paks = root / "OBF" / "Content" / "Paks"
            paks.mkdir(parents=True)
            (paks / "global.utoc").write_bytes(b"read-only fixture")
            retoc = Path(temp) / "retoc.exe"
            repak = Path(temp) / "repak.exe"
            retoc.write_bytes(b"fixture")
            repak.write_bytes(b"fixture")
            with self.assertRaisesRegex(ue4_builder.UnrealBuildError, "fuera de la instalación"):
                ue4_builder.build_single_asset_overlay(
                    root,
                    paks,
                    asset_file="DemoPrompt.json",
                    text_key="key",
                    expected_source="source",
                    translation="translation",
                    retoc_exe=retoc,
                    repak_exe=repak,
                    output_parent=root / "ModOutput",
                    dotnet_exe="dotnet",
                )

    def test_publish_retries_name_taken_by_concurrent_build(self):
        with tempfile.TemporaryDirectory() as temp:
            parent = Path(temp)
            stage = parent / "staging"
            stage.mkdir()
            calls = []
            real_rename = ue4_builder.os.rename

            def race_once(source, destination):
                calls.append(destination)
                if len(calls) == 1:
                    Path(destination).mkdir()
                    raise FileExistsError(str(destination))
                return real_rename(source, destination)

            with patch("ue4_builder.os.rename", side_effect=race_once):
                result = ue4_builder._move_to_unique_folder(stage, parent, "LingoForge_Test")

            self.assertEqual(parent / "LingoForge_Test_2", result)
            self.assertTrue(result.is_dir())


if __name__ == "__main__":
    unittest.main()
