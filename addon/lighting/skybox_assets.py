"""Resolve a Source sky's VMT/VTF files without extracting BSP or VPK assets."""
from pathlib import Path
import zipfile

from ..bsp.entity_data import entities_from_blob
from ..assets.texture_data import asset_path, material_reference, parse_keyvalues
from ..assets.game_mount import GameAssets, GameMount, SourceAsset


FACE_NAMES = ('rt', 'lf', 'bk', 'ft', 'up', 'dn')
MAX_SKY_ASSET_BYTES = 256 * 1024 * 1024


def sky_name(document):
    """Return the worldspawn sky name, including Source's default for sky faces."""
    for entity in entities_from_blob(document.lump_bytes(0)):
        if entity.get('classname', '').lower() == 'worldspawn':
            if 'skyname' in entity:
                return entity['skyname'].strip()
            return ('sky_day01_01' if any(face.get('flags', 0) & 0x6
                                         for face in getattr(document, 'faces', ())) else '')
    return ''


def _reference(reference, suffix):
    return material_reference(reference, suffix)


class MaterialAssets:
    """Resolve materials/textures across BSP pak, explicit loose folder, and game mounts."""
    def __init__(self, document, materials_dir, mount=None):
        self.document = document
        self.root = None
        self.game = None
        self.explicit_materials = False
        try:
            selected = Path(materials_dir).expanduser().resolve()
            if selected.is_dir():
                if selected.name.casefold() == 'materials':
                    self.root, self.game = selected, selected.parent
                    self.explicit_materials = True
                elif selected.name.casefold() == 'maps' and (selected.parent / 'gameinfo.txt').is_file():
                    self.game = selected.parent
                elif any((selected / game / 'gameinfo.txt').is_file() for game in ('tf', 'garrysmod', 'portal2', 'bms', 'csgo')):
                    self.game = next(selected / game for game in ('tf', 'garrysmod', 'portal2', 'bms', 'csgo')
                                     if (selected / game / 'gameinfo.txt').is_file())
                elif (selected / 'gameinfo.txt').is_file() or (selected / 'materials').is_dir():
                    self.game = selected
                else:
                    self.root, self.game = selected, selected.parent
                    self.explicit_materials = True
            if mount is None and self.game is not None:
                mount = GameMount(self.game)
        except (ValueError, OSError):
            pass
        self.assets = GameAssets(document, mount)
        self.cache = {}

    def close(self):
        self.assets.close()

    def find(self, reference, suffix, *, cache_data=True):
        name = _reference(reference, suffix)
        key = name.casefold()
        if key in self.cache:
            return self.cache[key]
        result = self.assets.embedded('materials/' + name)
        if result is None and self.explicit_materials and self.root is not None:
            try:
                path = asset_path(self.root, name, suffix)
                if path.stat().st_size > MAX_SKY_ASSET_BYTES:
                    raise ValueError(f'Material asset is too large: {name}')
                result = SourceAsset(str(path.resolve()), path.read_bytes(), path)
            except FileNotFoundError:
                pass
        if result is None:
            result = self.assets.mount.find('materials/' + name) if self.assets.mount else None
        if result is not None and len(result.data) > MAX_SKY_ASSET_BYTES:
            raise ValueError(f'Material asset is too large: {name}')
        # Brush imports can load hundreds of large VTFs. Keep their images in
        # Blender, not an additional copy of every source file until import ends.
        if cache_data or result is None:
            self.cache[key] = result
        return result

    def material(self, reference, visited=None):
        name = _reference(reference, '.vmt')
        visited = set() if visited is None else set(visited)
        if name.casefold() in visited or len(visited) >= 32:
            raise ValueError(f'Cyclic material include: {name}')
        visited.add(name.casefold())
        asset = self.find(name, '.vmt')
        if asset is None:
            raise FileNotFoundError(name)
        try:
            text = asset.data.decode('utf-8-sig')
        except UnicodeDecodeError:
            text = asset.data.decode('cp1252', errors='replace')
        shader, values = parse_keyvalues(text)
        if shader == 'patch':
            include = values.get('include')
            if not isinstance(include, str):
                raise ValueError(f'Patch material has no include: {name}')
            shader, original = self.material(include, visited)
            values = dict(values)
            merged = dict(original)
            for key, value in values.get('insert', {}).items():
                merged.setdefault(key, value)
            for key, value in values.get('replace', {}).items():
                # VBSP writes empty Proxies blocks into cubemap patches; the
                # SDK's scalar replacement leaves the included block intact.
                if key in merged and not (key == 'proxies' and isinstance(value, (list, dict))):
                    merged[key] = value
            values = merged
        return shader, values


# Preserve the sky-specific name for existing callers.
SkyAssets = MaterialAssets


def sky_faces(document, materials_dir, *, mount=None):
    """Read six VMTs and select each available HDR or LDR VTF."""
    name = sky_name(document)
    result = {'name': name, 'faces': {}, 'warnings': []}
    if not name:
        return result
    assets = SkyAssets(document, materials_dir, mount=mount)
    try:
        for side in FACE_NAMES:
            base = f'skybox/{name}{side}'
            candidates = ([f'skybox/{name}_hdr{side}', base]
                          if document.mode == 'HDR' and not name.lower().endswith('_hdr') else [base])
            found_material = False
            problem = None
            record = None
            for candidate in candidates:
                try:
                    shader, values = assets.material(candidate)
                except FileNotFoundError:
                    continue
                except (ValueError, OSError, KeyError, TypeError, AttributeError,
                        RuntimeError, zipfile.BadZipFile) as error:
                    problem = str(error)
                    continue
                found_material = True
                keys = (('$hdrcompressedtexture', '$hdrcompressedtexture0', '$hdrbasetexture', '$basetexture')
                        if document.mode == 'HDR' else
                        ('$basetexture', '$hdrcompressedtexture', '$hdrcompressedtexture0', '$hdrbasetexture'))
                for key in keys:
                    refs = ([values.get(f'$hdrcompressedtexture{i}') for i in range(3)]
                            if key == '$hdrcompressedtexture0' else [values.get(key)])
                    if not all(isinstance(ref, str) and ref for ref in refs):
                        continue
                    try:
                        textures = [assets.find(ref, '.vtf') for ref in refs]
                    except (ValueError, OSError, KeyError, TypeError, AttributeError,
                            RuntimeError, zipfile.BadZipFile) as error:
                        problem = str(error)
                        continue
                    if all(textures):
                        record = {'shader': shader, 'values': values, 'texture': textures[0],
                                  'textures': textures, 'parameter': key}
                        break
                if record is not None:
                    break
            if record is None:
                if problem:
                    result['warnings'].append(f'{side}: {problem}')
                elif found_material:
                    result['warnings'].append(f'{side}: no available texture in {base}.vmt')
                else:
                    result['warnings'].append(f'{side}: sky material {base}.vmt not found')
                continue
            result['faces'][side] = record
    finally:
        assets.close()
    return result
