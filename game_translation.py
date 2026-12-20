"""Recorrido de una instalación compatible hasta una traducción para revisar."""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, replace
from pathlib import Path
from threading import Event
from time import monotonic

import csv_translation as csv_workflow
from game_scanner import is_nephelym_folder
from language_profiles import LanguageProfiles, merge_profile
from nephelym_catalog import expanded_catalog
from text_sections import SECTIONS, coverage, section
from ollama_client import OllamaNotStartedError
from text_translator import create_translator, ollama_client
from translation_memory import translation_memory
from ue4_builder import BRIDGE_PROJECT, UE_VERSION


# Scan every readable package under the project, including folders outside the UI.
CATALOG_SCOPE = "all-project-assets-v1"
PROFILE_FILTERS = ("OBF/Content/",)
PROFILE_VERSION = 1
BUNDLED_RETOC = BRIDGE_PROJECT.parent.parent / "retoc" / "retoc.exe"


class GameTranslationError(RuntimeError):
    pass


class ScanCancelled(Exception):
    pass


@dataclass(frozen=True)
class GameTranslation:
    translated_csv: Path
    discovered: int
    translated: int
    pending: int
    unreadable: int
    stopped: str | None
    imported: int = 0
    unmatched: int = 0
    memory_hits: int = 0
    requests: int = 0
    retries: int = 0
    engine_translated: int = 0
    elapsed: float = 0
    first_translation: float | None = None
    cloud_throttled: bool = False
    sections: tuple[tuple[str, int, int], ...] = ()
    section_files: tuple[tuple[str, int], ...] = ()


def project_directory() -> Path:
    local = os.environ.get("LOCALAPPDATA")
    return (Path(local) if local else Path.home() / ".local" / "share") / "LingoForge" / "projects"


def profiles_for(game_root, config):
    root, _, _ = _installation(game_root)
    return LanguageProfiles(project_directory().parent / "profiles", root, config.extra_protect_patterns)


def find_retoc() -> str | None:
    configured = os.environ.get("LINGOFORGE_RETOC")
    return configured or (str(BUNDLED_RETOC) if BUNDLED_RETOC.is_file() else shutil.which("retoc"))


def _runtime_retoc(retoc, project):
    original = Path(retoc).expanduser().resolve()
    if original != BUNDLED_RETOC:
        return str(original)
    # retoc may initialise its compression codec alongside its executable.
    # Give it a writable location outside the game and the application.
    runtime = project / "retoc-0.1.5"
    runtime.mkdir(exist_ok=True)
    executable = runtime / original.name
    if not executable.is_file():
        temporary = executable.with_suffix(".tmp")
        shutil.copyfile(original, temporary)
        os.replace(temporary, executable)
    return str(executable)


def _check_cancel(cancelled):
    if cancelled():
        raise ScanCancelled


def _run_tool(command, cancelled, *, timeout=600):
    _check_cancel(cancelled)
    tool = Path(command[0]).name
    # A child can't change the UI thread. Kill only the child we started on pause.
    try:
        with subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)) as process:
            deadline = monotonic() + timeout
            while True:
                try:
                    stdout, stderr = process.communicate(timeout=0.25)
                    break
                except subprocess.TimeoutExpired:
                    if cancelled() or monotonic() >= deadline:
                        process.kill()
                        process.communicate()
                        _check_cancel(cancelled)
                        raise GameTranslationError(f"{tool} superó el tiempo de espera.")
    except OSError as exc:
        raise GameTranslationError(f"No se pudo ejecutar {tool}: {exc}") from exc
    if process.returncode:
        detail = (stderr or stdout).decode("utf-8", errors="replace").strip()[-1000:]
        raise GameTranslationError(f"{tool} terminó con código {process.returncode}. {detail}")
    return stdout.decode("utf-8", errors="replace")


def _installation(game_root):
    root = Path(game_root).expanduser().resolve()
    project = root / "OBF"
    paks = project / "Content" / "Paks"
    if not is_nephelym_folder(root):
        raise GameTranslationError(
            "Esta carpeta no coincide con el perfil automático de Breeders of the Nephelym (UE4.27)."
        )
    files = sorted((*paks.glob("*.utoc"), *paks.glob("*.ucas")), key=lambda item: item.name.casefold())
    if not files or not all((paks / name).is_file() for name in (
        "global.utoc", "global.ucas", "pakchunk0-WindowsNoEditor.utoc", "pakchunk0-WindowsNoEditor.ucas",
    )):
        raise GameTranslationError("Faltan contenedores IoStore que necesita este perfil.")
    return root, paks, files


def _project_key(root, files, config):
    inventory = [(item.name, stat.st_size, stat.st_mtime_ns) for item in files for stat in (item.stat(),)]
    settings = [PROFILE_VERSION, os.path.normcase(str(root)), inventory,
                config.source_lang_code, config.target_lang_code, config.extra_protect_patterns]
    return hashlib.sha256(json.dumps(settings, ensure_ascii=False).encode("utf-8")).hexdigest()[:24]


def _catalog(project, paks, retoc, dotnet, report, cancelled, *, on_rows=None):
    with tempfile.TemporaryDirectory(prefix="scan-", dir=project) as temporary:
        stage = Path(temporary)
        report("Leyendo el índice de recursos", None, None)
        for container in sorted(paks.glob("*.utoc")):
            try:
                info = _run_tool([retoc, "info", str(container)], cancelled)
            except GameTranslationError as exc:
                raise GameTranslationError(
                    "No pude leer los metadatos de IoStore. Si tu juego usa Oodle, "
                    "elegí una instalación de retoc con el códec disponible. "
                    + str(exc)
                ) from exc
            # Only containers their normal tools expose without decryption can be read.
            flags = next((line for line in info.splitlines() if "container_flags:" in line), None)
            if flags is None or "encrypted" in flags.casefold():
                raise GameTranslationError("Hay un IoStore cifrado o con protección desconocida en este perfil.")
        report("Extrayendo los recursos compatibles", None, None)
        legacy = stage / "legacy"
        command = [retoc, "to-legacy", "--version", UE_VERSION, "--no-shaders", "--no-script-objects"]
        for asset_filter in PROFILE_FILTERS:
            command.extend(("--filter", asset_filter))
        conversion = _run_tool([*command, str(paks), str(legacy)], cancelled, timeout=1800)
        assets = sorted(
            (path for path in legacy.rglob("*.uasset") if path.resolve().is_relative_to(legacy)),
            key=lambda path: ("/content/ui/" not in path.as_posix().casefold(), path),
        )
        if not assets:
            raise GameTranslationError("El escáner no pudo extraer recursos de texto compatibles.")

        report("Preparando el lector de textos Unreal", None, None)
        bridge_source = stage / "bridge"
        bridge_source.mkdir()
        for name in (BRIDGE_PROJECT.name, "Program.cs", "NuGet.Config"):
            shutil.copyfile(BRIDGE_PROJECT.with_name(name), bridge_source / name)
        _check_cancel(cancelled)
        bridge_project = bridge_source / BRIDGE_PROJECT.name
        _run_tool([dotnet, "build", str(bridge_project), "--configuration", "Release",
                   "--nologo", "--verbosity", "quiet"], cancelled, timeout=300)
        bridge = bridge_source / "bin" / "Release" / "net8.0" / "UAssetBridge.dll"
        if not bridge.is_file():
            raise GameTranslationError("El lector Unreal no generó su ejecutable.")

        rows, unreadable = [], 0
        failures = re.search(r"\((\d+) failed\) legacy assets", conversion)
        if failures:
            unreadable = int(failures[1])
        by_path = {str(asset): asset.relative_to(legacy).with_suffix(".json").as_posix() for asset in assets}
        report("Identificando textos", 0, len(assets))
        for start in range(0, len(assets), 24):
            previous = len(rows)
            batch = assets[start:start + 24]
            result = _run_tool([dotnet, str(bridge), "catalog", *map(str, batch)], cancelled)
            entries = [json.loads(line) for line in result.splitlines() if line.strip()]
            if sorted(item["Path"] for item in entries) != sorted(map(str, batch)):
                raise GameTranslationError("El lector Unreal devolvió un catálogo incompleto.")
            for item in entries:
                if "Error" in item:
                    unreadable += 1
                    continue
                for entry in item["Entries"]:
                    rows.append({
                        "archivo": by_path[item["Path"]], "ruta_json": entry["Location"],
                        "namespace": entry["Namespace"], "key": entry["Key"],
                        "original": entry["Source"], "localized_actual": "", "traduccion": "",
                    })
            if on_rows and len(rows) > previous:
                on_rows(rows[previous:])
            report("Identificando textos", start + len(batch), len(assets))
        return rows, unreadable


@contextmanager
def _project_lock(project):
    # The OS releases the lock even if a process exits unexpectedly.
    with (project / ".active").open("a+b") as lock:
        try:
            if os.name == "nt":
                import msvcrt
                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise GameTranslationError("Este proyecto ya se está procesando o la carpeta no permite bloquearlo.") from exc
        yield


def translate_game(game_root, config, *, report, cancelled, workspace=None,
                   retoc_path=None, google_api_key=None, deepl_api_key=None, profile_csv=None,
                   fill_missing=True, confirm_start_ollama=None, fast_cloud=False, selected_sections=None):
    """Escanea, prepara y reanuda la traducción sin requerir un CSV externo."""
    started = monotonic()
    report("Analizando la instalación", None, None)
    # Automatic runs always reuse finished rows, including when the engine changes.
    if selected_sections is not None:
        selected_sections = frozenset(selected_sections)
        if not selected_sections or not selected_sections <= set(SECTIONS):
            raise ValueError("ui.coverage.select_one")
    config = replace(config, retranslate_existing=False, preserve_filled_rows=profile_csv is not None)
    root, paks, files = _installation(game_root)
    workspace = Path(workspace or project_directory()).resolve()
    if workspace.is_relative_to(root):
        raise GameTranslationError("La carpeta de trabajo tiene que estar fuera de la instalación.")
    project = workspace / _project_key(root, files, config)
    project.mkdir(parents=True, exist_ok=True)
    with _project_lock(project), ExitStack() as cleanup:
        catalog = project / "catalog.json"
        source = project / "juego.csv"
        progress_source = source
        pending_rows = []
        attempted = set()
        outcomes = []
        translator = None
        checked = False
        first_translation = None
        interrupted = Event()
        memory_path = workspace / "translation-memory.sqlite3"
        profile = Path(profile_csv).stem.casefold() if profile_csv else ""

        def cancelled_job():
            return interrupted.is_set() or cancelled()

        def ensure_engine():
            nonlocal checked
            if checked:
                return
            report("Conectando con el motor de traducción", None, None)
            try:
                translator.check()
            except OllamaNotStartedError:
                if confirm_start_ollama is None:
                    raise
                if not confirm_start_ollama():
                    raise ScanCancelled from None
                report("Iniciando Ollama", None, None)
                if not ollama_client(config).start_local(cancelled_job):
                    raise ScanCancelled from None
                translator.check()
            checked = True

        def run_rows(path, *, streamed=False):
            nonlocal translator, first_translation
            if translator is None:
                translator = create_translator(config, google_api_key=google_api_key, deepl_api_key=deepl_api_key)
                if config.provider == "ollama":
                    release = getattr(translator, "release", None)
                    if release is not None:
                        cleanup.callback(release)
                if fast_cloud and config.provider in ("google", "deepl"):
                    translator.cloud_parallel = True

            def on_progress(result, done, total, row, status, outcome):
                nonlocal first_translation
                if first_translation is None and status in ("ok", "memory", "reused"):
                    first_translation = monotonic() - started
                if not streamed:
                    report("Traduciendo textos", done, total)

            with translation_memory(memory_path, config, profile) as memory:
                return csv_workflow.run_translation(
                    path, translator, config, retry_pending=True, cancelled=cancelled_job,
                    workdir=csv_workflow.default_workdir(progress_source), memory=memory,
                    before_translate=ensure_engine, report_pending=not streamed,
                    attempted=attempted,
                    eligible=(lambda row: section(row) in selected_sections)
                    if selected_sections is not None else None,
                    on_start=None if streamed else lambda total: report("Traduciendo textos", 0, total),
                    on_progress=on_progress,
                )

        def run_batch(rows, batch_path):
            csv_workflow.write_csv_atomic(batch_path, rows)
            try:
                return run_rows(batch_path, streamed=True)
            except ScanCancelled:
                return csv_workflow.RunResult(stopped_reason="interrupted")

        def scan_and_translate(retoc, dotnet):
            future = None
            batch_path = project / "scan-batch.csv"
            with ThreadPoolExecutor(max_workers=1) as pool:
                def publish(rows):
                    nonlocal future
                    pending_rows.extend(rows)
                    if future and future.done():
                        outcomes.append(future.result())
                        future = None
                    if not future and not any(item.stopped_reason for item in outcomes):
                        future = pool.submit(run_batch, pending_rows[:], batch_path)
                        pending_rows.clear()

                def scan_progress(phase, done, total):
                    if phase == "Identificando textos" and (future or outcomes):
                        phase = "Escaneando y traduciendo en paralelo"
                    report(phase, done, total)

                try:
                    scanned = _catalog(project, paks, retoc, dotnet, scan_progress, cancelled, on_rows=publish)
                except BaseException:
                    interrupted.set()
                    raise
                finally:
                    if future:
                        try:
                            outcomes.append(future.result())
                        except BaseException:
                            if not interrupted.is_set():
                                raise
                    batch_path.unlink(missing_ok=True)
            return scanned

        metadata = json.loads(catalog.read_text(encoding="utf-8")) if catalog.is_file() else {}
        if not source.is_file() or metadata.get("scope") != CATALOG_SCOPE:
            retoc = retoc_path or find_retoc()
            dotnet = shutil.which("dotnet")
            if not retoc or not dotnet:
                raise GameTranslationError("Para detectar recursos instalá el SDK de .NET 8 e indicá dónde está retoc 0.1.5.")
            retoc = _runtime_retoc(retoc, project)
            if _run_tool([retoc, "--version"], cancelled).strip() != "retoc_cli 0.1.5":
                raise GameTranslationError("Este perfil se probó con retoc 0.1.5.")
            if fill_missing and profile_csv is None and selected_sections is None:
                rows, unreadable = scan_and_translate(retoc, dotnet)
            else:
                rows, unreadable = _catalog(project, paks, retoc, dotnet, report, cancelled)
            if not rows:
                raise GameTranslationError("No encontré FText compatibles en los recursos de este perfil.")
            csv_workflow.write_csv_atomic(source, rows)
            metadata = {"rows": len(rows), "unreadable": unreadable, "scope": CATALOG_SCOPE}
            temporary = catalog.with_suffix(".tmp")
            temporary.write_text(json.dumps(metadata), encoding="utf-8")
            os.replace(temporary, catalog)
        _check_cancel(cancelled)
        report("ui.coverage.scanning", None, None)
        original_source = source
        source = expanded_catalog(root, source, cancelled)
        _check_cancel(cancelled)
        discovered = len(csv_workflow.read_csv_rows(source))
        imported = available = 0
        if profile_csv is not None:
            report("Vinculando el perfil con el catálogo del juego", None, None)
            profile_csv = Path(profile_csv)
            profile_version = csv_workflow.file_sha256(profile_csv)
            merged, imported, available = merge_profile(
                csv_workflow.read_csv_rows(source), csv_workflow.read_csv_rows(profile_csv),
                config.extra_protect_patterns,
            )
            if csv_workflow.file_sha256(profile_csv) != profile_version:
                raise GameTranslationError("El perfil cambió durante la lectura. Volvé a seleccionarlo.")
            if not imported:
                raise GameTranslationError("El CSV del perfil no coincide con los recursos de esta instalación.")
            catalogue_revision = ("-" + csv_workflow.file_sha256(source)[:12]
                                  if source != original_source else "")
            profile_project = project / f"perfil-{profile_version[:24]}{catalogue_revision}"
            profile_project.mkdir(exist_ok=True)
            source = profile_project / "juego.csv"
            progress_source = source
            if not source.is_file():
                csv_workflow.write_csv_atomic(source, merged)
            if catalogue_revision:
                # Reuse previous results for this exact profile after a catalogue expansion.
                progress_dir = csv_workflow.default_workdir(progress_source)
                if not progress_dir.exists():
                    previous = []
                    prefix = f"perfil-{profile_version[:24]}"
                    for directory in project.glob(prefix + "*"):
                        if directory.name != prefix and not directory.name.startswith(prefix + "-"):
                            continue
                        journal = csv_workflow.ProgressStore(
                            csv_workflow.default_workdir(directory / "juego.csv"))
                        if journal.path.is_file():
                            previous.append(journal)
                    if previous:
                        # Entries are keyed by row identity and survive catalog changes.
                        latest = max(previous, key=lambda journal: journal.path.stat().st_mtime_ns)
                        shutil.copytree(latest.workdir, progress_dir)
            with translation_memory(memory_path, config, profile) as memory:
                memory.remember_manual(csv_workflow.read_csv_rows(source))
            _check_cancel(cancelled)
        if fill_missing and not any(item.stopped_reason for item in outcomes):
            outcomes.append(run_rows(source))
        stopped = next((item for item in outcomes if item.stopped_reason), None)
        stop_message = (stopped.message or "La corrida se pausó.") if stopped else None
        report("Guardando la traducción para revisar", None, None)
        exported = csv_workflow.export_final(source, config, csv_workflow.default_workdir(progress_source))
        exported_rows = csv_workflow.read_csv_rows(exported.path)
        sections = coverage(exported_rows, lambda row: csv_workflow.needs_translation(row, config))
        files = {name: set() for name in SECTIONS}
        for row in exported_rows:
            files[section(row.data)].add(row.data["archivo"])
        section_files = tuple((name, len(paths)) for name, paths in files.items())
        return GameTranslation(exported.path, discovered, exported.translated + exported.preserved,
                               exported.pending + exported.unprocessed + len(exported.blocked),
                               metadata["unreadable"], stop_message, imported, max(0, available - imported),
                               sum(item.memory_hits for item in outcomes),
                               getattr(translator, "requests", 0) if translator is not None else 0,
                               sum(item.retries for item in outcomes) + getattr(translator, "batch_retries", 0),
                               sum(item.translated for item in outcomes),
                               monotonic() - started, first_translation,
                               bool(fast_cloud and translator is not None
                                    and config.provider in ("google", "deepl") and not translator.cloud_parallel),
                               sections, section_files)
