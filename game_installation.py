"""Resolve a supported game folder to its available installation method."""
from dataclasses import dataclass
from pathlib import Path

from game_scanner import unreal_localization
from luanti_install import LuantiLocale


@dataclass(frozen=True)
class InstallationTarget:
    method: str
    components: tuple[Path, ...] = ()

    def editable_locale(self, component: Path, language: str) -> LuantiLocale:
        if self.method != "luanti_tr" or component not in self.components:
            raise ValueError("ui.install.choose_mod")
        return LuantiLocale.inspect(component, language)


def _children(folder: Path):
    if folder.is_dir() and not folder.is_symlink() and folder.resolve() == folder:
        for entry in sorted(folder.iterdir()):
            if entry.is_dir() and not entry.is_symlink() and entry.resolve() == entry:
                yield entry


def _mods(folder: Path):
    for entry in _children(folder):
        if (entry / "mod.conf").is_file():
            yield entry
        elif (entry / "modpack.conf").is_file() or (entry / "modpack.txt").is_file():
            yield from (mod for mod in _children(entry) if (mod / "mod.conf").is_file())


def detect_installation(folder) -> InstallationTarget:
    root = Path(folder).expanduser().resolve(strict=True)
    if not root.is_dir():
        raise NotADirectoryError(root)
    method, configs = unreal_localization(root)
    if method != "unknown":
        return InstallationTarget(method, configs)
    if (root / "mod.conf").is_file():
        return InstallationTarget("luanti_tr", (root,))
    is_luanti_root = any(
        (root / directory / exe).is_file()
        for directory in ("bin", "")
        for exe in ("luanti.exe", "minetest.exe", "luanti", "minetest")
    )
    is_luanti_game = (root / "game.conf").is_file()
    is_luanti_pack = any((root / name).is_file() for name in ("modpack.conf", "modpack.txt"))
    if not (is_luanti_root or is_luanti_game or is_luanti_pack):
        return InstallationTarget("unknown")
    mods = list(_mods(root if is_luanti_pack else root / "mods"))
    if is_luanti_root:
        for game in _children(root / "games"):
            if (game / "game.conf").is_file():
                mods.extend(_mods(game / "mods"))
    # Include mods without a template so LingoForge can still restore a previous install.
    return InstallationTarget("luanti_tr", tuple(sorted(set(mods))))
