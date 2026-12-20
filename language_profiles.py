"""Copias locales de traducciones por instalación, independientes de los archivos del juego."""
from __future__ import annotations

import hashlib
import os
import re
import tempfile
from collections import defaultdict
from pathlib import Path, PurePosixPath

from csv_translation import read_csv_rows, write_csv_atomic
from variable_protection import same_variables


ORIGINAL = "Original (inglés)"


class ProfileError(ValueError):
    pass


class LanguageProfiles:
    def __init__(self, workspace: Path, game_root: Path, patterns=()):
        root = game_root.resolve()
        location = os.path.normcase(str(root))
        self.directory = workspace.resolve() / hashlib.sha256(location.encode("utf-8")).hexdigest()[:24]
        if self.directory.is_relative_to(root):
            raise ProfileError("Los perfiles se guardan fuera de la instalación.")
        self.patterns = patterns

    def translations(self) -> dict[str, Path]:
        return {path.stem[len("idioma-"):]: path for path in sorted(self.directory.glob("idioma-*.csv"))
                if path.is_file()}

    def selected(self) -> str:
        try:
            chosen = (self.directory / "seleccion.txt").read_text(encoding="utf-8")
        except FileNotFoundError:
            return ORIGINAL
        return chosen if chosen in self.translations() else ORIGINAL

    def select(self, name: str):
        if name != ORIGINAL and name not in self.translations():
            raise ProfileError("Ese perfil no está disponible.")
        self.directory.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=self.directory) as temporary:
            staged = Path(temporary) / "seleccion.txt"
            staged.write_text(name, encoding="utf-8")
            os.replace(staged, self.directory / "seleccion.txt")

    def import_csv(self, name: str, source: Path) -> tuple[Path, int]:
        name = name.strip()
        if (not re.fullmatch(r"[\w][\w -]{0,47}", name)
                or name.casefold() in {"original", ORIGINAL.casefold()}):
            raise ProfileError("Elegí un nombre de hasta 48 caracteres con letras, números, espacios o guiones.")
        rows = read_csv_rows(source)
        count = 0
        for row in rows:
            data = row.data
            if not data["traduccion"].strip():
                continue
            if not data["original"].strip():
                raise ProfileError(f"La fila {row.number} tiene traducción pero le falta el texto original.")
            if not same_variables(data["original"], data["traduccion"], self.patterns):
                raise ProfileError(f"La fila {row.number} cambió las variables del original.")
            count += 1
        if not count:
            raise ProfileError("El CSV no contiene traducciones para guardar.")
        self.directory.mkdir(parents=True, exist_ok=True)
        destination = self.directory / f"idioma-{name}.csv"
        if any(saved.casefold() == name.casefold() for saved in self.translations()):
            raise ProfileError("Ya existe un perfil con ese nombre. Elegí otro para guardar esta versión.")
        with tempfile.TemporaryDirectory(dir=self.directory) as temporary:
            staged = Path(temporary) / "traduccion.csv"
            write_csv_atomic(staged, [row.data for row in rows])
            try:
                # Publish a complete copy while reserving the name exclusively.
                os.link(staged, destination)
            except FileExistsError:
                raise ProfileError("Ya existe un perfil con ese nombre.") from None
        self.select(name)
        return destination, count


def _parts(path: str) -> tuple[str, ...]:
    path = path.replace("\\", "/")
    relative = PurePosixPath(path)
    if relative.is_absolute() or ":" in path or ".." in relative.parts or relative.suffix.casefold() != ".json":
        return ()
    return tuple(part.casefold() for part in relative.parts)


def _identity(data):
    return (data["namespace"], data["key"], data["original"])


def merge_profile(catalog, imported, patterns=()):
    """Vincula por ruta, namespace, clave y texto original. Omite referencias ambiguas."""
    targets = defaultdict(list)
    for row in catalog:
        if row.data["key"]:
            targets[_identity(row.data)].append(row)
    matched = defaultdict(list)
    available = 0
    for row in imported:
        data = row.data
        if not data["traduccion"].strip() or not data["original"].strip():
            continue
        available += 1
        source_path = _parts(data["archivo"])
        if not source_path or not same_variables(data["original"], data["traduccion"], patterns):
            continue
        candidates = [candidate for candidate in targets[_identity(data)]
                      if _parts(candidate.data["archivo"])[-len(source_path):] == source_path]
        if len(candidates) > 1:
            candidates = [candidate for candidate in candidates
                          if candidate.data["ruta_json"] == data["ruta_json"]]
        if len(candidates) == 1:
            matched[candidates[0].index].append(data["traduccion"])

    merged = []
    reused = 0
    for row in catalog:
        data = dict(row.data)
        values = set(matched.get(row.index, ()))
        if len(values) == 1:
            data["traduccion"] = values.pop()
            reused += 1
        merged.append(data)
    return merged, reused, available
