"""Command-line entry point for read-only LingoForge game diagnostics."""

from __future__ import annotations

import argparse
import json
import sys
from typing import List, Optional

from game_scanner import discover_steam_games, scan_game


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Inspecciona una instalación Unreal y retoc sin modificar archivos."
    )
    parser.add_argument(
        "carpeta_juego",
        nargs="?",
        help="Ruta a la carpeta de instalación del juego",
    )
    parser.add_argument(
        "--steam-game",
        metavar="NOMBRE",
        help="Busca un nombre exacto en los manifiestos de bibliotecas Steam locales.",
    )
    parser.add_argument(
        "--retoc",
        help="Ruta a retoc.exe. Si se omite, se busca retoc en PATH.",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Imprime el informe completo en JSON.",
    )
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    args = _parser().parse_args(argv)
    if bool(args.carpeta_juego) == bool(args.steam_game):
        _parser().error("indicá una carpeta de juego o --steam-game NOMBRE")

    if args.steam_game:
        installations = discover_steam_games(args.steam_game)
        if args.json:
            matches = []
            for install in installations:
                report = scan_game(install.install_path, retoc_path=args.retoc)
                matches.append({"steam_install": install.__dict__, "diagnostic": report.to_dict()})
            print(json.dumps({"steam_game": args.steam_game, "matches": matches}, ensure_ascii=False, indent=2))
        else:
            if not installations:
                print(f"No se encontró una instalación Steam para: {args.steam_game}")
                return 2
            for index, install in enumerate(installations, 1):
                print(f"Instalación Steam {index}: {install.name} (AppID {install.app_id})")
                print(f"Biblioteca: {install.library_path}")
                print(f"Carpeta: {install.install_path}")
                report = scan_game(install.install_path, retoc_path=args.retoc)
                _print_report(report)
        return 0 if installations else 2

    report = scan_game(args.carpeta_juego, retoc_path=args.retoc)
    if args.json:
        print(json.dumps(report.to_dict(), ensure_ascii=False, indent=2))
    else:
        _print_report(report)
    return 0 if report.directory_exists else 2


def _print_report(report) -> None:
    print("LINGOFORGE — DIAGNÓSTICO DE SOLO LECTURA")
    print(f"Carpeta: {report.game_root}")
    print(f"Directorio encontrado: {'sí' if report.directory_exists else 'no'}")
    print(f"Versión de Unreal: {'confirmada: ' + report.engine_version if report.engine_version_confirmed else 'no confirmada'}")
    print("Ejecutables Shipping:")
    for path in report.executables:
        print(f"  - {path}")
    if not report.executables:
        print("  (ninguno detectado)")
    print(f"Método de localización (Unreal genérico es experimental): {report.localization_method}")
    print("Directorios Paks:")
    for path in report.paks_directories:
        print(f"  - {path}")
    if not report.paks_directories:
        print("  (ninguno detectado)")
    print("Paquetes detectados:")
    for path in report.package_files:
        print(f"  - {path}")
    if not report.package_files:
        print("  (ninguno detectado)")
    print("retoc:")
    if report.retoc.available:
        print(f"  Ruta: {report.retoc.path}")
        if not report.retoc.probed:
            print(f"  {report.retoc.error}")
        for probe in report.retoc.commands:
            state = f"código {probe.return_code}" if probe.return_code is not None else probe.error
            print(f"  {' '.join(probe.command)}: {state}")
            if probe.output:
                print(f"    {probe.output.splitlines()[0]}")
    else:
        print(f"  {report.retoc.error}")
    for error in report.scan_errors:
        print(f"Aviso de lectura: {error}")


if __name__ == "__main__":
    sys.exit(main())
