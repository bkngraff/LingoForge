#!/usr/bin/env python3
"""Nephelym Translator v0.3.

Lee JSON exportados por FModel, genera un CSV de traduccion, lo traduce de forma
automatica con el motor elegido, protegiendo las variables
del juego (@NOMBRE@) y aplica ese CSV sobre COPIAS de los JSON.
No modifica paquetes ni archivos del juego.
"""

import csv
import json
import os
import sys
import time
from pathlib import Path
from dataclasses import replace
from getpass import getpass

import csv_translation as ct
import ollama_client as oc
import text_translator as tt
import translator_config as tc
import variable_protection as vp
from csv_translation import CSV_FIELDS
from provider_errors import ProviderUnavailableError

VERSION = "0.3"
CSV_BASE_NAME = "dialogos_para_traducir.csv"
REQUIRED_COLUMNS = {"archivo", "ruta_json", "namespace", "key", "traduccion"}


def clean_path(value):
    """Accept a Windows path pasted with or without surrounding quotes."""
    value = value.strip().strip('"').strip("'")
    return Path(os.path.expandvars(value)).expanduser()


def ask_folder(prompt):
    while True:
        raw = input(prompt + "\n> ")
        path = clean_path(raw)
        if path.is_dir():
            return path
        print("No encuentro esa carpeta. Revisá la ruta e intentá de nuevo.\n")


def json_files(root):
    """Find .json files recursively, regardless of extension letter case."""
    return sorted(p for p in root.rglob("*") if p.is_file() and p.suffix.lower() == ".json")


def walk_strings(node, json_path="$"):
    """Yield objects matching FModel's TextEntry shape and their JSON path."""
    if isinstance(node, dict):
        if isinstance(node.get("Key"), str) and isinstance(node.get("SourceString"), str):
            yield node, json_path
        for key, value in node.items():
            yield from walk_strings(value, f"{json_path}.{key}")
    elif isinstance(node, list):
        for index, value in enumerate(node):
            yield from walk_strings(value, f"{json_path}[{index}]")


def load_json(path):
    # utf-8-sig permite leer UTF-8 con o sin BOM.
    with path.open("r", encoding="utf-8-sig") as file:
        return json.load(file)


def text_value(value):
    return "" if value is None else str(value)


def next_csv_path(root):
    """Never overwrite a CSV that may already contain manual translations."""
    first = root / CSV_BASE_NAME
    if not first.exists():
        return first
    stem = first.stem
    suffix = first.suffix
    number = 2
    while True:
        candidate = root / f"{stem}_{number}{suffix}"
        if not candidate.exists():
            return candidate
        number += 1


def extract():
    root = ask_folder(
        "Pegá la ruta de la carpeta exportada por FModel (la carpeta que contiene los JSON):"
    )
    files = json_files(root)
    if not files:
        print("No encontré archivos .json dentro de esa carpeta ni en sus subcarpetas.")
        input("Presioná Enter para salir...")
        return

    rows = []
    errors = []
    for file_path in files:
        try:
            data = load_json(file_path)
            relative_file = file_path.relative_to(root).as_posix()
            for entry, json_path in walk_strings(data):
                current_localized = text_value(
                    entry.get("LocalizedString", entry.get("SourceString", ""))
                )
                rows.append({
                    "archivo": relative_file,
                    "ruta_json": json_path,
                    "namespace": text_value(entry.get("Namespace", "")),
                    "key": entry["Key"],
                    "original": entry["SourceString"],
                    "localized_actual": current_localized,
                    # Se conserva cualquier traducción que ya exista en el JSON.
                    "traduccion": current_localized,
                })
        except (OSError, UnicodeError, json.JSONDecodeError, ValueError) as exc:
            errors.append((str(file_path.relative_to(root)), str(exc)))

    out_path = next_csv_path(root)
    try:
        with out_path.open("w", newline="", encoding="utf-8-sig") as file:
            writer = csv.DictWriter(file, fieldnames=CSV_FIELDS, extrasaction="ignore")
            writer.writeheader()
            writer.writerows(rows)
    except OSError as exc:
        print(f"No pude guardar el CSV: {exc}")
        input("Presioná Enter para salir...")
        return

    print("\nEXTRACCIÓN TERMINADA")
    print(f"Versión del programa: {VERSION}")
    print(f"Archivos JSON encontrados: {len(files)}")
    print(f"Textos encontrados: {len(rows)}")
    print(f"CSV creado: {out_path}")
    if errors:
        print(f"\nArchivos que no se pudieron leer: {len(errors)}")
        for name, error in errors[:15]:
            print(f"- {name}: {error}")
    print("\nEn el CSV, modificá solamente la columna 'traduccion'.")
    print("No cambies archivo, ruta_json, namespace ni key: identifican cada texto.")
    input("\nPresioná Enter para salir...")


def read_translations(csv_path):
    translations = {}
    conflicts = []
    with csv_path.open("r", newline="", encoding="utf-8-sig") as file:
        # Excel configurado en algunas regiones puede guardar CSV con punto y coma;
        # detectamos coma, punto y coma o tabulación para no depender del idioma de Windows.
        sample = file.read(8192)
        file.seek(0)
        try:
            dialect = csv.Sniffer().sniff(sample, delimiters=",;\t")
        except csv.Error:
            dialect = csv.excel
        reader = csv.DictReader(file, dialect=dialect)
        columns = set(reader.fieldnames or [])
        missing = REQUIRED_COLUMNS - columns
        if missing:
            raise ValueError(
                "Al CSV le faltan estas columnas: " + ", ".join(sorted(missing))
            )
        for line_number, row in enumerate(reader, start=2):
            identity = (
                row.get("archivo", ""),
                row.get("ruta_json", ""),
                row.get("namespace", ""),
                row.get("key", ""),
            )
            translation = row.get("traduccion", "") or ""
            if identity in translations and translations[identity] != translation:
                conflicts.append(line_number)
            translations[identity] = translation
    if conflicts:
        raise ValueError(
            "Hay filas duplicadas con traducciones diferentes; revisá las líneas: "
            + ", ".join(map(str, conflicts[:20]))
        )
    return translations


def apply_translations_to_data(data, relative_file, translations, matched_rows, skipped):
    """Aplica las traducciones a un JSON ya cargado (en memoria). Devuelve cuántos textos cambió.

    Seguridad: si la traducción no conserva EXACTAMENTE las variables @NOMBRE@ del
    SourceString, no se aplica y se informa en `skipped`.
    """
    updated = 0
    for entry, json_path in walk_strings(data):
        identity = (
            relative_file,
            json_path,
            text_value(entry.get("Namespace", "")),
            entry.get("Key", ""),
        )
        if identity not in translations:
            continue
        matched_rows.add(identity)
        translation = translations[identity]
        # Una celda vacía significa "no modificar este texto".
        if translation.strip() == "":
            continue
        if not vp.same_variables(entry.get("SourceString", ""), translation):
            skipped.append((relative_file, json_path, entry.get("Key", ""),
                            "la traducción altera las variables del texto original"))
            continue
        if entry.get("LocalizedString") != translation:
            # ÚNICO campo que el programa modifica.
            entry["LocalizedString"] = translation
            updated += 1
    return updated


def apply():
    root = ask_folder("Pegá la ruta de la carpeta JSON original exportada por FModel:")
    raw_csv = input("Pegá la ruta completa del CSV traducido:\n> ")
    csv_path = clean_path(raw_csv)
    if not csv_path.is_file():
        print("No encuentro el CSV indicado.")
        input("Presioná Enter para salir...")
        return

    files = json_files(root)
    if not files:
        print("No encontré archivos .json en la carpeta indicada.")
        input("Presioná Enter para salir...")
        return

    output = root.parent / (root.name + "_JSON_TRADUCIDOS")
    if output.exists():
        print(f"La carpeta de salida ya existe: {output}")
        print("Para evitar mezclar resultados, no la voy a sobrescribir.")
        print("Renombrala o movela y volvé a ejecutar el programa.")
        input("Presioná Enter para salir...")
        return

    try:
        translations = read_translations(csv_path)
    except (OSError, UnicodeError, csv.Error, ValueError) as exc:
        print(f"No pude leer el CSV: {exc}")
        input("Presioná Enter para salir...")
        return

    matched_rows = set()
    updated_texts = 0
    written_files = 0
    errors = []
    skipped_variables = []

    for file_path in files:
        try:
            data = load_json(file_path)
            relative_file = file_path.relative_to(root).as_posix()
            updated_texts += apply_translations_to_data(
                data, relative_file, translations, matched_rows, skipped_variables)

            destination = output / file_path.relative_to(root)
            destination.parent.mkdir(parents=True, exist_ok=True)
            with destination.open("w", encoding="utf-8") as file:
                json.dump(data, file, ensure_ascii=False, indent=2)
            written_files += 1
        except (OSError, UnicodeError, json.JSONDecodeError, ValueError) as exc:
            errors.append((str(file_path.relative_to(root)), str(exc)))

    unmatched = len(set(translations) - matched_rows)
    print("\nAPLICACIÓN TERMINADA")
    print(f"Copias JSON creadas: {written_files} de {len(files)}")
    print(f"Textos modificados: {updated_texts}")
    print(f"Filas del CSV sin correspondencia: {unmatched}")
    if skipped_variables:
        print(f"Traducciones NO aplicadas por alterar variables: {len(skipped_variables)}")
        for name, json_path, key, reason in skipped_variables[:15]:
            print(f"- {name} {key}: {reason}")
    print(f"Carpeta de salida: {output}")
    print("Los JSON originales no fueron modificados.")
    print("\nIMPORTANTE: los JSON no son todavía archivos .uasset instalables.")
    if errors:
        print(f"\nArchivos que tuvieron errores: {len(errors)}")
        for name, error in errors[:15]:
            print(f"- {name}: {error}")
    input("\nPresioná Enter para salir...")


def pause():
    input("\nPresioná Enter para salir...")


def ask_file(prompt):
    while True:
        raw = input(prompt + "\n> ")
        path = clean_path(raw)
        if path.is_file():
            return path
        print("No encuentro ese archivo. Revisá la ruta e intentá de nuevo.\n")


def format_duration(seconds):
    seconds = int(max(0, seconds))
    hours, rest = divmod(seconds, 3600)
    minutes, secs = divmod(rest, 60)
    if hours:
        return f"{hours} h {minutes:02d} min"
    if minutes:
        return f"{minutes} min {secs:02d} s"
    return f"{secs} s"


def load_config_or_none():
    try:
        return tc.load_config()
    except tc.ConfigError as exc:
        print(f"Error en la configuración: {exc}")
        print(f"Archivo: {tc.default_config_path()}")
        return None


def print_status(status):
    print(f"Filas en el CSV:                       {status.total_rows}")
    print(f"Filas que hay que traducir:            {status.to_translate}")
    print(f"  - Traducidas correctamente:          {status.done}")
    print(f"  - Necesitan revisión (pendientes):   {status.pending}")
    print(f"  - Sin procesar todavía:              {status.unprocessed}")
    print(f"Filas con traducción manual previa:    {status.skipped_manual} (no se tocan)")
    print(f"Filas sin texto original:              {status.skipped_empty}")
    if status.corrupt_progress_lines:
        print(f"Líneas dañadas en el archivo de avance: {status.corrupt_progress_lines} (ignoradas)")
    if status.pending_items:
        print("\nPrimeras filas pendientes de revisión:")
        for number, key, reason in status.pending_items[:10]:
            print(f"  fila {number} ({key}): {reason[:110]}")
        if len(status.pending_items) > 10:
            print(f"  ... y {len(status.pending_items) - 10} más (ver pendientes_revision.csv)")


def make_progress_printer():
    started = time.time()
    state = {"width": 0}

    def show(result, number, total, row, status, outcome):
        elapsed = time.time() - started
        eta = elapsed / number * (total - number) if number else 0
        line = (f"[{number}/{total}] {number * 100 // max(total, 1)}% | "
                f"ok {result.ok_now} | a revisar {result.pending} | quedan ~{format_duration(eta)}")
        if status == "pending" and outcome is not None:
            sys.stdout.write("\r" + " " * state["width"] + "\r")
            reason = "; ".join(outcome.problems)[:100]
            print(f"  ! Fila {row.number} ({row.data['key']}) pendiente de revisión: {reason}")
        state["width"] = max(state["width"], len(line))
        sys.stdout.write("\r" + line.ljust(state["width"]))
        sys.stdout.flush()

    return show


def choose_translation_engine(config):
    print("\nMotor de traducción")
    print(f"1. Ollama · {config.model}")
    print("2. Google Cloud Translation · requiere clave y envía el texto protegido a Google")
    print("3. Ollama · elegir o instalar otro modelo")
    print("4. DeepL · requiere clave y envía el texto protegido a DeepL")
    print("0. Cancelar")
    default = {"google": "2", "deepl": "4"}.get(config.provider, "1")
    choice = input(f"Elegí el motor [{default}]: ").strip() or default
    if choice == "0":
        return None
    if choice == "1":
        return replace(config, provider="ollama")
    if choice == "2":
        return replace(config, provider="google")
    if choice == "4":
        return replace(config, provider="deepl")
    if choice != "3":
        raise ValueError("Opción de motor no válida.")

    client = tt.ollama_client(config)
    models = client.installed_models()
    for index, name in enumerate(models, start=1):
        print(f"{index}. {name}")
    print("I. Instalar un modelo por nombre (p. ej. qwen2.5:3b)")
    print("0. Cancelar")
    choice = input("Elegí el modelo: ").strip().lower()
    if choice in ("", "0"):
        return None
    if choice == "i":
        model = input("Nombre y etiqueta del modelo en Ollama (Enter para volver): ").strip()
        if not model:
            return None
        print(f"Descargando {model} en Ollama. Puede tardar varios minutos.")
        client.install_model(model)
        print(f"Modelo instalado: {model}")
        return replace(config, provider="ollama", model=model)
    if choice.isascii() and choice.isdecimal() and len(choice) <= len(str(len(models))):
        index = int(choice)
        if 1 <= index <= len(models):
            return replace(config, provider="ollama", model=models[index - 1])
    raise ValueError("Opción de modelo no válida.")


def translate_auto():
    config = load_config_or_none()
    if config is None:
        pause()
        return
    csv_path = ask_file("Pegá la ruta completa del CSV a traducir (ese archivo NO se modifica):")
    try:
        status = ct.compute_status(csv_path, config)
    except (ct.CsvFormatError, OSError) as exc:
        print(f"No pude usar ese CSV: {exc}")
        pause()
        return

    retry_pending = False
    restart = False
    if status.done or status.pending:
        print("\nEncontré una traducción anterior de este CSV:\n")
        print_status(status)
        print("\n1. Continuar donde quedó")
        print("2. Continuar y reintentar también las filas pendientes")
        print("3. Empezar de cero (el avance anterior se renombra, no se borra)")
        choice = input("\nElegí 1, 2 o 3 [1]: ").strip() or "1"
        if choice == "2":
            retry_pending = True
        elif choice == "3":
            restart = True
        elif choice != "1":
            print("Opción no válida.")
            pause()
            return
    elif status.to_translate == 0:
        print("No hay filas para traducir en ese CSV (todas tienen traducción manual o están vacías).")
        pause()
        return

    try:
        config = choose_translation_engine(config)
        if config is None:
            return
        google_api_key = deepl_api_key = None
        if config.provider == "google" and not os.environ.get("LINGOFORGE_GOOGLE_API_KEY", "").strip():
            print("Google Cloud Translation requiere habilitar la API y la facturación en tu proyecto.")
            google_api_key = getpass("Clave de Google Cloud (Enter para cancelar): ").strip()
            if not google_api_key:
                return
        if config.provider == "deepl" and not os.environ.get("LINGOFORGE_DEEPL_API_KEY", "").strip():
            deepl_api_key = getpass("Clave de DeepL (Enter para cancelar): ").strip()
            if not deepl_api_key:
                return
        translator = tt.create_translator(config, google_api_key=google_api_key, deepl_api_key=deepl_api_key)
        translator.check()
    except oc.OllamaUnavailableError as exc:
        print(f"\n{exc}")
        print("Abrí la aplicación Ollama (o ejecutá 'ollama serve' en otra consola) y volvé a intentar.")
        pause()
        return
    except (oc.OllamaError, ProviderUnavailableError, ValueError) as exc:
        print(f"\n{exc}")
        pause()
        return
    print(f"Motor seleccionado: {config.provider} · {config.provider_model}")

    raw_limit = input("\n¿Cuántas filas traducir ahora? Enter = todas (escribí 10 para una prueba corta): ").strip()
    limit = int(raw_limit) if raw_limit.isdigit() and int(raw_limit) > 0 else None

    if restart:
        workdir = ct.default_workdir(csv_path)
        backup = workdir.with_name(workdir.name + "_anterior_" + time.strftime("%Y%m%d_%H%M%S"))
        try:
            workdir.rename(backup)
        except OSError as exc:
            print(f"No pude renombrar la carpeta de avance: {exc}")
            pause()
            return
        print(f"Avance anterior guardado en: {backup}")
    print("\nTraduciendo... (Ctrl+C para pausar; el avance se guarda fila por fila)\n")
    try:
        try:
            result = ct.run_translation(csv_path, translator, config, retry_pending=retry_pending,
                                        limit=limit, on_progress=make_progress_printer())
        finally:
            release = getattr(translator, "release", None)
            if release is not None:
                release()
    except (ct.CsvFormatError, OSError) as exc:
        print(f"\nNo pude continuar: {exc}")
        pause()
        return
    print("\n")
    if result.stopped_reason:
        print(f"CORRIDA DETENIDA: {result.message}")
    else:
        print("CORRIDA TERMINADA")
    print(f"Traducidas ahora: {result.translated} | textos repetidos reutilizados: {result.reused} | "
          f"sin texto que traducir: {result.copied} | pendientes: {result.pending}")
    if not result.input_unchanged:
        print("ATENCIÓN: el CSV de entrada cambió durante la corrida (¿lo abriste y guardaste?).")
    print(f"Carpeta de avance e informes: {result.workdir}")
    print("\nESTADO ACTUAL\n")
    print_status(ct.compute_status(csv_path, config))
    print("\nPara obtener el CSV final elegí la opción 5 del menú.")
    pause()


def show_status():
    config = load_config_or_none()
    if config is None:
        pause()
        return
    csv_path = ask_file("Pegá la ruta completa del CSV original:")
    try:
        status = ct.compute_status(csv_path, config)
    except (ct.CsvFormatError, OSError) as exc:
        print(f"No pude usar ese CSV: {exc}")
        pause()
        return
    print("\nESTADO DE LA TRADUCCIÓN\n")
    print_status(status)
    print(f"\nCarpeta de avance e informes: {ct.default_workdir(csv_path)}")
    pause()


def export_csv():
    config = load_config_or_none()
    if config is None:
        pause()
        return
    csv_path = ask_file("Pegá la ruta completa del CSV original (el que se tradujo):")
    try:
        status = ct.compute_status(csv_path, config)
        if status.pending or status.unprocessed:
            print(f"\nAviso: hay {status.pending} filas pendientes y {status.unprocessed} sin procesar. "
                  "Esas filas conservarán el valor que tenían en 'traduccion'.")
            if input("¿Exportar igual? (s/N): ").strip().lower() not in ("s", "si", "sí"):
                print("Exportación cancelada.")
                pause()
                return
        result = ct.export_final(csv_path, config)
    except (ct.CsvFormatError, ct.ExportError, OSError) as exc:
        print(f"No pude exportar: {exc}")
        pause()
        return
    print("\nEXPORTACIÓN TERMINADA Y VERIFICADA")
    print(f"CSV final: {result.path}")
    print(f"Filas con traducción automática: {result.translated}")
    print(f"Filas pendientes de revisión (sin cambios): {result.pending}")
    print(f"Filas sin procesar (sin cambios): {result.unprocessed}")
    print(f"Filas con traducción manual previa (sin cambios): {result.preserved}")
    print("Verificado: 7 columnas exactas, 6 columnas idénticas al original, variables íntegras, UTF-8 con BOM.")
    if result.blocked:
        print(f"\nBloqueadas por no conservar las variables: {len(result.blocked)}")
        for number, key, reason in result.blocked[:10]:
            print(f"- fila {number} ({key}): {reason}")
    if result.warnings:
        print(f"\nAdvertencias en traducciones manuales (no se modificaron): {len(result.warnings)}")
        for number, key, reason in result.warnings[:10]:
            print(f"- fila {number} ({key}): {reason}")
    if result.pending_report_path:
        print(f"\nLista de filas a revisar: {result.pending_report_path}")
    pause()


def main():
    print("============================================")
    print(f"  NEPHELYM TRANSLATOR - VERSION {VERSION}")
    print("============================================")
    print("1. Extraer textos de JSON a CSV")
    print("2. Aplicar el CSV traducido a copias JSON")
    print("3. Traducir un CSV automáticamente (elegir motor)")
    print("4. Ver el estado de una traducción")
    print("5. Exportar el CSV final")
    choice = input("\nElegí 1, 2, 3, 4 o 5: ").strip()
    if choice == "1":
        extract()
    elif choice == "2":
        apply()
    elif choice == "3":
        translate_auto()
    elif choice == "4":
        show_status()
    elif choice == "5":
        export_csv()
    else:
        print("Opción no válida.")
        input("Presioná Enter para salir...")


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\nOperación cancelada por el usuario.")
        input("Presioná Enter para salir...")
