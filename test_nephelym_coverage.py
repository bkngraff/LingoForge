from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from csv_translation import read_csv_rows, write_csv_atomic
from nephelym_catalog import expanded_catalog
from text_sections import coverage


class NephelymCoverageTests(unittest.TestCase):
    def test_expansion_preserves_original_and_does_not_duplicate_identity(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "juego.csv"
            player_line = dict(archivo="OBF/Content/Dialogue/NPCGreeting01.json",
                               ruta_json="$.Lines[0]", namespace="", key="one",
                               original="Hello", localized_actual="", traduccion="Hola")
            setting = dict(player_line, archivo="OBF/Content/Native/settings.json",
                           namespace="OBF", key="Resolution", original="Resolution", traduccion="")
            write_csv_atomic(source, [player_line])
            before = source.read_bytes()
            with patch("nephelym_catalog.native_rows", return_value=[player_line, setting]):
                expanded = expanded_catalog(source.parent, source)
            self.assertEqual(source.read_bytes(), before)
            rows = read_csv_rows(expanded)
            self.assertEqual([row.data for row in rows], [player_line, setting])
            groups = {name: (done, total) for name, done, total
                      in coverage(rows, lambda row: not row["traduccion"].strip())}
            self.assertEqual(groups["greetings"], (1, 1))
            self.assertEqual(groups["settings"], (0, 1))
            self.assertEqual(groups["customization"], (0, 0))
