"""Locate Steam installations without assuming which drive holds the games."""
import os
from pathlib import Path
import re


def _steam_roots():
    if os.name == 'nt':
        import winreg

        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r'Software\Valve\Steam') as key:
                yield Path(winreg.QueryValueEx(key, 'SteamPath')[0])
        except OSError:
            pass
        for variable in ('ProgramFiles(x86)', 'ProgramFiles'):
            if location := os.environ.get(variable):
                yield Path(location) / 'Steam'
    else:
        yield Path.home() / '.steam' / 'steam'
        yield Path.home() / '.local' / 'share' / 'Steam'


def steam_libraries():
    seen = set()
    for root in _steam_roots():
        libraries = [root]
        try:
            config = (root / 'steamapps' / 'libraryfolders.vdf').read_text(encoding='utf-8-sig')
        except (OSError, UnicodeError):
            pass
        else:
            libraries += [Path(path.replace('\\\\', '\\')) for path in re.findall(r'"path"\s+"([^"]+)"', config)]
        for path in libraries:
            if path.is_dir() and (resolved := path.resolve()) not in seen:
                seen.add(resolved)
                yield resolved


def find_steam_game(install_names, game_folder, *, marker='gameinfo.txt'):
    for library in steam_libraries():
        for name in install_names:
            directory = library / 'steamapps' / 'common' / name / game_folder
            if (directory / marker).is_file():
                return directory
    return None
