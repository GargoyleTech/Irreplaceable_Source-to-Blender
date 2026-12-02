"""Source 1 game search paths, VPK index, and BSP-embedded asset lookup."""
from dataclasses import dataclass
import io
from pathlib import Path
import re
import struct
import zipfile


_VPK_SIGNATURE = 0x55AA1234
_VPK_ENTRY = struct.Struct('<IHHIIH')
_MAX_TREE_BYTES = 128 * 1024 * 1024
_MAX_ASSET_BYTES = 1024 * 1024 * 1024


def _virtual_path(path):
    name = str(path).replace('\\', '/')
    if name.startswith('//'):
        raise ValueError(f'Invalid Source asset path: {path}')
    # Some shipped MDLs contain an empty material search-path component,
    # producing paths such as materials//models/items/medkit.vmt.
    parts = [part for part in name.strip('/').split('/') if part and part != '.']
    if not parts or any(part == '..' or ':' in part for part in parts):
        raise ValueError(f'Invalid Source asset path: {path}')
    return '/'.join(parts)


@dataclass(frozen=True)
class SourceAsset:
    source: str
    data: bytes
    path: Path | None = None


@dataclass(frozen=True)
class MapEntry:
    path: str
    source: str
    archive: bool


class VPK:
    """Source VPK v1/v2 directory, including preload and split archives."""
    def __init__(self, filename):
        self.path = Path(filename).resolve()
        self.entries = None
        self.data_offset = 0

    def _index(self):
        if self.entries is not None:
            return
        with self.path.open('rb') as stream:
            header = stream.read(12)
            if len(header) != 12:
                raise ValueError(f'Truncated VPK header: {self.path}')
            signature, version, tree_size = struct.unpack('<III', header)
            if signature != _VPK_SIGNATURE or version not in (1, 2):
                raise ValueError(f'Unsupported VPK header: {self.path}')
            header_size = 12 if version == 1 else 28
            if version == 2 and len(stream.read(16)) != 16:
                raise ValueError(f'Truncated VPK v2 header: {self.path}')
            if tree_size > _MAX_TREE_BYTES:
                raise ValueError(f'VPK directory is too large: {self.path}')
            tree = stream.read(tree_size)
            if len(tree) != tree_size:
                raise ValueError(f'Truncated VPK directory: {self.path}')
        self.data_offset = header_size + tree_size
        position = 0
        entries = {}

        def string():
            nonlocal position
            end = tree.find(b'\0', position)
            if end < 0:
                raise ValueError(f'Unterminated VPK directory string: {self.path}')
            result = tree[position:end].decode('utf-8', errors='surrogateescape')
            position = end + 1
            return result

        while extension := string():
            while directory := string():
                while basename := string():
                    if position + _VPK_ENTRY.size > len(tree):
                        raise ValueError(f'Truncated VPK directory entry: {self.path}')
                    crc, preload_size, archive, offset, length, terminator = _VPK_ENTRY.unpack_from(tree, position)
                    position += _VPK_ENTRY.size
                    if terminator != 0xffff or position + preload_size > len(tree):
                        raise ValueError(f'Invalid VPK directory entry: {self.path}')
                    preload = tree[position:position + preload_size]
                    position += preload_size
                    name = basename + ('.' + extension if extension != ' ' else '')
                    name = (directory + '/' if directory != ' ' else '') + name
                    name = _virtual_path(name)
                    entries.setdefault(name.casefold(), (name, archive, offset, length, preload, crc))
        if position != len(tree):
            raise ValueError(f'Unexpected VPK directory data: {self.path}')
        self.entries = entries

    def names(self):
        self._index()
        return (entry[0] for entry in self.entries.values())

    def read(self, name):
        self._index()
        entry = self.entries.get(_virtual_path(name).casefold())
        if entry is None:
            return None
        _, archive, offset, length, preload, _ = entry
        if len(preload) + length > _MAX_ASSET_BYTES:
            raise ValueError(f'VPK asset is too large: {name}')
        if not length:
            return preload
        if archive == 0x7fff:
            filename, start = self.path, self.data_offset + offset
        else:
            stem = self.path.stem
            if stem.casefold().endswith('_dir'):
                stem = stem[:-4]
            filename, start = self.path.with_name(f'{stem}_{archive:03d}.vpk'), offset
        with filename.open('rb') as stream:
            stream.seek(start)
            payload = stream.read(length)
        if len(payload) != length:
            raise ValueError(f'Truncated VPK asset: {name} in {filename}')
        return preload + payload


def _gameinfo_paths(text):
    """Return ordered SearchPaths pairs, retaining repeated KeyValues keys."""
    tokens = re.findall(r'//[^\n]*|/\*[\s\S]*?\*/|"(?:\\["\\]|[^"\\]|\\.)*"|[{}]|[^\s{}"]+', text.lstrip('\ufeff'))
    tokens = [t for t in tokens if not t.startswith(('//', '/*'))]
    index = 0

    def block(nested=False):
        nonlocal index
        result = []
        while index < len(tokens):
            key = tokens[index]; index += 1
            if key == '}':
                if not nested:
                    raise ValueError('Unexpected gameinfo closing brace')
                return result
            if key == '{' or index >= len(tokens):
                raise ValueError('Invalid gameinfo KeyValues')
            value = tokens[index]; index += 1
            if value == '{':
                value = block(True)
            elif value == '}':
                raise ValueError('Missing gameinfo value')
            else:
                value = value[1:-1] if value.startswith('"') else value
            key = key[1:-1] if key.startswith('"') else key
            # Windows/PC conditions can occur after a search-path value.
            condition = None
            if index < len(tokens) and tokens[index].startswith('[') and tokens[index].endswith(']'):
                condition = tokens[index].casefold(); index += 1
            if condition in (None, '[$win32]', '[$pc]', '[!$x360]', '[!$ps3]'):
                result.append((key.casefold(), value))
        if nested:
            raise ValueError('Unclosed gameinfo block')
        return result

    def child(pairs, name):
        return next((value for key, value in pairs if key == name and isinstance(value, list)), [])

    return child(child(child(block(), 'gameinfo'), 'filesystem'), 'searchpaths')


def game_directory(directory):
    """Normalize an installation, mod, maps or materials folder to a game root."""
    if not directory:
        raise ValueError('Choose a Source game directory')
    path = Path(directory).expanduser().resolve()
    if not path.is_dir():
        raise ValueError(f'Game/materials directory not found: {directory}')
    if (path.name.casefold() == 'materials' or
            (path.name.casefold() == 'maps' and (path.parent / 'gameinfo.txt').is_file())):
        return path.parent
    if (path / 'gameinfo.txt').is_file():
        return path
    for candidate in ('game/usermod', 'usermod', 'tf', 'garrysmod', 'portal2', 'hl2', 'bms', 'csgo'):
        if (path / candidate / 'gameinfo.txt').is_file():
            return path / candidate
    return path


def _resolve_file(root, name):
    path = root.joinpath(*name.split('/'))
    if path.is_file():
        return path
    # Source paths are case-insensitive, including on case-sensitive systems.
    path = root
    for part in name.split('/'):
        if not path.is_dir():
            return None
        try:
            path = next((item for item in path.iterdir() if item.name.casefold() == part.casefold()), None)
        except OSError:
            return None
        if path is None:
            return None
    return path if path.is_file() else None


def _vpk_path(path):
    if path.suffix.casefold() != '.vpk':
        return None
    if not path.stem.casefold().endswith('_dir'):
        directory = path.with_name(path.stem + '_dir.vpk')
        if directory.is_file():
            return directory
    return path if path.is_file() else None


class GameMount:
    def __init__(self, directory):
        self.game = game_directory(directory)
        self.mounts = []
        self._seen = set()
        self._missing = set()
        info = self.game / 'gameinfo.txt'
        # Portal 2's newest DLC gameinfo lists the DLCs and base game in
        # priority order. The base gameinfo alone does not include its DLCs.
        if self.game.name.casefold() == 'portal2' and info.is_file():
            dlcs = []
            for sibling in self.game.parent.iterdir():
                match = re.fullmatch(r'portal2_dlc(\d+)', sibling.name, re.I)
                if match and (sibling / 'gameinfo.txt').is_file():
                    dlcs.append((int(match.group(1)), sibling / 'gameinfo.txt'))
            if dlcs:
                info = max(dlcs, key=lambda item: item[0])[1]
        if info.is_file():
            raw = info.read_bytes()
            try:
                text = raw.decode('utf-8-sig')
            except UnicodeDecodeError:
                text = raw.decode('cp1252', errors='replace')
            for kind, value in _gameinfo_paths(text):
                if not isinstance(value, str) or not set(kind.split('+')) & {'game', 'mod', 'platform', 'vpk'}:
                    continue
                self._add_search_path(value, info.parent)
        else:
            self._add_directory(self.game)
        # Some minimal gameinfo files omit their own loose directory.
        if not self.mounts:
            self._add_directory(self.game)

    def _add(self, path, archive=False):
        path = Path(path).resolve()
        key = str(path).casefold()
        if key not in self._seen:
            self._seen.add(key)
            self.mounts.append(VPK(path) if archive else path)

    def _add_directory(self, path):
        if not path.is_dir():
            return
        self._add(path)
        for archive in sorted(path.glob('*_dir.vpk'), key=lambda p: p.name.casefold()):
            self._add(archive, True)

    def _add_search_path(self, value, game=None):
        game = game or self.game
        value = value.replace('\\', '/')
        if value.casefold().startswith('|gameinfo_path|'):
            path = game / value[len('|gameinfo_path|'):].lstrip('/')
        elif value.casefold().startswith('|all_source_engine_paths|'):
            path = game.parent / value[len('|all_source_engine_paths|'):].lstrip('/')
        else:
            path = game.parent / value
        if path.name == '*':
            if path.parent.is_dir():
                for item in sorted(path.parent.iterdir(), key=lambda p: p.name.casefold()):
                    if item.is_dir():
                        self._add_directory(item)
                    elif item.suffix.casefold() == '.vpk' and not re.search(r'_\d{3}\.vpk$', item.name, re.I):
                        archive = _vpk_path(item)
                        if archive:
                            self._add(archive, True)
        elif path.suffix.casefold() == '.vpk':
            archive = _vpk_path(path)
            if archive:
                self._add(archive, True)
        else:
            self._add_directory(path)

    def find(self, name):
        name = _virtual_path(name)
        key = name.casefold()
        if key in self._missing:
            return None
        for mount in self.mounts:
            if isinstance(mount, VPK):
                data = mount.read(name)
                if data is not None:
                    return SourceAsset(f'game://{self.game}/{name}', data)
            else:
                path = _resolve_file(mount, name)
                if path:
                    if path.stat().st_size > _MAX_ASSET_BYTES:
                        raise ValueError(f'Game asset is too large: {name}')
                    source = (str(path.resolve()) if mount == self.game else
                              f'game://{self.game}/{name}')
                    return SourceAsset(source, path.read_bytes(), path)
        self._missing.add(key)
        return None

    def maps(self):
        found = {}
        for mount in self.mounts:
            if isinstance(mount, VPK):
                names = (name for name in mount.names()
                         if name.casefold().startswith('maps/') and name.casefold().endswith('.bsp'))
                for name in names:
                    found.setdefault(name.casefold(), MapEntry(name, str(mount.path), True))
            else:
                maps = mount / 'maps'
                if maps.is_dir():
                    for path in maps.rglob('*'):
                        if path.is_file() and path.suffix.casefold() == '.bsp':
                            name = path.relative_to(mount).as_posix()
                            found.setdefault(name.casefold(), MapEntry(name, str(path), False))
        return sorted(found.values(), key=lambda item: item.path.casefold())


class GameAssets:
    """Search map pak first, then the game's ordered mounts."""
    def __init__(self, document, mount):
        self.document, self.mount = document, mount
        self.zip, self.zip_names = None, {}
        pak = document.lump_bytes(40) if document is not None else b''
        if pak:
            try:
                self.zip = zipfile.ZipFile(io.BytesIO(pak))
                self.zip_names = {entry.filename.replace('\\', '/').casefold(): entry
                                  for entry in self.zip.infolist() if not entry.is_dir()}
            except (zipfile.BadZipFile, OSError):
                self.zip = None

    def embedded(self, name):
        name = _virtual_path(name)
        entry = self.zip_names.get(name.casefold())
        if entry is not None:
            if entry.file_size > _MAX_ASSET_BYTES:
                raise ValueError(f'BSP asset is too large: {name}')
            return SourceAsset(f'bsp://{self.document.source_sha256}/{name}', self.zip.read(entry))
        return None

    def find(self, name):
        name = _virtual_path(name)
        asset = self.embedded(name)
        if asset is not None:
            return asset
        return self.mount.find(name) if self.mount is not None else None

    def close(self):
        if self.zip:
            self.zip.close()
