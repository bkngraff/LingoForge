import csv
import json
import tempfile
import unittest
from pathlib import Path
import nephelym_translator as app

class TranslatorTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name) / "Dialogue"
        self.root.mkdir()
        self.source = [
            {"Type": "Class", "Name": "Sample_C"},
            {"Properties": {"SessionData": {"Lines": [
                {"Namespace": "", "Key": "KEY_A", "SourceString": "Hello", "LocalizedString": "Hello"},
                {"Namespace": "", "Key": "KEY_B", "SourceString": "Goodbye", "LocalizedString": "Goodbye"}
            ]}}}
        ]
        (self.root / "Sample.json").write_text(json.dumps(self.source), encoding="utf-8")

    def tearDown(self):
        self.temp.cleanup()

    def test_extracts_nested_text_entries(self):
        found = list(app.walk_strings(app.load_json(self.root / "Sample.json")))
        self.assertEqual(len(found), 2)
        self.assertEqual(found[0][0]["Key"], "KEY_A")

    def test_apply_identity_contains_json_location(self):
        data = app.load_json(self.root / "Sample.json")
        found = list(app.walk_strings(data))
        entry, json_path = found[0]
        identity = ("Sample.json", json_path, "", entry["Key"])
        self.assertEqual(identity[1], "$[1].Properties.SessionData.Lines[0]")
        self.assertEqual(identity[0], "Sample.json")
        self.assertEqual(identity[3], "KEY_A")

    def test_csv_name_does_not_overwrite_existing(self):
        (self.root / app.CSV_BASE_NAME).write_text("existing", encoding="utf-8")
        self.assertEqual(app.next_csv_path(self.root).name, "dialogos_para_traducir_2.csv")

    def test_apply_only_changes_localized_string(self):
        data = app.load_json(self.root / "Sample.json")
        entry, json_path = list(app.walk_strings(data))[0]
        translations = {("Sample.json", json_path, "", "KEY_A"): "Hola"}
        matched, skipped = set(), []
        updated = app.apply_translations_to_data(data, "Sample.json", translations, matched, skipped)
        self.assertEqual(updated, 1)
        changed = list(app.walk_strings(data))[0][0]
        self.assertEqual(changed["LocalizedString"], "Hola")
        self.assertEqual(changed["SourceString"], "Hello")
        self.assertEqual(changed["Key"], "KEY_A")
        self.assertEqual(skipped, [])

    def test_apply_refuses_translation_that_alters_variables(self):
        data = [{"Namespace": "", "Key": "K1", "SourceString": "Hi @BREEDER_NAME@", "LocalizedString": "Hi @BREEDER_NAME@"},
                {"Namespace": "", "Key": "K2", "SourceString": "Yo @WORLD_NAME@", "LocalizedString": "Yo @WORLD_NAME@"}]
        translations = {("f.json", "$[0]", "", "K1"): "Hola @NOMBRE_DEL_CRÍA@",
                        ("f.json", "$[1]", "", "K2"): "Yo @WORLD_NAME@ (ok)"}
        matched, skipped = set(), []
        updated = app.apply_translations_to_data(data, "f.json", translations, matched, skipped)
        self.assertEqual(updated, 1)
        self.assertEqual(data[0]["LocalizedString"], "Hi @BREEDER_NAME@")      # intacto
        self.assertEqual(data[1]["LocalizedString"], "Yo @WORLD_NAME@ (ok)")
        self.assertEqual([item[2] for item in skipped], ["K1"])

    def test_csv_fields_are_the_seven_columns(self):
        self.assertEqual(app.CSV_FIELDS, ["archivo", "ruta_json", "namespace", "key",
                                          "original", "localized_actual", "traduccion"])

if __name__ == "__main__":
    unittest.main()
