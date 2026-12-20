"""Install and restore Luanti text translations in a mod's documented locale folder."""
from __future__ import annotations

import base64
from collections import Counter
from dataclasses import dataclass
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import stat
from install_files import _atomic

from game_translation import _project_lock, project_directory


class InstallError(ValueError):
    pass


_ARG = re.compile(r"@LUANTI_ARG_([1-9])@")
_DOMAIN = re.compile(r"[a-z0-9_]+")
_LOCALE = re.compile(r"[a-z]{2,3}(?:_[A-Za-z0-9]{2,8}){0,2}")


def _decode(value):
    if _ARG.search(value):
        raise InstallError("El texto original contiene un marcador reservado de Luanti.")
    pieces = iter(value)
    result = []
    for char in pieces:
        if char != "@":
            result.append(char)
            continue
        escaped = next(pieces, "")
        if escaped in ("@", "=", "n"):
            result.append("\n" if escaped == "n" else escaped)
        elif escaped and escaped in "123456789":
            result.append(f"@LUANTI_ARG_{escaped}@")
        else:
            raise InstallError("El archivo .tr contiene un escape que LingoForge no admite.")
    return "".join(result)


def _encode(value):
    if "\x00" in value or "\r" in value or value != value.strip():
        raise InstallError("Hay un texto con espacios exteriores o caracteres que no admite el formato .tr.")
    parts = re.split(r"(@LUANTI_ARG_[1-9]@)", value)
    return "".join(
        "@" + match[1] if (match := _ARG.fullmatch(part))
        else part.replace("@", "@@").replace("=", "@=").replace("\n", "@n")
        for part in parts
    )


def _read_tr(data, domain):
    entries = {}
    active = None
    for line in data.decode("utf-8-sig").split("\n"):
        line = line.removesuffix("\r")
        if not line or line.startswith("#"):
            if line.startswith("# textdomain:"):
                active = line.partition(":")[2].strip()
                if active != domain:
                    raise InstallError("El dominio de traducción no coincide con el mod.")
            continue
        if active != domain:
            raise InstallError("El archivo .tr debe declarar el dominio del mod.")
        index = 0
        while index < len(line) and line[index] != "=":
            index += 2 if line[index] == "@" else 1
        if index >= len(line):
            raise InstallError("Hay una línea .tr sin separador o con un salto de línea literal.")
        key, text = _decode(line[:index]), _decode(line[index + 1:])
        if not key or key in entries:
            raise InstallError("El archivo .tr tiene un texto original vacío o duplicado.")
        entries[key] = text
    return entries


def _digest(data):
    return sha256(data).hexdigest() if data is not None else None


@dataclass(frozen=True)
class LuantiLocale:
    folder: Path
    domain: str
    language: str
    workspace: Path

    @classmethod
    def inspect(cls, folder, language, *, workspace=None):
        root = Path(folder).resolve(strict=True)
        config = root / "mod.conf"
        if not config.is_file() or config.is_symlink() or not _LOCALE.fullmatch(language):
            raise InstallError("Elegí una carpeta de mod de Luanti y un código de idioma válido, como es o pt_BR.")
        values = {}
        for line in config.read_text(encoding="utf-8-sig").splitlines():
            if not line.lstrip().startswith("#") and "=" in line:
                key, value = line.split("=", 1)
                values[key.strip()] = value.strip()
        name = values.get("name", "")
        domain = values.get("textdomain", name)
        locale = root / "locale"
        if (not _DOMAIN.fullmatch(name) or not _DOMAIN.fullmatch(domain)
                or not locale.is_dir() or locale.resolve() != locale):
            raise InstallError("El mod requiere un dominio válido y una carpeta locale real.")
        base = Path(workspace or project_directory().parent / "installed").resolve()
        if base.is_relative_to(root):
            raise InstallError("La copia de seguridad debe guardarse fuera del mod.")
        return cls(locale, domain, language, base)

    @property
    def target(self):
        return self.folder / f"{self.domain}.{self.language}.tr"

    @property
    def state_dir(self):
        key = sha256(os.path.normcase(str(self.target)).encode("utf-8")).hexdigest()
        return self.workspace / key

    def _target_bytes(self):
        if (self.target.is_symlink() or self.folder.resolve() != self.folder
                or (self.target.exists() and not self.target.is_file())):
            raise InstallError("El destino tiene que ser un archivo normal dentro de locale.")
        try:
            return self.target.read_bytes()
        except FileNotFoundError:
            return None

    def _source(self):
        if any(self.target.with_suffix(suffix).exists() for suffix in (".po", ".mo")):
            raise InstallError("El mod usa PO o MO para este idioma. Este instalador solo admite archivos .tr.")
        # Luanti's translation template may use either standard name.
        candidates = (self.folder / f"{self.domain}.tr", self.folder / "template.txt")
        for path in candidates:
            if path.is_file() and not path.is_symlink():
                entries = _read_tr(path.read_bytes(), self.domain)
                if entries:
                    return entries
        raise InstallError("No encontré una plantilla .tr con textos de origen en locale.")

    def catalog(self):
        existing = self._target_bytes()
        translated = _read_tr(existing, self.domain) if existing is not None else {}
        return [
            {"archivo": self.target.name, "ruta_json": "", "namespace": self.domain,
             "key": _encode(source), "original": source, "localized_actual": translated.get(source, ""),
             "traduccion": ""}
            for source in self._source()
        ]

    def actions(self):
        """Check the selected language without creating folders or changing files."""
        current = self._target_bytes()
        saved = self._journal()
        # Restore can remain available even if the mod no longer has a .tr template.
        reason = None
        try:
            self.catalog()
        except (OSError, UnicodeError, InstallError) as exc:
            reason = str(exc)
        if saved is None:
            return not reason, not reason, False, reason
        original, installed, _ = saved
        if current != original and _digest(current) != installed:
            return not reason, False, False, "ui.install.outside_change"
        return not reason, False, True, reason

    def _journal(self):
        try:
            raw = json.loads((self.state_dir / "state.json").read_bytes())
        except FileNotFoundError:
            return None
        except (UnicodeError, json.JSONDecodeError) as exc:
            raise InstallError("La copia de seguridad está dañada. Se conservó el archivo actual.") from exc
        try:
            before = None if raw["original"] is None else base64.b64decode(raw["original"], validate=True)
            installed = raw["installed"]
            mode = raw["mode"]
            if (raw["version"] != 1 or not re.fullmatch(r"[0-9a-f]{64}", installed)
                    or raw["original_hash"] != _digest(before)
                    or (mode is not None and (type(mode) is not int or not 0 <= mode <= 0o777))):
                raise ValueError
        except (KeyError, TypeError, ValueError) as exc:
            raise InstallError("La copia de seguridad está dañada. Se conservó el archivo actual.") from exc
        return before, installed, mode

    def install(self, rows):
        self.state_dir.mkdir(parents=True, exist_ok=True)
        with _project_lock(self.state_dir):
            sources = self._source()
            current = self._target_bytes()
            journal = self._journal()
            if journal and _digest(current) != _digest(journal[0]):
                raise InstallError("Restaurá el original antes de instalar otra traducción.")
            values = _read_tr(current, self.domain) if current is not None else {}
            changed = set()
            for row in rows:
                translation = row["traduccion"]
                if not translation.strip():
                    continue
                source = row["original"]
                if (row["archivo"] != self.target.name or row["namespace"] != self.domain
                        or source not in sources or row["key"] != _encode(source) or source in changed):
                    raise InstallError("El CSV no coincide con el mod, idioma o plantilla actual.")
                if row["localized_actual"] != values.get(source, ""):
                    raise InstallError("El idioma del mod cambió desde que preparaste el CSV. Prepará un catálogo nuevo.")
                if Counter(_ARG.findall(source)) != Counter(_ARG.findall(translation)):
                    raise InstallError("La traducción cambió los argumentos del texto original.")
                _encode(translation)
                values[source] = translation
                changed.add(source)
            if not changed:
                raise InstallError("El CSV no contiene traducciones para instalar.")
            result = (f"# textdomain: {self.domain}\n" + "".join(
                f"{_encode(key)}={_encode(value)}\n" for key, value in values.items()
            )).encode("utf-8")
            if current == result:
                return len(changed)
            mode = stat.S_IMODE(self.target.stat().st_mode) & 0o777 if current is not None else None
            record = {"version": 1, "original": base64.b64encode(current).decode("ascii") if current is not None else None,
                      "original_hash": _digest(current), "installed": _digest(result), "mode": mode}
            _atomic(self.state_dir / "state.json", json.dumps(record).encode("utf-8"))
            if self._target_bytes() != current:
                raise InstallError("El archivo cambió durante la operación.")
            _atomic(self.target, result, mode)
            if self._target_bytes() != result:
                raise InstallError("No se pudo verificar el archivo instalado. La copia sigue guardada.")
            return len(changed)

    def restore(self):
        self.state_dir.mkdir(parents=True, exist_ok=True)
        with _project_lock(self.state_dir):
            journal = self._journal()
            if journal is None:
                return False
            original, installed, mode = journal
            current = self._target_bytes()
            if current != original:
                if _digest(current) != installed:
                    raise InstallError("El archivo cambió fuera de LingoForge. Se conservó el archivo actual.")
                if original is None:
                    self.target.unlink()
                else:
                    _atomic(self.target, original, mode)
            if self._target_bytes() != original:
                raise InstallError("No se pudo verificar la restauración. La copia sigue guardada.")
            (self.state_dir / "state.json").unlink()
            return True
