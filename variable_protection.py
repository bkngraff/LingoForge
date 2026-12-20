# -*- coding: utf-8 -*-
"""Protección de variables del juego (@NOMBRE@) frente al modelo de traducción.

Idea: antes de enviar un texto al modelo, cada variable se cambia por un
marcador temporal (ZXQPH0001QXZ, ZXQPH0002QXZ...). Al volver la traducción se
comprueba que TODOS los marcadores estén, una sola vez cada uno y sin
alteraciones; recién entonces se restauran las variables originales.

Si algo no cuadra, la traducción se rechaza: nunca se "arregla" a mano ni se
inventan o eliminan variables para que pase.
"""
from __future__ import annotations

import re
import secrets
import string
from collections import Counter
from dataclasses import dataclass, field
from typing import List, Optional, Sequence

VARIABLE_PATTERN = r"@[A-Za-z0-9_]+@"
VARIABLE_RE = re.compile(VARIABLE_PATTERN)

DEFAULT_PREFIX = "ZXQPH"
DEFAULT_SUFFIX = "QXZ"
TOKEN_DIGITS = 4
MAX_PLACEHOLDERS = 10 ** TOKEN_DIGITS - 1

_SENTINEL = "\x00"


class ProtectionError(ValueError):
    """No se pudo proteger el texto (patrón inválido, demasiadas variables...)."""


class PlaceholderValidationError(ValueError):
    """La traducción devuelta por el modelo no conserva bien los marcadores."""

    def __init__(self, problems: Sequence[str]):
        super().__init__("; ".join(problems))
        self.problems = list(problems)


def build_protect_regex(extra_patterns: Sequence[str] = ()):
    """Regex combinada: variables @X@ + patrones extra opcionales (configurables)."""
    parts = [VARIABLE_PATTERN]
    for pattern in extra_patterns or ():
        try:
            compiled = re.compile(pattern)
        except re.error as exc:
            raise ProtectionError("Patrón extra inválido %r: %s" % (pattern, exc))
        if compiled.match(""):
            raise ProtectionError("El patrón extra %r coincide con texto vacío." % (pattern,))
        parts.append(pattern)
    return re.compile("|".join("(?:%s)" % part for part in parts))


def extract_variables(text: str) -> List[str]:
    """Todas las variables @NOMBRE@ del texto, en orden de aparición."""
    return VARIABLE_RE.findall(text or "")


def variables_signature(text: str, extra_patterns: Sequence[str] = ()) -> Counter:
    regex = build_protect_regex(extra_patterns)
    return Counter(m.group(0) for m in regex.finditer(text or ""))


def same_variables(first: str, second: str, extra_patterns: Sequence[str] = ()) -> bool:
    """True si ambos textos tienen exactamente las mismas variables (cantidad incluida).

    El orden puede cambiar: al traducir, la gramática puede mover las variables.
    """
    return variables_signature(first, extra_patterns) == variables_signature(second, extra_patterns)


@dataclass(frozen=True)
class Placeholder:
    index: int      # 1, 2, 3... en orden de aparición
    token: str      # marcador temporal que ve el modelo
    value: str      # texto original de la variable
    start: int      # posición (inclusive) en el texto original
    end: int        # posición (exclusive) en el texto original


@dataclass
class ProtectedText:
    original: str
    protected: str
    placeholders: List[Placeholder]
    prefix: str
    suffix: str
    regex: object = field(default=None, repr=False, compare=False)

    @property
    def tokens(self) -> List[str]:
        return [p.token for p in self.placeholders]

    @property
    def has_variables(self) -> bool:
        return bool(self.placeholders)

    @property
    def text_without_variables(self) -> str:
        """El texto original con las variables quitadas (lo realmente traducible)."""
        pieces = []
        pos = 0
        for ph in self.placeholders:
            pieces.append(self.original[pos:ph.start])
            pos = ph.end
        pieces.append(self.original[pos:])
        return "".join(pieces)


@dataclass
class ValidationResult:
    ok: bool
    text: Optional[str] = None            # texto con variables restauradas (solo si ok)
    problems: List[str] = field(default_factory=list)   # descripciones legibles
    codes: List[str] = field(default_factory=list)      # códigos para filtrar/probar


def _affixes_collide(lowered_text: str, prefix: str, suffix: str) -> bool:
    return prefix.lower() in lowered_text or suffix.lower() in lowered_text


def choose_affixes(text: str, prefix: str = DEFAULT_PREFIX, suffix: str = DEFAULT_SUFFIX):
    """Devuelve prefijo/sufijo que NO aparecen en el texto (ignorando mayúsculas).

    Normalmente los predeterminados; si el texto ya los contiene se generan otros
    al azar, así un marcador jamás se puede confundir con texto real.
    """
    lowered = text.lower()
    if not _affixes_collide(lowered, prefix, suffix):
        return prefix, suffix
    letters = string.ascii_uppercase
    for _ in range(1000):
        new_prefix = "ZXQ" + "".join(secrets.choice(letters) for _ in range(4))
        new_suffix = "".join(secrets.choice(letters) for _ in range(4)) + "QXZ"
        if not _affixes_collide(lowered, new_prefix, new_suffix):
            return new_prefix, new_suffix
    raise ProtectionError("No pude generar marcadores sin colisión con el texto.")


def protect(text: str, extra_patterns: Sequence[str] = (),
            prefix: str = DEFAULT_PREFIX, suffix: str = DEFAULT_SUFFIX) -> ProtectedText:
    """Sustituye cada variable por un marcador único (uno por aparición)."""
    if not isinstance(text, str):
        raise TypeError("El texto a proteger debe ser str.")
    regex = build_protect_regex(extra_patterns)
    matches = list(regex.finditer(text))
    if len(matches) > MAX_PLACEHOLDERS:
        raise ProtectionError("Demasiadas variables en un mismo texto (%d)." % len(matches))
    prefix, suffix = choose_affixes(text, prefix, suffix)
    placeholders: List[Placeholder] = []
    pieces: List[str] = []
    pos = 0
    for number, match in enumerate(matches, start=1):
        token = "%s%0*d%s" % (prefix, TOKEN_DIGITS, number, suffix)
        placeholders.append(Placeholder(number, token, match.group(0), match.start(), match.end()))
        pieces.append(text[pos:match.start()])
        pieces.append(token)
        pos = match.end()
    pieces.append(text[pos:])
    return ProtectedText(text, "".join(pieces), placeholders, prefix, suffix, regex)


def validate_and_restore(protected: ProtectedText, translated: Optional[str],
                         max_length_ratio: Optional[float] = None) -> ValidationResult:
    """Comprueba la traducción y, solo si es íntegra, restaura las variables.

    Rechaza si: está vacía; falta un marcador; un marcador aparece más de una vez;
    hay un marcador desconocido o modificado; el modelo inventó o tradujo una
    variable @X@; cambió la cantidad de '@' sueltos; o la respuesta es sospechosamente larga.
    """
    problems: List[str] = []
    codes: List[str] = []

    def fail(code: str, message: str) -> None:
        codes.append(code)
        problems.append(message)

    if translated is None or not isinstance(translated, str) or not translated.strip():
        if protected.protected.strip() or protected.has_variables:
            fail("respuesta_vacia", "la respuesta del modelo está vacía")
            return ValidationResult(False, None, problems, codes)
        return ValidationResult(True, translated or "", [], [])

    # 1) Cada marcador esperado: exactamente una vez.
    for ph in protected.placeholders:
        count = translated.count(ph.token)
        if count == 0:
            fail("marcador_faltante", "falta el marcador %s (%s)" % (ph.token, ph.value))
        elif count > 1:
            fail("marcador_duplicado",
                 "el marcador %s (%s) aparece %d veces en lugar de 1" % (ph.token, ph.value, count))

    # 2) Lo que sobra después de quitar los marcadores esperados.
    residual = translated
    for ph in protected.placeholders:
        residual = residual.replace(ph.token, _SENTINEL)

    well_formed = re.compile(re.escape(protected.prefix) + r"\d{%d}" % TOKEN_DIGITS
                             + re.escape(protected.suffix))
    unknown = well_formed.findall(residual)
    if unknown:
        fail("marcador_desconocido", "aparece un marcador desconocido: %s" % ", ".join(unknown[:3]))
    residual = well_formed.sub(_SENTINEL, residual)

    loose = re.compile(r"\S*(?:%s|%s)\S*" % (re.escape(protected.prefix), re.escape(protected.suffix)),
                       re.IGNORECASE)
    mangled = [m.group(0).replace(_SENTINEL, "") for m in loose.finditer(residual)]
    if mangled:
        fail("marcador_alterado", "hay un marcador modificado: %s" % ", ".join(repr(x) for x in mangled[:3]))

    # 3) El modelo no puede traducir, inventar ni agregar variables.
    invented = [m.group(0) for m in protected.regex.finditer(residual)]
    if invented:
        fail("variable_inventada", "aparece una variable que el modelo escribió por su cuenta: %s"
             % ", ".join(invented[:3]))
    elif residual.count("@") != protected.protected.count("@"):
        fail("arroba_suelta", "cambió la cantidad de '@' sueltos (%d en el original, %d en la respuesta)"
             % (protected.protected.count("@"), residual.count("@")))

    # 4) Respuesta con comentarios de más.
    if max_length_ratio and len(translated) > max_length_ratio * len(protected.protected) + 40:
        fail("respuesta_demasiado_larga", "la respuesta es mucho más larga que el texto original")

    if problems:
        return ValidationResult(False, None, problems, codes)

    # 5) Restauración (una sola pasada, sin reemplazos encadenados).
    if protected.placeholders:
        mapping = {ph.token: ph.value for ph in protected.placeholders}
        token_re = re.compile("|".join(re.escape(t) for t in mapping))
        restored = token_re.sub(lambda m: mapping[m.group(0)], translated)
    else:
        restored = translated

    # 6) Garantía final: mismas variables, misma cantidad, que en el original.
    expected = Counter(ph.value for ph in protected.placeholders)
    actual = Counter(m.group(0) for m in protected.regex.finditer(restored))
    if expected != actual:
        fail("variables_distintas", "tras restaurar, las variables no coinciden con el original")
        return ValidationResult(False, None, problems, codes)

    return ValidationResult(True, restored, [], [])


def restore_or_raise(protected: ProtectedText, translated: Optional[str],
                     max_length_ratio: Optional[float] = None) -> str:
    result = validate_and_restore(protected, translated, max_length_ratio)
    if not result.ok:
        raise PlaceholderValidationError(result.problems)
    return result.text
