# -*- coding: utf-8 -*-
"""Traducción automática de un CSV de Nephelym Translator.

Reglas de oro:
  * El CSV de entrada JAMÁS se modifica (se lee y se verifica su hash antes/después).
  * Solo cambia la columna "traduccion"; las otras seis salen idénticas.
  * Solo se guarda como válida una traducción que conserva todas las variables.
  * El avance se guarda fila por fila (progreso.jsonl), así se puede reanudar.
"""
from __future__ import annotations

import csv
import hashlib
import json
import os
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

import ollama_client as oc
import variable_protection as vp
from provider_errors import ProviderUnavailableError
from translator_config import Config

CSV_FIELDS = [
    "archivo", "ruta_json", "namespace", "key",
    "original", "localized_actual", "traduccion",
]
LOG_NAME = "informe_errores.log"
PENDING_REPORT_NAME = "pendientes_revision.csv"
PENDING_REPORT_FIELDS = ["fila", "archivo", "ruta_json", "namespace", "key", "original",
                         "motivo", "intentos", "ultima_respuesta_rechazada"]

STATE_DONE = ("ok", "copiada")


class CsvFormatError(Exception):
    """El CSV no tiene el formato esperado."""


class ExportError(RuntimeError):
    """La verificación posterior a la exportación falló."""


# ---------------------------------------------------------------- utilidades
def file_sha256(path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def unique_path(path: Path) -> Path:
    """Nunca pisa un archivo existente: agrega _2, _3, ..."""
    path = Path(path)
    if not path.exists():
        return path
    number = 2
    while True:
        candidate = path.with_name("%s_%d%s" % (path.stem, number, path.suffix))
        if not candidate.exists():
            return candidate
        number += 1


def default_workdir(csv_path) -> Path:
    csv_path = Path(csv_path)
    return csv_path.parent / (csv_path.stem + "_traduccion_auto")


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def row_key(data: Dict[str, str]) -> str:
    """Identifica una fila por su contenido (no por su posición): sobrevive a reordenar el CSV."""
    material = "\x1f".join(data[c] for c in ("archivo", "ruta_json", "namespace", "key", "original"))
    return hashlib.sha1(material.encode("utf-8")).hexdigest()


# ---------------------------------------------------------------- lectura / escritura CSV
@dataclass
class CsvRow:
    index: int                 # posición (0 = primera fila de datos)
    number: int                # número de fila como se ve en Excel (encabezado = 1)
    data: Dict[str, str]
    key: str


def detect_delimiter(path: Path) -> str:
    try:
        with Path(path).open("r", encoding="utf-8-sig", newline="") as handle:
            first = handle.readline()
    except UnicodeDecodeError:
        raise CsvFormatError("El CSV no está guardado en UTF-8. Guardalo como 'CSV UTF-8' desde Excel.")
    first = first.rstrip("\r\n")
    found = None
    for delimiter in (",", ";", "\t"):
        header = next(csv.reader([first], delimiter=delimiter), [])
        if [h.strip() for h in header] == CSV_FIELDS:
            return delimiter
        if found is None and len(header) > 1:
            found = header
    shown = ", ".join(found) if found else first[:120]
    raise CsvFormatError(
        "El CSV debe tener exactamente estas 7 columnas, en este orden: %s.\nEncontré: %s"
        % (",".join(CSV_FIELDS), shown))


def read_csv_rows(path) -> List[CsvRow]:
    path = Path(path)
    delimiter = detect_delimiter(path)
    rows: List[CsvRow] = []
    try:
        with path.open("r", encoding="utf-8-sig", newline="") as handle:
            reader = csv.reader(handle, delimiter=delimiter)
            next(reader, None)    # encabezado ya validado
            for index, record in enumerate(reader):
                if not record:
                    continue      # línea en blanco
                number = index + 2
                if len(record) != len(CSV_FIELDS):
                    raise CsvFormatError("La fila %d tiene %d columnas y debería tener %d."
                                         % (number, len(record), len(CSV_FIELDS)))
                data = dict(zip(CSV_FIELDS, record))
                rows.append(CsvRow(index, number, data, row_key(data)))
    except UnicodeDecodeError:
        raise CsvFormatError("El CSV no está guardado en UTF-8. Guardalo como 'CSV UTF-8' desde Excel.")
    except csv.Error as exc:
        raise CsvFormatError("El CSV tiene un formato inválido: %s" % exc)
    return rows


def write_csv_atomic(path, rows: List[Dict[str, str]]) -> None:
    """UTF-8 con BOM (Excel), siempre las 7 columnas. Escribe a un temporal y renombra."""
    path = Path(path)
    tmp = path.with_name(path.name + ".tmp")
    try:
        with tmp.open("w", newline="", encoding="utf-8-sig") as handle:
            writer = csv.writer(handle)
            writer.writerow(CSV_FIELDS)
            for data in rows:
                writer.writerow([data[c] for c in CSV_FIELDS])
        os.replace(str(tmp), str(path))
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def needs_translation(data: Dict[str, str], config: Config) -> bool:
    """Una fila se traduce si no tiene trabajo manual: vacía o igual a original/localized_actual."""
    if not data["original"].strip():
        return False
    if config.retranslate_existing:
        return True
    current = data["traduccion"]
    if config.preserve_filled_rows:
        return not current.strip()
    return (not current.strip()) or current == data["original"] or current == data["localized_actual"]


# ---------------------------------------------------------------- progreso e informes
class ProgressStore:
    FILE_NAME = "progreso.jsonl"

    def __init__(self, workdir):
        self.workdir = Path(workdir)
        self.path = self.workdir / self.FILE_NAME
        self._newline_checked = False

    def load(self) -> Tuple[Dict[str, dict], int]:
        state: Dict[str, dict] = {}
        corrupt = 0
        if not self.path.is_file():
            return state, corrupt
        with self.path.open("r", encoding="utf-8", errors="replace") as handle:
            for line in handle:
                line = line.strip()
                if not line:
                    continue
                try:
                    record = json.loads(line)
                except json.JSONDecodeError:
                    corrupt += 1
                    continue
                if isinstance(record, dict) and "clave" in record and "estado" in record:
                    state[record["clave"]] = record     # el último registro de cada fila manda
                else:
                    corrupt += 1
        return state, corrupt

    def append(self, record: dict) -> None:
        self.workdir.mkdir(parents=True, exist_ok=True)
        if not self._newline_checked:
            if self.path.is_file() and self.path.stat().st_size > 0:
                with self.path.open("rb") as handle:
                    handle.seek(-1, os.SEEK_END)
                    needs_newline = handle.read(1) != b"\n"
                if needs_newline:      # línea cortada por un cierre brusco: no pegar el registro nuevo
                    with self.path.open("ab") as handle:
                        handle.write(b"\n")
            self._newline_checked = True
        with self.path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")
            handle.flush()
            os.fsync(handle.fileno())


class ReportLog:
    def __init__(self, path):
        self.path = Path(path)

    def write(self, message: str) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8") as handle:
            handle.write("[%s] %s\n" % (datetime.now().strftime("%Y-%m-%d %H:%M:%S"), message))


def _one_line(text: Optional[str], limit: int = 500) -> str:
    if text is None:
        return ""
    return text[:limit].replace("\r", "\\r").replace("\n", "\\n")


def write_pending_report(rows: List[CsvRow], state: Dict[str, dict], workdir) -> Path:
    """CSV de apoyo (con columnas extra) con las filas que necesitan revisión manual."""
    path = Path(workdir) / PENDING_REPORT_NAME
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.writer(handle)
        writer.writerow(PENDING_REPORT_FIELDS)
        for row in rows:
            record = state.get(row.key)
            if record and record.get("estado") == "pendiente":
                d = row.data
                writer.writerow([row.number, d["archivo"], d["ruta_json"], d["namespace"], d["key"],
                                 d["original"], "; ".join(record.get("motivo") or []),
                                 record.get("intentos", ""), record.get("ultima_respuesta") or ""])
    return path


# ---------------------------------------------------------------- estado
@dataclass
class StatusReport:
    total_rows: int = 0
    to_translate: int = 0
    done: int = 0
    pending: int = 0
    unprocessed: int = 0
    skipped_manual: int = 0
    skipped_empty: int = 0
    corrupt_progress_lines: int = 0
    pending_items: List[Tuple[int, str, str]] = field(default_factory=list)   # (fila, key, motivo)


def compute_status(csv_path, config: Config, workdir=None) -> StatusReport:
    rows = read_csv_rows(csv_path)
    store = ProgressStore(workdir or default_workdir(csv_path))
    state, corrupt = store.load()
    status = StatusReport(total_rows=len(rows), corrupt_progress_lines=corrupt)
    for row in rows:
        if not row.data["original"].strip():
            status.skipped_empty += 1
        elif not needs_translation(row.data, config):
            status.skipped_manual += 1
        else:
            status.to_translate += 1
            record = state.get(row.key)
            if record is None:
                status.unprocessed += 1
            elif record["estado"] in STATE_DONE:
                status.done += 1
            else:
                status.pending += 1
                status.pending_items.append((row.number, row.data["key"], "; ".join(record.get("motivo") or [])))
    return status


# ---------------------------------------------------------------- ejecución
@dataclass
class RunResult:
    total_rows: int = 0
    queue_total: int = 0
    translated: int = 0       # traducidas ahora por el modelo y validadas
    reused: int = 0           # texto idéntico ya traducido (no se vuelve a pedir al modelo)
    memory_hits: int = 0
    retries: int = 0
    copied: int = 0           # sin palabras que traducir (solo variables/números/símbolos)
    pending: int = 0          # rechazadas: quedan para revisión
    already_done: int = 0     # ya estaban listas por una corrida anterior
    previous_pending: int = 0
    skipped_manual: int = 0
    skipped_empty: int = 0
    corrupt_progress_lines: int = 0
    stopped_reason: Optional[str] = None
    message: str = ""
    input_unchanged: bool = True
    workdir: Optional[Path] = None

    @property
    def ok_now(self) -> int:
        return self.translated + self.reused + self.copied


ProgressCallback = Callable[..., None]


def run_translation(csv_path, translator, config: Config, workdir=None, retry_pending: bool = False,
                    limit: Optional[int] = None, on_progress: Optional[ProgressCallback] = None,
                    *, cancelled=None, on_start=None, memory=None, before_translate=None,
                    report_pending=True, attempted=None, eligible=None) -> RunResult:
    csv_path = Path(csv_path)
    rows = read_csv_rows(csv_path)
    sha_before = file_sha256(csv_path)
    workdir = Path(workdir) if workdir else default_workdir(csv_path)
    workdir.mkdir(parents=True, exist_ok=True)
    store = ProgressStore(workdir)
    log = ReportLog(workdir / LOG_NAME)
    state, corrupt = store.load()

    result = RunResult(total_rows=len(rows), corrupt_progress_lines=corrupt, workdir=workdir)
    cache: Dict[str, str] = {}
    failed: Dict[str, dict] = {}
    queue: List[CsvRow] = []
    remembered = {}

    for row in rows:
        data = row.data
        if eligible is not None and not eligible(data):
            continue
        if not data["original"].strip():
            result.skipped_empty += 1
            continue
        if not needs_translation(data, config):
            result.skipped_manual += 1
            continue
        record = state.get(row.key)
        if record is not None and record["estado"] in STATE_DONE:
            result.already_done += 1
            if (record["estado"] == "ok" and isinstance(record.get("traduccion"), str)
                    and record.get("nota") != "memoria de traducción"
                    and record.get("proveedor", "ollama") == config.provider
                    and record.get("modelo") == config.provider_model):
                cache.setdefault(data["original"], record["traduccion"])
                if memory is not None:
                    memory.remember(row, record["traduccion"])
            continue
        if record is not None and (row.key in (attempted or ()) or not (retry_pending or record.get("infra"))):
            result.previous_pending += 1
            continue
        queue.append(row)

    if limit:
        queue = queue[:limit]
    if memory is not None:
        for row in queue:
            saved = memory.find(row)
            if saved is not None:
                remembered[row.key] = saved
    result.queue_total = len(queue)
    log.write("INICIO de corrida | CSV=%s | proveedor=%s | modelo=%s | filas en cola=%d"
              % (csv_path.name, config.provider, config.provider_model, len(queue)))

    consecutive_failures = 0
    batch_size = getattr(translator, "batch_size", 0)
    prefetched_through = 0
    checked = False
    try:
        if on_start:
            on_start(len(queue))
        for number, row in enumerate(queue, start=1):
            if cancelled and cancelled():
                raise KeyboardInterrupt
            data = row.data
            text = data["original"]
            needs_engine = row.key not in remembered and text not in cache and text not in failed
            if needs_engine and not checked and before_translate:
                before_translate()
                checked = True
            if needs_engine and batch_size and number > prefetched_through:
                lookahead = queue[number - 1:number - 1 + batch_size * (
                    2 if getattr(translator, "cloud_parallel", False) else 1
                )]
                consumed = translator.prefetch(
                    (item.data["original"] for item in lookahead if item.key not in remembered),
                    lambda text: text in cache or text in failed,
                )
                # prefetch counts only the rows it was given.
                prefetched_through = number - 1
                for item in lookahead:
                    if not consumed:
                        break
                    prefetched_through += 1
                    if item.key not in remembered:
                        consumed -= 1
            outcome = None
            if row.key in remembered:
                status = "memory"
                record = {"estado": "ok", "traduccion": remembered[row.key], "intentos": 0,
                          "motivo": [], "nota": "memoria de traducción"}
                result.memory_hits += 1
                result.reused += 1
                consecutive_failures = 0
            elif text in cache:
                status = "reused"
                record = {"estado": "ok", "traduccion": cache[text], "intentos": 0, "motivo": [],
                          "nota": "texto idéntico ya traducido"}
                result.reused += 1
                consecutive_failures = 0
            elif text in failed:
                status = "pending"
                record = dict(failed[text])
                result.pending += 1
                log.write("fila %d | key=%s | PENDIENTE (mismo texto que otra fila ya rechazada)"
                          % (row.number, data["key"]))
            else:
                outcome = translator.translate(text)
                result.retries += max(0, outcome.attempts - 1)
                for attempt in outcome.history:
                    log.write("fila %d | key=%s | archivo=%s | intento %d fallido | %s | %s | respuesta: %s" % (
                        row.number, data["key"], data["archivo"], attempt.attempt,
                        ",".join(attempt.codes), "; ".join(attempt.problems), _one_line(attempt.raw)))
                if outcome.status == "pending":
                    status = "pending"
                    record = {"estado": "pendiente", "traduccion": None, "intentos": outcome.attempts,
                              "motivo": outcome.problems, "ultima_respuesta": (outcome.last_raw or "")[:2000],
                              "infra": bool(outcome.infra_failure)}
                    failed[text] = record
                    result.pending += 1
                    consecutive_failures = consecutive_failures + 1 if outcome.infra_failure else 0
                    log.write("fila %d | key=%s | PENDIENTE DE REVISIÓN tras %d intentos | %s" % (
                        row.number, data["key"], outcome.attempts, "; ".join(outcome.problems)))
                elif outcome.status == "copied":
                    status = "copied"
                    record = {"estado": "copiada", "traduccion": outcome.text, "intentos": 0, "motivo": [],
                              "nota": "sin palabras que traducir"}
                    result.copied += 1
                    consecutive_failures = 0
                else:
                    status = "ok"
                    record = {"estado": "ok", "traduccion": outcome.text, "intentos": outcome.attempts,
                              "motivo": []}
                    cache[text] = outcome.text
                    result.translated += 1
                    consecutive_failures = 0
            record.update({"clave": row.key, "fila": row.number, "proveedor": config.provider,
                           "modelo": config.provider_model, "fecha": _now()})
            store.append(record)
            if attempted is not None and status == "pending":
                attempted.add(row.key)
            if memory is not None and outcome is not None and status == "ok":
                memory.remember(row, outcome.text)
            if on_progress:
                on_progress(result, number, len(queue), row, status, outcome)
            if consecutive_failures >= config.max_consecutive_failures:
                result.stopped_reason = "too_many_failures"
                result.message = ("El proveedor falló o tardó demasiado en %d filas seguidas. "
                                  "Revisá el servicio de traducción y reanudá." % consecutive_failures)
                break
    except KeyboardInterrupt:
        result.stopped_reason = "interrupted"
        result.message = "Interrumpido por el usuario. El avance quedó guardado."
    except oc.OllamaUnavailableError as exc:
        result.stopped_reason = "ollama_unavailable"
        result.message = str(exc)
    except oc.OllamaModelNotFoundError as exc:
        result.stopped_reason = "model_missing"
        result.message = str(exc)
    except oc.OllamaError as exc:
        result.stopped_reason = "ollama_error"
        result.message = str(exc)
    except ProviderUnavailableError as exc:
        result.stopped_reason = "provider_unavailable"
        result.message = str(exc)
    finally:
        if report_pending:
            try:
                state_now, _ = store.load()
                write_pending_report(rows, state_now, workdir)
            except OSError:
                pass
        try:
            result.input_unchanged = file_sha256(csv_path) == sha_before
        except OSError:
            result.input_unchanged = False
        log.write("FIN de corrida | traducidas=%d reutilizadas=%d copiadas=%d pendientes=%d | motivo de corte=%s%s" % (
            result.translated, result.reused, result.copied, result.pending,
            result.stopped_reason or "ninguno (terminó)", "" if result.input_unchanged else " | ¡EL CSV DE ENTRADA CAMBIÓ!"))
    return result


# ---------------------------------------------------------------- exportación
@dataclass
class ExportResult:
    path: Path
    translated: int = 0
    pending: int = 0
    unprocessed: int = 0
    preserved: int = 0
    blocked: List[Tuple[int, str, str]] = field(default_factory=list)
    warnings: List[Tuple[int, str, str]] = field(default_factory=list)
    pending_report_path: Optional[Path] = None


def export_final(csv_path, config: Config, workdir=None) -> ExportResult:
    """Genera <nombre>_traducido.csv (nunca pisa uno existente) y lo verifica leyéndolo de nuevo."""
    csv_path = Path(csv_path)
    rows = read_csv_rows(csv_path)
    sha_before = file_sha256(csv_path)
    workdir = Path(workdir) if workdir else default_workdir(csv_path)
    state, _ = ProgressStore(workdir).load()
    patterns = config.extra_protect_patterns

    out_rows: List[Dict[str, str]] = []
    changed: List[CsvRow] = []
    result = ExportResult(path=csv_path)
    for row in rows:
        data = dict(row.data)
        if not data["original"].strip():
            out_rows.append(data)
            continue
        if not needs_translation(row.data, config):
            result.preserved += 1
            current = data["traduccion"]
            if current.strip() and not vp.same_variables(data["original"], current, patterns):
                result.warnings.append((row.number, data["key"],
                                        "la traducción existente tiene variables distintas a las del original"))
            out_rows.append(data)
            continue
        record = state.get(row.key)
        if record is None:
            result.unprocessed += 1
        elif record["estado"] in STATE_DONE:
            translation = record.get("traduccion")
            if (isinstance(translation, str) and translation.strip()
                    and vp.same_variables(data["original"], translation, patterns)):
                data["traduccion"] = translation
                result.translated += 1
                changed.append(row)
            else:
                result.blocked.append((row.number, data["key"],
                                       "la traducción guardada no conserva las variables; no se exporta"))
        else:
            result.pending += 1
        out_rows.append(data)

    out_path = unique_path(csv_path.parent / (csv_path.stem + "_traducido.csv"))
    if out_path.resolve() == csv_path.resolve():
        raise ExportError("El archivo de salida coincidiría con el de entrada; cancelo.")
    write_csv_atomic(out_path, out_rows)
    result.path = out_path

    try:
        _verify_export(csv_path, rows, out_path, config)
        if file_sha256(csv_path) != sha_before:
            raise ExportError("El CSV de entrada cambió durante la exportación.")
    except Exception:
        try:
            out_path.unlink()          # solo el archivo que acabo de crear
        except OSError:
            pass
        raise

    result.pending_report_path = write_pending_report(rows, state, workdir)
    ReportLog(workdir / LOG_NAME).write(
        "EXPORTACIÓN | %s | traducidas=%d pendientes=%d sin procesar=%d bloqueadas=%d" % (
            out_path.name, result.translated, result.pending, result.unprocessed, len(result.blocked)))
    for number, key, reason in result.blocked:
        ReportLog(workdir / LOG_NAME).write("fila %d | key=%s | BLOQUEADA en exportación | %s" % (number, key, reason))
    return result


def _verify_export(csv_path: Path, input_rows: List[CsvRow], out_path: Path, config: Config) -> None:
    """Vuelve a leer lo escrito: 7 columnas exactas, 6 columnas intactas, variables íntegras."""
    with out_path.open("rb") as handle:
        if handle.read(3) != b"\xef\xbb\xbf":
            raise ExportError("El CSV exportado no tiene BOM UTF-8.")
    written = read_csv_rows(out_path)     # valida encabezado exacto y 7 columnas por fila
    if len(written) != len(input_rows):
        raise ExportError("El CSV exportado tiene %d filas y el original %d." % (len(written), len(input_rows)))
    for source, out in zip(input_rows, written):
        for column in CSV_FIELDS[:-1]:
            if source.data[column] != out.data[column]:
                raise ExportError("La columna '%s' cambió en la fila %d." % (column, source.number))
        if out.data["traduccion"] != source.data["traduccion"]:
            if not vp.same_variables(source.data["original"], out.data["traduccion"],
                                     config.extra_protect_patterns):
                raise ExportError("La fila %d perdió o alteró variables." % source.number)
