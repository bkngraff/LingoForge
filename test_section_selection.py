import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import game_translation as app
from csv_translation import read_csv_rows, write_csv_atomic
from text_translator import TextOutcome
from translator_config import Config


class SectionSelectionTests(unittest.TestCase):
    def test_preview_and_translate_one_section_at_a_time(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "Game"
            workspace = root.parent / "projects"
            rows = [
                dict(archivo=f"OBF/Content/{folder}/a.json", ruta_json=f"$.{key}", namespace="",
                     key=key, original=source, localized_actual="", traduccion="")
                for folder, key, source in [
                    ("UI", "0", "Start"),
                    ("Items", "1", "Potion"),
                    ("Dialogue", "2", "Greetings"),
                ]
            ]
            profile = root.parent / "spanish.csv"
            write_csv_atomic(profile, [dict(rows[-1], traduccion="Saludos")])
            kwargs = dict(report=lambda *args: None, cancelled=lambda: False,
                          workspace=workspace, retoc_path="retoc.exe", profile_csv=profile)
            with (patch.object(app, "_installation", return_value=(root, root, [])),
                  patch.object(app.shutil, "which", return_value="dotnet"),
                  patch.object(app, "_run_tool", return_value="retoc_cli 0.1.5"),
                  patch.object(app, "_catalog", return_value=(rows, 1)) as scan,
                  patch.object(app, "create_translator") as engine):
                preview = app.translate_game(root, Config(), fill_missing=False, **kwargs)
                engine.assert_not_called()
                self.assertIn(("greetings", 0, 0), preview.sections)
                self.assertIn(("dialogue", 1, 1), preview.sections)
                self.assertIn(("items", 1), preview.section_files)
                self.assertEqual(preview.unreadable, 1)

                engine.return_value.batch_size = 0
                engine.return_value.translate.return_value = TextOutcome("translated", "Iniciar")
                first = app.translate_game(root, Config(), selected_sections={"menus"}, **kwargs)
                engine.return_value.translate.assert_called_once_with("Start")
                self.assertIn(("menus", 1, 1), first.sections)
                self.assertIn(("items", 0, 1), first.sections)

                engine.return_value.translate.reset_mock()
                engine.return_value.translate.return_value = TextOutcome("translated", "Poción")
                second = app.translate_game(root, Config(), selected_sections={"items"}, **kwargs)
                engine.return_value.translate.assert_called_once_with("Potion")
                self.assertEqual([row.data["traduccion"] for row in read_csv_rows(second.translated_csv)],
                                 ["Iniciar", "Poción", "Saludos"])
                scan.assert_called_once()

