import unittest

from text_sections import section


class ControlsSectionTests(unittest.TestCase):
    def test_control_labels_from_different_catalogs(self):
        entries = [
            {"archivo": "Project/Content/Input/Options.json", "original": "Clear"},
            {"archivo": r"Project\Content\UI\Options.json", "key": "KeybindScreen.Cancel"},
            {"ruta_json": "$.options.hotkeys[0].label", "original": "Open map"},
            {"namespace": "InputKeys", "key": "SpaceBar", "original": "Space Bar"},
            {"archivo": "example.es.tr", "key": "Move Forward", "original": "Move Forward"},
            {"archivo": "something.csv", "original": "Press any key to continue"},
        ]
        for row in entries:
            with self.subTest(row=row):
                self.assertEqual(section(row), "controls")

    def test_dialogue_and_item_names_stay_in_their_groups(self):
        self.assertEqual(section({"archivo": "Game/Dialogue/Npc.json", "original": "Jump"}), "dialogue")
        self.assertEqual(section({"archivo": "Game/Items/DungeonKey.json", "key": "Key"}), "items")
        self.assertEqual(section({"archivo": "Game/UI/Main.json", "original": "Continue"}), "menus")
