"""Verified Unreal configuration and catalogue matching for OBF 0.761.13."""
from pathlib import Path
import os

from csv_translation import row_key, CsvFormatError, CsvRow, read_csv_rows
from game_translation import _installation, _project_key, project_directory
from language_profiles import merge_profile
from nephelym_catalog import expanded_catalog
from translator_config import load_config
from unreal_install import UnrealLocale, locres

MENU_ES = {
    "NewGame": ("New Game", "Nueva partida"),
    "LoadGame": ("Load Game", "Cargar partida"),
    "Settings": ("Settings", "Ajustes"),
    "ExitGame": ("Exit Game", "Salir del juego"),
}


class NephelymLocale(UnrealLocale):
    method = "ui.install.nephelym"

    def __init__(self, root):
        self.root = root
        super().__init__(Path(os.environ["LOCALAPPDATA"]) / "OBF/Saved/Config/WindowsNoEditor/Engine.ini")

    def _payload(self, rows):
        root, _, files = _installation(self.root)
        config = load_config()
        catalog = project_directory() / _project_key(root, files, config) / "juego.csv"
        try:
            catalog = expanded_catalog(root, catalog)
            matched, count, total = merge_profile(
                read_csv_rows(catalog), [CsvRow(i, i+2, row, row_key(row)) for i, row in enumerate(rows)],
                config.extra_protect_patterns)
        except (FileNotFoundError, CsvFormatError) as exc:
            raise ValueError("ui.install.rescan") from exc
        if count != total or not count:
            raise ValueError("ui.install.rescan")
        menu = MENU_ES if config.target_lang_code.lower().split("-")[0] == "es" else None
        if menu:
            translated_keys = {row["key"] for row in matched
                               if row["namespace"] == "OBF" and row["traduccion"].strip()}
            menu = {key: pair for key, pair in menu.items() if key not in translated_keys}
        return locres(matched, menu), count
