"""Read-only diagnostics for Unreal game installations and retoc."""

from __future__ import annotations

import os
import json
import re
import shutil
import subprocess
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Optional, Tuple, Union


PACKAGE_EXTENSIONS = {".pak", ".utoc", ".ucas", ".sig"}
RETOC_COMMANDS = (("version", "--version"), ("to-legacy help", "to-legacy", "--help"), ("to-zen help", "to-zen", "--help"))
PROBE_TIMEOUT_SECONDS = 10
MAX_PROBE_OUTPUT_CHARS = 800
PathInput = Union[os.PathLike, str]


@dataclass(frozen=True)
class ToolCommandResult:
    command: tuple[str, ...]
    return_code: Optional[int]
    output: str
    error: Optional[str] = None


@dataclass(frozen=True)
class ToolDiagnostic:
    available: bool
    path: Optional[str]
    commands: tuple[ToolCommandResult, ...] = ()
    error: Optional[str] = None
    probed: bool = False


@dataclass(frozen=True)
class GameScanReport:
    game_root: str
    directory_exists: bool
    executables: tuple[str, ...]
    paks_directories: tuple[str, ...]
    package_files: tuple[str, ...]
    engine_version: Optional[str]
    engine_version_confirmed: bool
    scan_errors: tuple[str, ...]
    retoc: ToolDiagnostic
    localization_method: str = "unknown"

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass(frozen=True)
class SteamGameInstall:
    name: str
    app_id: str
    install_path: str
    library_path: str


def _find_retoc(explicit_path: Optional[PathInput]) -> Optional[Path]:
    """Resolve an explicitly supplied executable or find retoc on PATH."""
    if explicit_path:
        candidate = Path(explicit_path).expanduser()
        if candidate.is_file():
            return candidate.resolve()
        return None

    found = shutil.which("retoc") or shutil.which("retoc.exe")
    return Path(found).resolve() if found else None


_VDF_PAIR = re.compile(r'"((?:\\.|[^"\\])*)"\s+"((?:\\.|[^"\\])*)"')


def _vdf_pairs(text: str) -> Tuple[Tuple[str, str], ...]:
    """Read quoted VDF key/value pairs; braces and comments are ignored."""
    result = []
    for match in _VDF_PAIR.finditer(text):
        try:
            key = json.loads('"' + match.group(1) + '"')
            value = json.loads('"' + match.group(2) + '"')
        except json.JSONDecodeError:
            continue
        result.append((key, value))
    return tuple(result)


def _registry_steam_roots() -> Tuple[Path, ...]:
    roots = []
    try:
        import winreg
    except ImportError:
        return ()

    registry_locations = (
        (winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam"),
        (winreg.HKEY_LOCAL_MACHINE, r"Software\WOW6432Node\Valve\Steam"),
        (winreg.HKEY_LOCAL_MACHINE, r"Software\Valve\Steam"),
    )
    for hive, key_name in registry_locations:
        try:
            with winreg.OpenKey(hive, key_name) as key:
                for value_name in ("SteamPath", "InstallPath"):
                    try:
                        value, _ = winreg.QueryValueEx(key, value_name)
                    except OSError:
                        continue
                    if value:
                        roots.append(Path(value))
        except OSError:
            continue
    return tuple(roots)


def steam_library_paths(steam_roots: Optional[Tuple[PathInput, ...]] = None) -> Tuple[Path, ...]:
    """Find Steam library roots from the registry and libraryfolders.vdf."""
    roots = list(steam_roots) if steam_roots is not None else list(_registry_steam_roots())
    if steam_roots is None:
        for env_name in ("PROGRAMFILES(X86)", "PROGRAMFILES"):
            base = os.environ.get(env_name)
            if base:
                roots.append(Path(base) / "Steam")

    libraries = {}
    for value in roots:
        root = Path(value).expanduser()
        try:
            root = root.resolve()
        except OSError:
            continue
        if not root.is_dir():
            continue
        libraries[str(root).casefold()] = root
        library_file = root / "steamapps" / "libraryfolders.vdf"
        try:
            pairs = _vdf_pairs(library_file.read_text(encoding="utf-8", errors="replace"))
        except OSError:
            continue
        for key, path_value in pairs:
            # Current Steam uses a nested "path" field; older Steam stored
            # the library path directly under its numeric index.
            if key.casefold() != "path" and not key.isdigit():
                continue
            library = Path(path_value).expanduser()
            try:
                library = library.resolve()
            except OSError:
                continue
            if library.is_dir():
                libraries[str(library).casefold()] = library
    return tuple(libraries[key] for key in sorted(libraries))


def discover_steam_games(
    game_name: str,
    *,
    steam_roots: Optional[Tuple[PathInput, ...]] = None,
) -> Tuple[SteamGameInstall, ...]:
    """Find exact Steam manifest name matches across registered libraries."""
    wanted = game_name.strip().casefold()
    if not wanted:
        return ()

    matches = {}
    for library in steam_library_paths(steam_roots):
        steamapps = library / "steamapps"
        try:
            manifests = steamapps.glob("appmanifest_*.acf")
            for manifest in manifests:
                try:
                    pairs = _vdf_pairs(manifest.read_text(encoding="utf-8", errors="replace"))
                except OSError:
                    continue
                fields = {key.casefold(): value for key, value in pairs}
                if fields.get("name", "").strip().casefold() != wanted:
                    continue
                install_dir = fields.get("installdir", "").strip()
                if not install_dir:
                    continue
                install_path = steamapps / "common" / install_dir
                if not install_path.is_dir():
                    continue
                match = SteamGameInstall(
                    name=fields["name"],
                    app_id=manifest.stem[len("appmanifest_"):],
                    install_path=str(install_path.resolve()),
                    library_path=str(library),
                )
                matches[match.install_path.casefold()] = match
        except OSError:
            continue
    return tuple(matches[key] for key in sorted(matches))


def diagnose_retoc(
    explicit_path: Optional[PathInput] = None,
    *,
    run_probes: Optional[bool] = None,
) -> ToolDiagnostic:
    """Locate retoc and, optionally, run fixed read-only version/help probes."""
    executable = _find_retoc(explicit_path)
    if executable is None:
        message = (
            f"No se encontró el archivo indicado: {explicit_path}"
            if explicit_path
            else "retoc no está disponible en PATH."
        )
        return ToolDiagnostic(False, None, error=message)

    if run_probes is None:
        # An explicit path is a user-selected executable. A PATH match is
        # reported but not launched without that selection.
        run_probes = bool(explicit_path)
    if not run_probes:
        return ToolDiagnostic(
            True,
            str(executable),
            error="Detectado en PATH; no se ejecutó. Indicá --retoc para probarlo.",
        )

    results = []
    for command in RETOC_COMMANDS:
        try:
            completed = subprocess.run(
                [str(executable), *command[1:]],
                cwd=str(executable.parent),
                shell=False,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=PROBE_TIMEOUT_SECONDS,
                check=False,
            )
            output = (completed.stdout + completed.stderr).strip()
            results.append(
                ToolCommandResult(
                    command=tuple(command),
                    return_code=completed.returncode,
                    output=output[:MAX_PROBE_OUTPUT_CHARS],
                )
            )
        except subprocess.TimeoutExpired:
            results.append(
                ToolCommandResult(
                    command=tuple(command),
                    return_code=None,
                    output="",
                    error=f"Timeout tras {PROBE_TIMEOUT_SECONDS} segundos.",
                )
            )
        except OSError as exc:
            results.append(
                ToolCommandResult(
                    command=tuple(command),
                    return_code=None,
                    output="",
                    error=str(exc),
                )
            )
    return ToolDiagnostic(True, str(executable), tuple(results), probed=True)


def _walk_error(exc: OSError, errors: list[str], root: Path) -> None:
    try:
        location = Path(exc.filename).relative_to(root)
    except (TypeError, ValueError):
        location = exc.filename or "<desconocido>"
    errors.append(f"{location}: {exc.strerror or exc}")


def is_nephelym_folder(root: Path) -> bool:
    project = root / "OBF"
    return ((project / "Binaries" / "Win64" / "OBF-Win64-Shipping.exe").is_file()
            and (project / "Content" / "Paks").is_dir())


def unreal_localization(root: Path):
    """Recognize a single packaged project, without assuming it loads loose resources."""
    if is_nephelym_folder(root):
        return "nephelym", ()
    projects = []
    for paks in root.glob("*/Content/Paks"):
        project = paks.parent.parent
        if (project.name.casefold() == "engine" or paks.resolve() != paks
                or not paks.is_dir() or not re.fullmatch(r"[\w-]+", project.name)):
            continue
        win64 = project / "Binaries/Win64"
        if (any(f.is_file() for f in win64.glob("*-Win64-Shipping.exe"))
                and any(f.is_file() and f.suffix.lower() in (".pak", ".utoc") for f in paks.iterdir())):
            projects.append(project.name)
    if not projects:
        return "unknown", ()
    local = os.environ.get("LOCALAPPDATA")
    if len(projects) == 1 and local and projects[0].casefold() != "obf":
        base = Path(local) / projects[0] / "Saved/Config"
        configs = tuple(base / name / "Engine.ini" for name in ("WindowsNoEditor", "Windows"))
        existing = tuple(p for p in configs if p.is_file() and p.resolve() == p)
        if len(existing) == 1:
            return "unreal", existing
    return "unreal_pending", ()


def scan_game(
    game_root: PathInput,
    *,
    retoc_path: Optional[PathInput] = None,
    probe_retoc: bool = True,
) -> GameScanReport:
    """Collect executable and package evidence without changing game files.

    The scanner deliberately does not infer or confirm an Unreal version from
    directory names or container extensions.
    """
    root = Path(game_root).expanduser().resolve()
    exists = root.is_dir()
    executables: set[str] = set()
    paks_directories: set[str] = set()
    package_files: set[str] = set()
    errors: list[str] = []

    if exists:
        for current, dirnames, filenames in os.walk(
            root,
            topdown=True,
            onerror=lambda exc: _walk_error(exc, errors, root),
            followlinks=False,
        ):
            current_path = Path(current)
            basename = current_path.name.casefold()

            if basename == "content":
                for child in dirnames:
                    if child.casefold() != "paks":
                        continue
                    paks_path = current_path / child
                    paks_directories.add(paks_path.relative_to(root).as_posix())
                    try:
                        for item in paks_path.iterdir():
                            if item.is_file() and item.suffix.casefold() in PACKAGE_EXTENSIONS:
                                package_files.add(item.relative_to(root).as_posix())
                    except OSError as exc:
                        errors.append(f"{paks_path.relative_to(root)}: {exc}")
                # Content may contain many assets; only its Paks folder matters here.
                dirnames.clear()
                continue

            if basename == "binaries":
                for child in dirnames:
                    if child.casefold() != "win64":
                        continue
                    win64_path = current_path / child
                    try:
                        for item in win64_path.iterdir():
                            if item.is_file() and item.name.casefold().endswith("-win64-shipping.exe"):
                                executables.add(item.relative_to(root).as_posix())
                    except OSError as exc:
                        errors.append(f"{win64_path.relative_to(root)}: {exc}")
                # Avoid walking plugin and symbol trees below Binaries.
                dirnames.clear()
                continue

            # Skip common generated trees that cannot add installation evidence.
            dirnames[:] = [
                name
                for name in dirnames
                if name.casefold() not in {".git", "saved", "intermediate", "deriveddatacache"}
            ]

    try:
        method = unreal_localization(root)[0] if exists else "unknown"
    except OSError as exc:
        errors.append(str(exc))
        method = "unknown"
    return GameScanReport(
        localization_method=method,
        game_root=str(root),
        directory_exists=exists,
        executables=tuple(sorted(executables, key=str.casefold)),
        paks_directories=tuple(sorted(paks_directories, key=str.casefold)),
        package_files=tuple(sorted(package_files, key=str.casefold)),
        engine_version=None,
        engine_version_confirmed=False,
        scan_errors=tuple(errors),
        retoc=diagnose_retoc(
            retoc_path,
            run_probes=probe_retoc and bool(retoc_path),
        ),
    )
