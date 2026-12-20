import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import game_translation as app
from csv_translation import read_csv_rows
from ollama_client import OllamaNotStartedError
from text_translator import TextOutcome
from translator_config import Config


class GameTranslationTests(unittest.TestCase):
    def test_offer_to_start_ollama_and_continue_only_after_confirmation(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "Game"
            root.mkdir()
            workspace = Path(temporary) / "projects"
            rows = [{
                "archivo": "asset.json", "ruta_json": "$[0]", "namespace": "", "key": "1",
                "original": "Hello", "localized_actual": "", "traduccion": "",
            }]
            with patch.object(app, "_installation", return_value=(root, root, [])), \
                    patch.object(app.shutil, "which", return_value="dotnet"), \
                    patch.object(app, "_run_tool", return_value="retoc_cli 0.1.5"), \
                    patch.object(app, "_catalog", return_value=(rows, 0)) as catalog, \
                    patch.object(app, "create_translator") as factory, \
                    patch.object(app, "ollama_client") as client:
                factory.return_value.batch_size = 0
                factory.return_value.translate.return_value = TextOutcome("translated", "Hola")
                factory.return_value.check.side_effect = [OllamaNotStartedError(), OllamaNotStartedError(), None]
                client.return_value.start_local.return_value = True
                kwargs = dict(report=lambda *args: None, cancelled=lambda: False,
                              workspace=workspace, retoc_path="retoc.exe")

                with self.assertRaises(app.ScanCancelled):
                    app.translate_game(root, Config(), confirm_start_ollama=lambda: False, **kwargs)
                client.assert_not_called()
                factory.return_value.translate.assert_not_called()

                result = app.translate_game(root, Config(), confirm_start_ollama=lambda: True, **kwargs)
                client.return_value.start_local.assert_called_once()
                catalog.assert_called_once()
                self.assertEqual(result.translated, 1)

    def test_catalog_and_translation_resume_without_an_input_csv(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "Steam game"
            paks = root / "OBF" / "Content" / "Paks"
            paks.mkdir(parents=True)
            binaries = root / "OBF" / "Binaries" / "Win64"
            binaries.mkdir(parents=True)
            (binaries / "OBF-Win64-Shipping.exe").touch()
            for basename in ("global", "pakchunk0-WindowsNoEditor"):
                for extension in ("utoc", "ucas"):
                    (paks / f"{basename}.{extension}").touch()
            rows = [{
                "archivo": f"{index}.json", "ruta_json": "$[0]", "namespace": "",
                "key": str(index), "original": source, "localized_actual": "", "traduccion": "",
            } for index, source in enumerate(("First phrase", "Second phrase"))]
            workspace = Path(temporary) / "projects"
            events = []
            translations = []

            def translate(text):
                translations.append(text)
                return TextOutcome("translated", f"En español: {text}")

            def report(phase, done, total):
                events.append((phase, done, total))

            with patch.object(app, "shutil") as shutil, patch.object(app, "_run_tool") as run, \
                    patch.object(app, "_catalog", return_value=(rows, 2)) as catalog, \
                    patch.object(app, "create_translator") as factory:
                shutil.which.return_value = "dotnet"
                run.return_value = "retoc_cli 0.1.5"
                factory.return_value.batch_size = 0
                factory.return_value.translate.side_effect = translate
                first = app.translate_game(
                    root, Config(), report=report, cancelled=lambda: len(translations) == 1,
                    retoc_path="retoc.exe", workspace=workspace,
                )
                second = app.translate_game(root, Config(), report=report, cancelled=lambda: False,
                                            retoc_path="retoc.exe", workspace=workspace)
            self.assertEqual((first.translated, first.pending), (1, 1))
            self.assertEqual((second.discovered, second.translated, second.pending, second.unreadable), (2, 2, 0, 2))
            self.assertEqual(translations, ["First phrase", "Second phrase"])
            self.assertEqual(len(read_csv_rows(second.translated_csv)), 2)
            self.assertIn(("Traduciendo textos", 0, 2), events)
            self.assertIn(("Traduciendo textos", 1, 1), events)
            catalog.assert_called_once()
