"""Build and verify a one-resource UE4.27 IoStore overlay in an isolated folder."""

from __future__ import annotations

import json
import os
import re
import shutil
import struct
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import List, Optional, Tuple

import variable_protection


BRIDGE_PROJECT = Path(__file__).resolve().parent / "tools" / "uasset_bridge" / "UAssetBridge.csproj"
BRIDGE_DLL = BRIDGE_PROJECT.parent / "bin" / "Release" / "net8.0" / "UAssetBridge.dll"
BRIDGE_MAGIC = b"LFGASSET"
COMMAND_TIMEOUT_SECONDS = 300
UE_VERSION = "UE4_27"
PAK_VERSION = "V11"
RETOC_VERSION = "retoc_cli 0.1.5"
REPAK_VERSION = "repak_cli 0.2.3"


class UnrealBuildError(RuntimeError):
    """The selected asset could not be safely rebuilt and verified."""


@dataclass(frozen=True)
class UnrealBuildResult:
    utoc_path: Path
    ucas_path: Path
    asset_path: str
    text_key: str


def build_csv_row_overlay(
    game_root: os.PathLike | str,
    paks_dir: os.PathLike | str,
    *,
    row: dict,
    retoc_exe: os.PathLike | str,
    repak_exe: os.PathLike | str,
    output_parent: os.PathLike | str,
    dotnet_exe: Optional[str] = None,
) -> UnrealBuildResult:
    """Build from one already translated row produced by the existing CSV flow."""
    required = {"archivo", "key", "original", "traduccion"}
    if not isinstance(row, dict) or not required.issubset(row):
        raise UnrealBuildError("La fila debe provenir del CSV validado de siete columnas.")
    if not row["traduccion"].strip():
        raise UnrealBuildError("La fila elegida no tiene una traducción para construir.")
    if not variable_protection.same_variables(row["original"], row["traduccion"]):
        raise UnrealBuildError("La traducción no conserva las variables del texto original.")
    return build_single_asset_overlay(
        game_root,
        paks_dir,
        asset_file=row["archivo"],
        text_key=row["key"],
        expected_source=row["original"],
        translation=row["traduccion"],
        retoc_exe=retoc_exe,
        repak_exe=repak_exe,
        output_parent=output_parent,
        dotnet_exe=dotnet_exe,
    )


def _inside(path: Path, parent: Path) -> bool:
    try:
        path.relative_to(parent)
        return True
    except ValueError:
        return False


def _asset_filter(asset_file: str) -> str:
    name = PurePosixPath(asset_file.replace("\\", "/")).name
    suffix = Path(name).suffix.casefold()
    stem = name[:-len(suffix)] if suffix else ""
    if suffix not in {".json", ".uasset"} or not stem or stem.startswith("."):
        raise UnrealBuildError("La fila CSV no contiene un nombre de recurso válido.")
    return stem


def _run(command: List[str], *, cwd: Optional[Path] = None) -> bytes:
    try:
        completed = subprocess.run(
            command,
            cwd=str(cwd) if cwd else None,
            shell=False,
            capture_output=True,
            timeout=COMMAND_TIMEOUT_SECONDS,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise UnrealBuildError(
            f"El comando {Path(command[0]).name} superó el límite de {COMMAND_TIMEOUT_SECONDS} segundos."
        ) from exc
    except OSError as exc:
        raise UnrealBuildError(f"No se pudo ejecutar {Path(command[0]).name}: {exc}") from exc
    if completed.returncode != 0:
        detail = (completed.stderr or completed.stdout).decode("utf-8", errors="replace").strip()
        if len(detail) > 1200:
            detail = detail[-1200:]
        raise UnrealBuildError(
            f"{Path(command[0]).name} terminó con código {completed.returncode}: {detail}"
        )
    return completed.stdout


def _require_tool_version(executable: Path, expected: str) -> None:
    actual = _run([str(executable), "--version"]).decode("utf-8", errors="replace").strip()
    if actual != expected:
        raise UnrealBuildError(
            f"Se verificó {actual or 'una versión desconocida'}; esta prueba requiere {expected}."
        )


def _bridge_dll(dotnet_exe: str) -> Path:
    if not BRIDGE_PROJECT.is_file():
        raise UnrealBuildError(f"No se encontró el puente UAssetAPI: {BRIDGE_PROJECT}")
    sources = [BRIDGE_PROJECT, BRIDGE_PROJECT.with_name("Program.cs"), BRIDGE_PROJECT.with_name("NuGet.Config")]
    newest_source = max(path.stat().st_mtime for path in sources if path.exists())
    if not BRIDGE_DLL.is_file() or BRIDGE_DLL.stat().st_mtime < newest_source:
        _run(
            [dotnet_exe, "build", str(BRIDGE_PROJECT), "--configuration", "Release", "--nologo", "--verbosity", "quiet"],
            cwd=BRIDGE_PROJECT.parent,
        )
    if not BRIDGE_DLL.is_file():
        raise UnrealBuildError("El puente UAssetAPI no generó su ejecutable .NET 8.")
    return BRIDGE_DLL


def _bridge_inspect(dotnet_exe: str, bridge: Path, asset: Path) -> List[dict]:
    raw = _run([dotnet_exe, str(bridge), "inspect", str(asset)])
    try:
        entries = json.loads(raw.decode("utf-8"))
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise UnrealBuildError(f"UAssetAPI devolvió un informe inválido para {asset.name}.") from exc
    if not isinstance(entries, list):
        raise UnrealBuildError(f"UAssetAPI devolvió una estructura inesperada para {asset.name}.")
    return entries


def _bridge_edit(
    dotnet_exe: str,
    bridge: Path,
    asset: Path,
    key: str,
    source: str,
    translation: str,
) -> Tuple[bytes, bytes]:
    raw = _run([dotnet_exe, str(bridge), "edit", str(asset), key, source, translation])
    if len(raw) < len(BRIDGE_MAGIC) + 8 or raw[:len(BRIDGE_MAGIC)] != BRIDGE_MAGIC:
        raise UnrealBuildError("UAssetAPI devolvió datos de serialización incompletos.")
    offset = len(BRIDGE_MAGIC)
    uasset_length = struct.unpack_from("<I", raw, offset)[0]
    offset += 4
    if uasset_length > len(raw) - offset - 4:
        raise UnrealBuildError("El tamaño del .uasset serializado es inválido.")
    uasset = raw[offset:offset + uasset_length]
    offset += uasset_length
    uexp_length = struct.unpack_from("<I", raw, offset)[0]
    offset += 4
    if uexp_length != len(raw) - offset:
        raise UnrealBuildError("El tamaño del .uexp serializado es inválido.")
    return uasset, raw[offset:]


def _move_to_unique_folder(stage: Path, parent: Path, base_name: str) -> Path:
    for index in range(1, 10000):
        suffix = "" if index == 1 else f"_{index}"
        candidate = parent / f"{base_name}{suffix}"
        if not candidate.exists():
            try:
                os.rename(stage, candidate)
                return candidate
            except FileExistsError:
                # Another build claimed this name after the existence check.
                continue
            except OSError:
                if candidate.exists():
                    continue
                raise
    raise UnrealBuildError("No se pudo reservar un nombre de salida sin sobrescribir archivos.")


def build_single_asset_overlay(
    game_root: os.PathLike | str,
    paks_dir: os.PathLike | str,
    *,
    asset_file: str,
    text_key: str,
    expected_source: str,
    translation: str,
    retoc_exe: os.PathLike | str,
    repak_exe: os.PathLike | str,
    output_parent: os.PathLike | str,
    dotnet_exe: Optional[str] = None,
) -> UnrealBuildResult:
    """Build a verified test container for one translated FText.

    The game installation is read-only. Both final container files are placed
    in a uniquely named output subdirectory outside the installation.
    """
    root = Path(game_root).expanduser().resolve()
    paks = Path(paks_dir).expanduser().resolve()
    parent = Path(output_parent).expanduser().resolve()
    retoc = Path(retoc_exe).expanduser().resolve()
    repak = Path(repak_exe).expanduser().resolve()
    dotnet = dotnet_exe or shutil.which("dotnet")

    if not root.is_dir() or not _inside(paks, root) or not paks.is_dir():
        raise UnrealBuildError("La carpeta Paks debe existir dentro de la instalación indicada.")
    if not any(paks.glob("*.utoc")):
        raise UnrealBuildError("La carpeta Paks no contiene archivos UTOC para inspeccionar.")
    if _inside(parent, root):
        raise UnrealBuildError("La salida debe quedar fuera de la instalación del juego.")
    if not retoc.is_file() or not repak.is_file():
        raise UnrealBuildError("Indicá rutas existentes a retoc.exe y repak.exe.")
    if not dotnet:
        raise UnrealBuildError("La reconstrucción necesita .NET 8 SDK para ejecutar UAssetAPI.")
    if not text_key or not expected_source or not translation:
        raise UnrealBuildError("La clave, el original y la traducción deben tener contenido.")

    parent.mkdir(parents=True, exist_ok=True)
    if _inside(parent, root):
        raise UnrealBuildError("La salida debe quedar fuera de la instalación del juego.")

    asset_stem = _asset_filter(asset_file)
    _require_tool_version(retoc, RETOC_VERSION)
    _require_tool_version(repak, REPAK_VERSION)
    bridge = _bridge_dll(dotnet)
    slug = re.sub(r"[^A-Za-z0-9_-]+", "_", asset_stem).strip("_")[:64] or "asset"
    output_name = f"LingoForge_UE4_27_{slug}"

    with tempfile.TemporaryDirectory(prefix="lingoforge-ue4-", dir=str(parent)) as temporary:
        stage = Path(temporary)
        legacy_dir = stage / "legacy"
        _run([
            str(retoc), "to-legacy", "--version", UE_VERSION,
            "--filter", asset_stem, str(paks), str(legacy_dir),
        ])

        candidates = sorted(legacy_dir.rglob("*.uasset"), key=lambda path: str(path).casefold())
        matches = []
        candidate_entries = {}
        for asset_path in candidates:
            entries = _bridge_inspect(dotnet, bridge, asset_path)
            candidate_entries[asset_path] = entries
            for entry in entries:
                if entry.get("Key") == text_key:
                    matches.append((asset_path, entry))
        if len(matches) != 1:
            raise UnrealBuildError(
                f"La clave {text_key} debe aparecer en un solo recurso; se encontraron {len(matches)} coincidencias."
            )

        source_asset, selected_entry = matches[0]
        if selected_entry.get("Text") != expected_source:
            raise UnrealBuildError("El texto binario original no coincide con la fila seleccionada del CSV.")

        uasset_bytes, uexp_bytes = _bridge_edit(
            dotnet, bridge, source_asset, text_key, expected_source, translation
        )
        edited_dir = stage / "pak-source"
        relative_asset = source_asset.relative_to(legacy_dir)
        edited_asset = edited_dir / relative_asset
        edited_asset.parent.mkdir(parents=True, exist_ok=True)
        edited_asset.write_bytes(uasset_bytes)
        edited_uexp = edited_asset.with_suffix(".uexp")
        edited_uexp.write_bytes(uexp_bytes)

        original_entries = candidate_entries[source_asset]
        reread_entries = _bridge_inspect(dotnet, bridge, edited_asset)
        expected_entries = [dict(entry) for entry in original_entries]
        target_indexes = [index for index, entry in enumerate(expected_entries) if entry.get("Key") == text_key]
        if len(target_indexes) != 1:
            raise UnrealBuildError("La clave dejó de ser única al volver a leer el recurso serializado.")
        expected_entries[target_indexes[0]]["Text"] = translation
        if reread_entries != expected_entries:
            raise UnrealBuildError("La validación posterior detectó cambios distintos a la traducción elegida.")

        staged_pak = stage / f"{output_name}.pak"
        _run([
            str(repak), "pack", "--mount-point", "../../../", "--version", PAK_VERSION,
            str(edited_dir), str(staged_pak),
        ])
        staged_utoc = stage / f"{output_name}.utoc"
        _run([
            str(retoc), "to-zen", "--version", UE_VERSION, "--filter", asset_stem,
            str(staged_pak), str(staged_utoc),
        ])
        _run([str(retoc), "verify", str(staged_utoc)])
        listing = _run([str(retoc), "list", "--path", str(staged_utoc)]).decode("utf-8", errors="replace")
        chunk_id = None
        package_path = None
        for line in listing.splitlines():
            parts = line.split(None, 3)
            if len(parts) == 4 and parts[2] == "ExportBundleData" and parts[3].casefold().endswith(".uasset"):
                if asset_stem.casefold() in parts[3].casefold():
                    if chunk_id is not None:
                        raise UnrealBuildError("El contenedor generado contiene más de un recurso candidato.")
                    chunk_id, package_path = parts[1], parts[3]
        if not chunk_id or not package_path:
            raise UnrealBuildError("No se encontró el recurso traducido en el índice del UTOC generado.")

        extracted_chunk = stage / "verify.uasset"
        _run([str(retoc), "get", str(staged_utoc), chunk_id, str(extracted_chunk)])
        chunk = extracted_chunk.read_bytes()
        encoded_texts = (translation.encode("utf-16-le"), translation.encode("utf-8"))
        if text_key.encode("ascii", errors="ignore") not in chunk or not any(value in chunk for value in encoded_texts):
            raise UnrealBuildError("El chunk extraído no contiene la clave y traducción esperadas.")

        # Only the verified container and its data accompany the user-facing result.
        for intermediate in (legacy_dir, edited_dir, staged_pak, extracted_chunk):
            try:
                intermediate.resolve().relative_to(stage.resolve())
            except ValueError as exc:
                raise UnrealBuildError("Un archivo temporal salió del directorio de construcción.") from exc
            if intermediate.is_dir():
                shutil.rmtree(intermediate)
            elif intermediate.exists():
                intermediate.unlink()
        final_dir = _move_to_unique_folder(stage, parent, output_name)

    final_utoc = final_dir / f"{output_name}.utoc"
    final_ucas = final_utoc.with_suffix(".ucas")
    if not final_utoc.is_file() or not final_ucas.is_file():
        raise UnrealBuildError("El contenedor validado no quedó completo en la carpeta de salida.")
    return UnrealBuildResult(final_utoc, final_ucas, package_path, text_key)
