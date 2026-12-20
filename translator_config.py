# -*- coding: utf-8 -*-
"""Configuración del traductor automático (archivo config.json, claves en español)."""
from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import List, Optional

import variable_protection as vp

CONFIG_FILE_NAME = "config.json"
CONFIG_ENV_VAR = "NEPHELYM_CONFIG"


class ConfigError(ValueError):
    """Hay un problema en config.json."""


@dataclass
class Config:
    ollama_url: str = "http://localhost:11434"
    model: str = "translategemma:4b"
    source_lang: str = "English"
    source_lang_code: str = "en"
    target_lang: str = "Spanish"
    target_lang_code: str = "es-MX"
    max_retries: int = 3                       # reintentos DESPUÉS del primer intento
    timeout_seconds: float = 120.0
    temperature: float = 0.0
    seed: int = 42
    retry_delay_seconds: float = 1.0
    keep_alive: str = "30m"
    max_length_ratio: float = 4.0
    strict_from_first_attempt: bool = False
    skip_untranslatable_text: bool = True
    retranslate_existing: bool = False
    extra_protect_patterns: List[str] = field(default_factory=list)
    max_consecutive_failures: int = 3
    provider: str = "ollama"
    preserve_filled_rows: bool = False  # Internal: imported profile rows are deliberate.

    @property
    def provider_model(self) -> str:
        return {"google": "nmt", "deepl": "default"}.get(self.provider, self.model)


# clave en config.json -> (atributo, tipo)
_KEYS = {
    "proveedor": ("provider", "provider"),
    "url_ollama": ("ollama_url", "url"),
    "modelo": ("model", "str"),
    "idioma_origen": ("source_lang", "str"),
    "codigo_idioma_origen": ("source_lang_code", "str"),
    "idioma_destino": ("target_lang", "str"),
    "codigo_idioma_destino": ("target_lang_code", "str"),
    "reintentos_maximos": ("max_retries", "int0"),
    "tiempo_espera_segundos": ("timeout_seconds", "float+"),
    "temperatura": ("temperature", "float0"),
    "semilla": ("seed", "int0"),
    "pausa_entre_reintentos_segundos": ("retry_delay_seconds", "float0"),
    "mantener_modelo_cargado": ("keep_alive", "str"),
    "proporcion_maxima_longitud": ("max_length_ratio", "float+"),
    "instruccion_estricta_desde_el_primer_intento": ("strict_from_first_attempt", "bool"),
    "omitir_textos_sin_palabras": ("skip_untranslatable_text", "bool"),
    "retraducir_filas_ya_traducidas": ("retranslate_existing", "bool"),
    "patrones_extra_a_proteger": ("extra_protect_patterns", "patterns"),
    "fallos_consecutivos_maximos": ("max_consecutive_failures", "int1"),
}


def default_config_path() -> Path:
    override = os.environ.get(CONFIG_ENV_VAR)
    if override:
        return Path(override)
    return Path(__file__).resolve().parent / CONFIG_FILE_NAME


def _is_number(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _convert(key: str, value, kind: str):
    where = "En config.json, '%s'" % key
    if kind == "provider":
        if value not in ("ollama", "google", "deepl"):
            raise ConfigError("%s debe ser 'ollama', 'google' o 'deepl'." % where)
        return value
    if kind in ("str", "url"):
        if not isinstance(value, str) or not value.strip():
            raise ConfigError("%s debe ser un texto no vacío." % where)
        value = value.strip()
        if kind == "url" and not (value.startswith("http://") or value.startswith("https://")):
            raise ConfigError("%s debe empezar con http:// o https://" % where)
        return value
    if kind in ("int0", "int1"):
        minimum = 0 if kind == "int0" else 1
        if not isinstance(value, int) or isinstance(value, bool) or value < minimum:
            raise ConfigError("%s debe ser un número entero mayor o igual a %d." % (where, minimum))
        return value
    if kind in ("float0", "float+"):
        if not _is_number(value) or value < 0 or (kind == "float+" and value <= 0):
            raise ConfigError("%s debe ser un número %s." % (where, "mayor que 0" if kind == "float+" else "mayor o igual a 0"))
        return float(value)
    if kind == "bool":
        if not isinstance(value, bool):
            raise ConfigError("%s debe ser true o false." % where)
        return value
    if kind == "patterns":
        if not isinstance(value, list) or not all(isinstance(p, str) for p in value):
            raise ConfigError("%s debe ser una lista de textos (expresiones regulares)." % where)
        try:
            vp.build_protect_regex(value)
        except vp.ProtectionError as exc:
            raise ConfigError("%s: %s" % (where, exc))
        return list(value)
    raise ConfigError("Tipo de configuración desconocido: %s" % kind)


def load_config(path: Optional[Path] = None) -> Config:
    """Carga config.json; las claves que falten usan el valor predeterminado."""
    path = Path(path) if path else default_config_path()
    config = Config()
    if not path.is_file():
        return config
    try:
        raw = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ConfigError("No pude leer %s: %s" % (path.name, exc))
    if not isinstance(raw, dict):
        raise ConfigError("%s debe contener un objeto JSON { ... }." % path.name)
    unknown = [k for k in raw if k not in _KEYS and not str(k).startswith("_")]
    if unknown:
        raise ConfigError("Claves desconocidas en %s: %s. Revisá si hay un error de escritura."
                          % (path.name, ", ".join(sorted(map(str, unknown)))))
    for key, (attr, kind) in _KEYS.items():
        if key in raw:
            setattr(config, attr, _convert(key, raw[key], kind))
    return config
