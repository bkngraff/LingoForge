"""Install external Unreal text resources in the current Windows user profile."""
from collections import defaultdict
from hashlib import sha256
from pathlib import Path, PurePosixPath
import os
import struct
import zlib

from game_translation import _project_lock
from install_files import _atomic
from translator_config import load_config
from variable_protection import same_variables

def _string(value):
    if "\0" in value:
        raise ValueError("NUL in localization text")
    data = (value + "\0").encode("utf-16le")
    return struct.pack("<i", -len(data) // 2) + data


def locres(rows, menu=None):
    groups = defaultdict(dict)
    for row in rows:
        if not row["traduccion"].strip():
            continue
        key = row["key"]
        group = groups[row["namespace"]]
        pair = row["original"], row["traduccion"]
        if not key or group.setdefault(key, pair) != pair:
            raise ValueError(f"Conflicting translation key: {key}")
    if not groups:
        raise ValueError("ui.install.review")
    if menu:
        groups["OBF"].update(menu)
    # Legacy FTextLocalizationResource. FCrc::StrCrc32 pads each TCHAR to 4 bytes.
    result = bytearray(struct.pack("<I", len(groups)))
    for namespace, entries in groups.items():
        result += _string(namespace) + struct.pack("<I", len(entries))
        for key, (source, target) in entries.items():
            units = source.encode("utf-16le")
            padded = bytearray(len(units) * 2)
            padded[::4], padded[1::4] = units[::2], units[1::2]
            result += _string(key) + struct.pack("<I", zlib.crc32(padded)) + _string(target)
    return bytes(result)


class UnrealLocale:
    method = "ui.install.unreal"

    def __init__(self, ini):
        self.ini = Path(ini)
        saved = self.ini.parents[2]
        self.project = saved.parent.name
        self.directory = saved / "LingoForge"
        self.target = self.directory / "en/LingoForge.locres"
        self.backup = self.directory / "Engine.ini.original"
        self.digest = self.directory / "installed.sha256"
        self.block = ("\r\n[Internationalization]\r\nLocalizationPaths="
                      + self.directory.as_posix() + "\r\n").encode("utf-8")

    def actions(self):
        for path in (self.ini, self.target, self.backup, self.digest):
            if path.resolve() != path.absolute() or path.is_symlink():
                raise ValueError("ui.install.outside_change")
        data = self.ini.read_bytes()
        if self.backup.is_file() and self.digest.is_file():
            if not self.target.exists() or sha256(self.target.read_bytes()).digest() == self.digest.read_bytes():
                return False, False, True, "ui.install.has_backup"
        elif not any(p.exists() for p in (self.target, self.backup, self.digest)):
            if b"localizationpaths" not in data.lower() and b"\0" not in data:
                return False, True, False, self.method
        return False, False, False, "ui.install.outside_change"

    def _payload(self, rows):
        patterns = load_config().extra_protect_patterns
        translated = [row for row in rows if row["traduccion"].strip()]
        for row in translated:
            path = PurePosixPath(row["archivo"].replace("\\", "/"))
            if (len(path.parts) < 3 or ".." in path.parts
                    or tuple(s.casefold() for s in path.parts[:2]) != (self.project.casefold(), "content")
                    or not row["original"].strip() or not row["key"].strip()
                    or not same_variables(row["original"], row["traduccion"], patterns)):
                raise ValueError("ui.install.unreal_csv")
        return locres(translated), len(translated)

    def install(self, rows):
        payload, count = self._payload(rows)
        self.actions()
        self.directory.mkdir(exist_ok=True)
        with _project_lock(self.directory):
            _, allowed, _, reason = self.actions()
            if not allowed:
                raise ValueError(reason)
            original = self.ini.read_bytes()
            self.target.parent.mkdir(exist_ok=True)
            _atomic(self.backup, original)
            try:
                _atomic(self.digest, sha256(payload).digest())
                _atomic(self.target, payload)
                if self.target.read_bytes() != payload or self.ini.read_bytes() != original:
                    raise ValueError("ui.install.outside_change")
                _atomic(self.ini, original + self.block)
            except Exception:
                self.target.unlink(missing_ok=True)
                self.digest.unlink(missing_ok=True)
                self.backup.unlink()
                raise
        return count

    def restore(self):
        if not self.actions()[2]:
            raise ValueError("ui.install.outside_change")
        with _project_lock(self.directory):
            if not self.actions()[2]:
                raise ValueError("ui.install.outside_change")
            current = self.ini.read_bytes()
            if self.block in current:
                cleaned = current.replace(self.block, b"", 1)
            elif self.directory.as_posix().encode() in current:
                # Unreal can rewrite whitespace when persisting other settings.
                line = self.block.splitlines()[-1]
                cleaned = b"".join(s for s in current.splitlines(True) if s.strip() != line)
                if self.directory.as_posix().encode() in cleaned:
                    raise ValueError("ui.install.outside_change")
            else:
                cleaned = current
            if cleaned != current:
                _atomic(self.ini, cleaned)
            if self.ini.read_bytes() != cleaned:
                raise ValueError("ui.install.outside_change")
            self.target.unlink(missing_ok=True)
            self.digest.unlink()
            self.backup.unlink()
        return True
