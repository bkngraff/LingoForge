"""Validated translations shared across scans and versions of the same game."""
from contextlib import contextmanager
from hashlib import sha256
import json
import sqlite3

from variable_protection import same_variables


def _key(*parts):
    return sha256(json.dumps(parts, ensure_ascii=False).encode("utf-8")).hexdigest()


@contextmanager
def translation_memory(path, config, profile):
    db = sqlite3.connect(path, timeout=10)
    try:
        db.execute("""CREATE TABLE IF NOT EXISTS memory
                      (key TEXT PRIMARY KEY, translation TEXT NOT NULL)""")
        memory = TranslationMemory(db, config, profile)
        try:
            yield memory
        finally:
            memory.flush()
    finally:
        db.close()


class TranslationMemory:
    def __init__(self, db, config, profile):
        self.db = db
        self.patterns = config.extra_protect_patterns
        self.scope = _key("nephelym", profile, config.source_lang_code, config.target_lang_code, self.patterns)
        self.engine = _key(config.provider, config.provider_model,
                           config.ollama_url if config.provider == "ollama" else "")
        self.pending = []

    def _manual_key(self, row):
        data = row.data
        return _key("manual", self.scope, data["archivo"], data["ruta_json"],
                    data["namespace"], data["key"], data["original"])

    def _automatic_key(self, row):
        return _key("automatic", self.scope, self.engine, row.data["original"])

    def find(self, row):
        for key in (self._manual_key(row), self._automatic_key(row)):
            record = self.db.execute("SELECT translation FROM memory WHERE key = ?", (key,)).fetchone()
            if record and self._valid(row, record[0]):
                return record[0]
        return None

    def _valid(self, row, text):
        return (isinstance(text, str) and bool(text.strip())
                and same_variables(row.data["original"], text, self.patterns))

    def remember(self, row, text):
        if self._valid(row, text):
            self.pending.append((self._automatic_key(row), text))
            if len(self.pending) >= 32:
                self.flush()

    def flush(self):
        if self.pending:
            with self.db:
                self.db.executemany("INSERT OR IGNORE INTO memory VALUES (?, ?)", self.pending)
            self.pending.clear()

    def remember_manual(self, rows):
        with self.db:
            self.db.executemany("INSERT OR REPLACE INTO memory VALUES (?, ?)", (
                (self._manual_key(row), row.data["traduccion"]) for row in rows
                if self._valid(row, row.data["traduccion"])
            ))
