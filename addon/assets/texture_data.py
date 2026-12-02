"""Small VMT reader and lossless DDS wrapping, independent of Blender."""
from pathlib import Path
import math
import re
import struct


from .game_mount import game_directory


def materials_directory(directory):
    path = game_directory(directory)
    materials = path / 'materials'
    # A mounted game can keep every material in VPKs.
    return materials if (path / 'gameinfo.txt').is_file() or materials.is_dir() else path


def material_reference(reference, suffix):
    """Normalize a Source material path without allowing it to escape the root."""
    reference = str(reference).strip().replace('\\', '/')
    if reference.startswith('//'):
        raise ValueError(f'Invalid material asset path: {reference}')
    # Empty MDL material search paths can produce /models/... references.
    # This slash names Source's virtual materials root, not a filesystem root.
    reference = reference.removeprefix('/')
    if reference.lower().startswith('materials/'):
        reference = reference[10:]
    parts = []
    for part in reference.split('/'):
        if ':' in part:
            raise ValueError(f'Invalid material asset path: {reference}')
        if part in ('', '.'):
            continue
        if part == '..':
            if not parts:
                raise ValueError(f'Invalid material asset path: {reference}')
            parts.pop()
        else:
            parts.append(part)
    if not parts:
        raise ValueError(f'Invalid material asset path: {reference}')
    normalized = '/'.join(parts)
    return normalized if normalized.lower().endswith(suffix) else normalized + suffix


def asset_path(root, reference, suffix):
    relative = Path(*material_reference(reference, suffix).split('/'))
    path = Path(root) / relative
    if path.is_file():
        return path
    # Resolve case-insensitively on non-Windows filesystems too.
    path = Path(root)
    for part in relative.parts:
        if not path.is_dir():
            raise FileNotFoundError(relative.as_posix())
        match = next((p for p in path.iterdir() if p.name.lower() == part.lower()), None)
        if match is None:
            raise FileNotFoundError(relative.as_posix())
        path = match
    return path


def parse_keyvalues(text):
    """Read nested KeyValues without mistaking comments/proxies for root values."""
    token_re = re.compile(r'\s+|//[^\n]*|/\*[\s\S]*?\*/|"((?:\\["\\]|[^"\\]|\\.)*)"|([{}])|([^\s{}"]+)')
    tokens = []
    for match in token_re.finditer(text.lstrip('\ufeff')):
        raw = match.group(0)
        if raw.isspace() or raw.startswith(('//', '/*')):
            continue
        if match.group(1) is not None:
            tokens.append(re.sub(r'\\(["\\])', r'\1', match.group(1)))
        else:
            tokens.append(match.group(2) or match.group(3))
    index = 0

    def block(nested, ordered=False):
        nonlocal index
        # Proxy names are not unique keys: two TextureScroll blocks can drive
        # different textures. Keep their order (also through JSON/save/reload).
        result = [] if ordered else {}
        while index < len(tokens):
            key = tokens[index]; index += 1
            if key == '}':
                if not nested:
                    raise ValueError('Unexpected closing VMT brace')
                return result
            if key == '{' or index >= len(tokens):
                raise ValueError('Missing VMT key/value')
            value = tokens[index]; index += 1
            if value == '{':
                value = block(True, key.lower() == 'proxies')
            elif value == '}':
                raise ValueError('Missing VMT value')
            # Optional per-value condition: keep the ordinary value only for
            # Windows/PC, the supported target. Other shader fallback blocks stay nested.
            condition = None
            if index < len(tokens) and tokens[index].startswith('[') and tokens[index].endswith(']'):
                condition = tokens[index].lower(); index += 1
            if condition in (None, '[$win32]', '[$pc]', '[!$x360]', '[!$ps3]'):
                if ordered:
                    result.append((key.lower(), value))
                else:
                    result[key.lower()] = value
        if nested:
            raise ValueError('Unclosed VMT block')
        return result
    result = block(False)
    if len(result) != 1 or not isinstance(next(iter(result.values())), dict):
        raise ValueError('Expected one VMT shader block')
    return next(iter(result.items()))


def read_vmt(path, materials_root, visited=None):
    """Resolve a basic VMT and patch include/insert/replace at root level."""
    path = Path(path).resolve()
    visited = set() if visited is None else set(visited)
    if path in visited or len(visited) >= 32:
        raise ValueError(f'Cyclic or excessively nested VMT include: {path}')
    visited.add(path)
    raw = path.read_bytes()
    try:
        text = raw.decode('utf-8-sig')
    except UnicodeDecodeError:
        text = raw.decode('cp1252', errors='replace')
    shader, values = parse_keyvalues(text)
    if shader != 'patch':
        return shader, values
    include = values.get('include')
    if not isinstance(include, str):
        raise ValueError(f'Patch VMT has no include: {path}')
    shader, original = read_vmt(asset_path(materials_root, include, '.vmt'), materials_root, visited)
    original = dict(original)
    for key, value in values.get('insert', {}).items():
        original.setdefault(key, value)
    for key, value in values.get('replace', {}).items():
        if key in original and not (key == 'proxies' and isinstance(value, (list, dict))):
            original[key] = value
    return shader, original


# Common Source storage formats with an exact legacy DDS representation.
# DDS specification: learn.microsoft.com/windows/win32/direct3ddds/dds-header
_BLOCK_FORMATS = {'DXT1': (b'DXT1', 8), 'DXT1_ONEBITALPHA': (b'DXT1', 8),
                  'DXT3': (b'DXT3', 16), 'DXT5': (b'DXT5', 16),
                  'ATI1N': (b'ATI1', 8), 'ATI2N': (b'ATI2', 16)}
_RGB_FORMATS = {'RGBA8888': (32, 0xff, 0xff00, 0xff0000, 0xff000000),
                'BGRA8888': (32, 0xff0000, 0xff00, 0xff, 0xff000000),
                'BGRX8888': (32, 0xff0000, 0xff00, 0xff, 0),
                'RGB888': (24, 0xff, 0xff00, 0xff0000, 0),
                'BGR888': (24, 0xff0000, 0xff00, 0xff, 0)}
FLOAT_VTF_FORMATS = {'RGBA16161616': ('<u2', 4), 'RGBA16161616F': ('<f2', 4), 'R32F': ('<f4', 1),
                     'RGB32323232F': ('<f4', 3), 'RGBA32323232F': ('<f4', 4)}


def _stored_vtf_faces(data, format_name, face_count):
    """Extract frame 0 of each face from a VTF 7.0-7.5 image (smallest mip first on disk)."""
    if len(data) < 64 or data[:4] != b'VTF\0':
        raise ValueError('Not a complete VTF header')
    major, minor, header_size = struct.unpack_from('<3I', data, 4)
    if major != 7 or minor > 5 or not 64 <= header_size <= len(data):
        raise ValueError('Unsupported VTF header version or size')
    if minor >= 2 and header_size < 65:
        raise ValueError('Truncated VTF depth field')
    width, height, flags, frames = struct.unpack_from('<HHIH', data, 16)
    mip_count = data[56]
    depth = struct.unpack_from('<H', data, 63)[0] if minor >= 2 else 1
    is_cubemap = bool(flags & 0x4000)
    if (not width or not height or not frames or not mip_count or depth != 1 or
            (is_cubemap and (face_count not in (6, 7) or width != height)) or
            (not is_cubemap and face_count != 1)):
        raise ValueError('Unsupported VTF dimensions or face count')
    if mip_count > int(math.log2(max(width, height))) + 1:
        raise ValueError('Invalid VTF mip count')
    if format_name in _BLOCK_FORMATS:
        block = _BLOCK_FORMATS[format_name][1]
        sizes = [max(1, (max(1, width >> mip) + 3) // 4) *
                 max(1, (max(1, height >> mip) + 3) // 4) * block for mip in range(mip_count)]
    elif format_name in _RGB_FORMATS or format_name in FLOAT_VTF_FORMATS:
        if format_name in _RGB_FORMATS:
            size = _RGB_FORMATS[format_name][0] // 8
        else:
            dtype, channels = FLOAT_VTF_FORMATS[format_name]
            size = int(dtype[-1]) * channels
        sizes = [max(1, width >> mip) * max(1, height >> mip) * size for mip in range(mip_count)]
    else:
        raise ValueError(f'No verified lossless DDS mapping for {format_name}')
    offset = header_size
    limit = len(data)
    if minor >= 3:
        if header_size < 80:
            raise ValueError('Truncated VTF resource header')
        count = struct.unpack_from('<I', data, 68)[0]
        if 80 + count * 8 > header_size:
            raise ValueError('VTF resource directory exceeds header size')
        resources = []
        offsets = []
        for i in range(count):
            start = 80 + i * 8
            tag, resource_flags, value = data[start:start+3], data[start+3], struct.unpack_from('<I', data, start+4)[0]
            if not resource_flags & 2:
                offsets.append(value)
            if tag == b'\x30\0\0':
                if resource_flags & 2:
                    raise ValueError('VTF image resource cannot be inline')
                resources.append(value)
        if len(resources) != 1:
            raise ValueError('Expected one high-resolution VTF image resource')
        offset = resources[0]
        limit = min((value for value in offsets if value > offset), default=len(data))
    else:
        thumbnail_format = struct.unpack_from('<i', data, 57)[0]
        thumb_w, thumb_h = data[61], data[62]
        if thumb_w and thumb_h:
            if thumbnail_format != 13:  # IMAGE_FORMAT_DXT1
                raise ValueError('Unsupported legacy VTF thumbnail layout')
            offset += max(1, (thumb_w+3)//4) * max(1, (thumb_h+3)//4) * 8
    if offset < header_size or offset + sum(sizes) * frames * face_count > limit:
        raise ValueError('VTF image mip allocation exceeds its resource bounds')
    faces = [[None] * mip_count for _ in range(face_count)]
    for mip in range(mip_count - 1, -1, -1):
        for face in range(face_count):
            start = offset + face * sizes[mip]
            faces[face][mip] = data[start:start + sizes[mip]]
        offset += sizes[mip] * frames * face_count
    return width, height, faces


def stored_vtf_mips(data, format_name):
    """Return largest-first mips for frame 0 of an ordinary 2D VTF."""
    width, height, faces = _stored_vtf_faces(data, format_name, 1)
    return width, height, faces[0]


def stored_vtf_cubemap_mips(data, format_name, face_count):
    """Return largest-first mips for each face of frame 0 of a cubemap."""
    if face_count not in (6, 7):
        raise ValueError('A Source cubemap must have six or seven faces')
    return _stored_vtf_faces(data, format_name, face_count)


def wrap_dds(width, height, format_name, mip_data):
    """Wrap original 2D VTF mip bytes, largest first, with no recompression."""
    if width <= 0 or height <= 0 or not mip_data:
        raise ValueError('DDS requires positive dimensions and at least one mip')
    if len(mip_data) > int(math.log2(max(width, height))) + 1:
        raise ValueError('Too many DDS mip levels')
    header = bytearray(128)
    header[:4] = b'DDS '
    flags = 0x1007 | (0x20000 if len(mip_data) > 1 else 0)
    caps = 0x1000 | (0x400008 if len(mip_data) > 1 else 0)
    if format_name in _BLOCK_FORMATS:
        fourcc, block_size = _BLOCK_FORMATS[format_name]
        sizes = [max(1, (max(1, width >> mip) + 3) // 4) *
                 max(1, (max(1, height >> mip) + 3) // 4) * block_size
                 for mip in range(len(mip_data))]
        pitch = sizes[0]
        flags |= 0x80000
        struct.pack_into('<II4s5I', header, 76, 32, 4, fourcc, 0, 0, 0, 0, 0)
    elif format_name in _RGB_FORMATS:
        bits, red, green, blue, alpha = _RGB_FORMATS[format_name]
        sizes = [max(1, width >> mip) * max(1, height >> mip) * (bits // 8)
                 for mip in range(len(mip_data))]
        pitch = width * bits // 8
        flags |= 8
        struct.pack_into('<8I', header, 76, 32, 0x41 if alpha else 0x40, 0, bits, red, green, blue, alpha)
    else:
        raise ValueError(f'No verified lossless DDS mapping for {format_name}')
    for mip, (payload, expected) in enumerate(zip(mip_data, sizes)):
        if len(payload) != expected:
            raise ValueError(f'Mip {mip}: got {len(payload)} bytes, expected {expected}')
    struct.pack_into('<7I', header, 4, 124, flags, height, width, pitch, 0, len(mip_data))
    struct.pack_into('<I', header, 108, caps)
    return bytes(header) + b''.join(mip_data)
