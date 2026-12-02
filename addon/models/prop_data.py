"""Static-prop game-lump records, VHV v2 vertex lighting, and PPL parsing."""
from dataclasses import dataclass
from array import array
import io
import math
import struct
import zipfile


# PC shader reconstruction: (2 * encoded / 255)^2.2 (undoes VRAD's 0.5 overbright scale).
_VHV_LINEAR = tuple((value * (2.0 / 255.0)) ** 2.2 for value in range(256))


def decode_vhv_bgra(data):
    """Decode VHV BGRA8888 into linear RGBA ((2*rgb/255)^2.2; linear alpha)."""
    if len(data) % 4:
        raise ValueError('VHV colors must contain complete BGRA8888 vertices')
    result = array('f')
    for offset in range(0, len(data), 4):
        blue, green, red, alpha = data[offset:offset + 4]
        result.extend((_VHV_LINEAR[red], _VHV_LINEAR[green], _VHV_LINEAR[blue], alpha / 255.0))
    return result


@dataclass(frozen=True)
class StaticProp:
    index: int
    model: str
    origin: tuple
    angles: tuple
    skin: int
    flags: int
    lighting_origin: tuple
    leaves: tuple = ()
    lightmap_size: tuple = (0, 0)
    tint: tuple = (255, 255, 255, 255)
    extra_flags: int = 0
    scale: float = 1.0


def game_lump(document, identifiers, label):
    """Read one Source game lump, including TF2's compressed payloads."""
    blob = document.lump_bytes(35)
    if not blob:
        return None
    if len(blob) < 4:
        raise ValueError('Truncated game-lump directory')
    count = struct.unpack_from('<i', blob)[0]
    if count < 0 or 4 + count * 16 > len(blob):
        raise ValueError('Invalid game-lump directory size')
    entries = [struct.unpack_from('<4sHHii', blob, 4 + i * 16) for i in range(count)]
    entries = [entry for entry in entries if entry[0] in identifiers]
    if not entries:
        return None
    if len(entries) != 1:
        raise ValueError(f'Ambiguous {label} game lump')
    _, flags, version, offset, length = entries[0]
    if offset < 0 or length < 0 or offset + 4 > len(document.data):
        raise ValueError(f'{label} game lump exceeds BSP bounds')
    if document.data[offset:offset + 4] == b'LZMA':
        if offset + 17 > len(document.data):
            raise ValueError(f'Truncated {label} LZMA header')
        actual, compressed = struct.unpack_from('<II', document.data, offset + 4)
        # TF2 uses the expanded size here. Some older tools instead record the
        # stored size, as they do for ordinary lump headers.
        if length not in (actual, 17 + compressed) or offset + 17 + compressed > len(document.data):
            raise ValueError(f'Invalid compressed {label} game-lump size')
        raw = document.data[offset:offset + 17 + compressed]
        from ..bsp.bsp_lightmap_io import decompress_lump
        raw = decompress_lump(raw, actual)
    elif flags & 1:
        raise ValueError(f'Unsupported compressed {label} game lump')
    else:
        if offset + length > len(document.data):
            raise ValueError(f'{label} game lump exceeds BSP bounds')
        raw = document.data[offset:offset + length]
    return version, raw


def static_props(document, *, black_mesa=False, csgo=False):
    result = game_lump(document, (b'sprp', b'prps'), 'Static-prop')
    if result is None:
        return []
    version, raw = result
    return parse_static_props(raw, version, black_mesa=black_mesa, csgo=csgo)


def parse_static_props(raw, version, *, black_mesa=False, csgo=False):
    position = 0

    def read_count(stride):
        nonlocal position
        if position + 4 > len(raw):
            raise ValueError('Truncated static-prop table count')
        count = struct.unpack_from('<i', raw, position)[0]
        position += 4
        if count < 0 or position + count * stride > len(raw):
            raise ValueError('Static-prop table exceeds available data')
        start = position
        position += count * stride
        return count, start

    count, start = read_count(128)
    models = [raw[start + i * 128:start + (i + 1) * 128].split(b'\0', 1)[0].decode('ascii', 'replace')
              for i in range(count)]
    leaf_count, leaf_start = read_count(2)
    leaves = struct.unpack_from(f'<{leaf_count}H', raw, leaf_start) if leaf_count else ()
    count, _ = read_count(0)
    if not count:
        return []
    remaining = len(raw) - position
    if remaining % count:
        raise ValueError('Static-prop record size is not integral')
    stride = remaining // count
    # SFM/Source 2013. Other branch variants must be checked explicitly.
    expected = {4: 56, 5: 60, 6: 64, 8: 68, 9: 72, 10: 72}
    valid = ((stride == 80 and (black_mesa or csgo)) if version == 11 else
             (stride == 76) if version == 10 and csgo else
             stride in (68, 72) if version == 7 else stride == expected.get(version))
    if not valid:
        raise ValueError(f'Unsupported static-prop version/size {version}/{stride}')
    result = []
    for index in range(count):
        start = position + index * stride
        values = struct.unpack_from('<6f3HBBi2f3f', raw, start)
        origin, angles = values[:3], values[3:6]
        model_id, skin, prop_flags = values[6], values[11], values[10]
        if model_id >= len(models) or not all(math.isfinite(x) for x in values[:6]):
            raise ValueError(f'Invalid static-prop record {index}')
        lightmap_size = (0, 0)
        if (version == 10 and stride == 72) or (version == 11 and black_mesa) or (version == 7 and stride == 72):
            prop_flags = struct.unpack_from('<I', raw, start + 64)[0]
            lightmap_size = struct.unpack_from('<2H', raw, start + 68)
        tint = (struct.unpack_from('<4B', raw, start + (72 if black_mesa else 64))
                if version == 11 or (csgo and version in (9, 10)) else (255, 255, 255, 255))
        extra_flags = (struct.unpack_from('<I', raw, start + (76 if black_mesa else 72))[0]
                       if version == 11 or (csgo and version == 10 and stride == 76) else 0)
        scale = struct.unpack_from('<f', raw, start + 76)[0] if version == 11 and csgo else 1.0
        if not math.isfinite(scale) or scale <= 0:
            raise ValueError(f'Invalid static-prop scale in record {index}')
        first_leaf, prop_leaf_count = values[7:9]
        prop_leaves = (leaves[first_leaf:first_leaf + prop_leaf_count]
                       if first_leaf + prop_leaf_count <= len(leaves) else ())
        result.append(StaticProp(index, models[model_id], origin, angles, skin, prop_flags,
                                 values[14:17], prop_leaves, lightmap_size, tint, extra_flags, scale))
    return result


@dataclass(frozen=True)
class VhvMesh:
    lod: int
    vertex_count: int
    offset: int
    bgra: bytes


@dataclass(frozen=True)
class VhvLighting:
    checksum: int
    meshes: tuple
    vertex_size: int = 4


def parse_vhv(data):
    """Parse VHV v2 stream; caller must verify MDL checksum before binding colors."""
    if len(data) < 40:
        raise ValueError('Truncated VHV header')
    version, stored_checksum, flags, size, vertices, meshes = struct.unpack_from('<6I', data)
    if version != 2 or (flags, size) not in ((4, 4), (2, 12)):
        raise ValueError(f'Unsupported VHV version/format {version}/{flags}/{size}')
    table_end = 40 + meshes * 28
    if table_end > len(data):
        raise ValueError('VHV mesh table exceeds file bounds')
    result, ranges = [], []
    for mesh in range(meshes):
        lod, count, offset = struct.unpack_from('<3I', data, 40 + mesh * 28)
        length = count * size
        if length and (offset < table_end or offset % 4 or offset + length > len(data)):
            raise ValueError('VHV vertex range exceeds file bounds or overlaps header')
        if length:
            ranges.append((offset, offset + length))
        result.append(VhvMesh(lod, count, offset, data[offset:offset + length]))
    if sum(mesh.vertex_count for mesh in result) != vertices:
        raise ValueError('VHV vertex total disagrees with mesh records')
    ranges.sort()
    if any(right[0] < left[1] for left, right in zip(ranges, ranges[1:])):
        raise ValueError('Overlapping VHV vertex ranges')
    return VhvLighting(stored_checksum, tuple(result), size)


def match_vhv(lighting, topology):
    """Verify VHV strip-group/LOD counts against VTX topology and return LOD0 bytes per object."""
    if len(topology) != len(lighting.meshes):
        raise ValueError('VHV/VTX strip-group counts differ')
    result = {}
    for (object_index, lod, count), mesh in zip(topology, lighting.meshes):
        if (mesh.lod, mesh.vertex_count) != (lod, count):
            raise ValueError('VHV/VTX LOD or strip-group vertex counts differ')
        if lod == 0:
            result.setdefault(object_index, bytearray()).extend(mesh.bgra)
    return {key: bytes(value) for key, value in result.items()}


# Source ImageFormat identifiers. PPL is a HardwareTexels stream, not a VTF;
# its complete mip chain starts with the largest image (hardwaretexels.h).
PPL_FORMATS = {0: ('RGBA8888', 4, 0), 2: ('RGB888', 3, 0), 3: ('BGR888', 3, 0),
               12: ('BGRA8888', 4, 0), 16: ('BGRX8888', 4, 0),
               13: ('DXT1', 0, 8), 14: ('DXT3', 0, 16), 15: ('DXT5', 0, 16),
               20: ('DXT1_ONEBITALPHA', 0, 8)}


@dataclass(frozen=True)
class PplMesh:
    lod: int
    width: int
    height: int
    mips: tuple


@dataclass(frozen=True)
class PplLighting:
    checksum: int
    format: str
    meshes: tuple


def parse_ppl(data):
    """Read TF2 per-texel prop lighting, validating every mesh and mip range."""
    if len(data) < 32:
        raise ValueError('Truncated PPL header')
    version, checksum, format_id, count = struct.unpack_from('<4I', data)
    if version != 0 or format_id not in PPL_FORMATS:
        raise ValueError(f'Unsupported PPL version/format {version}/{format_id}')
    table_end = 32 + count * 32
    if table_end > len(data):
        raise ValueError('PPL mesh table exceeds file bounds')
    format_name, pixel_size, block_size = PPL_FORMATS[format_id]
    meshes, ranges = [], []
    for index in range(count):
        lod, offset, length, width, height = struct.unpack_from('<5I', data, 32 + index * 32)
        if not 0 <= lod < 8 or not 1 <= width <= 65535 or not 1 <= height <= 65535:
            raise ValueError('Invalid PPL LOD or lightmap dimensions')
        if offset < table_end or offset + length > len(data):
            raise ValueError('PPL texel range exceeds file bounds or overlaps header')
        sizes, w, h = [], width, height
        while True:
            sizes.append(max(1, (w + 3) // 4) * max(1, (h + 3) // 4) * block_size
                         if block_size else w * h * pixel_size)
            if w == h == 1:
                break
            w, h = max(1, w >> 1), max(1, h >> 1)
        if sum(sizes) != length:
            raise ValueError('PPL byte count does not match its complete mip chain')
        mips, cursor = [], offset
        for size in sizes:
            mips.append(data[cursor:cursor + size])
            cursor += size
        ranges.append((offset, offset + length))
        meshes.append(PplMesh(lod, width, height, tuple(mips)))
    ranges.sort()
    if any(right[0] < left[1] for left, right in zip(ranges, ranges[1:])):
        raise ValueError('Overlapping PPL texel ranges')
    return PplLighting(checksum, format_name, tuple(meshes))


def match_ppl(lighting, topology, checksum, lightmap_size=(0, 0)):
    """Match the SDK's body/model/LOD/mesh/strip-group order; return LOD0 groups."""
    if lighting.checksum != checksum & 0xffffffff:
        raise ValueError('PPL checksum does not match the installed MDL')
    if len(lighting.meshes) != len(topology):
        raise ValueError('PPL/VTX strip-group counts differ')
    result = {}
    for index, ((_, lod, _), mesh) in enumerate(zip(topology, lighting.meshes)):
        if mesh.lod != lod:
            raise ValueError('PPL/VTX strip-group LODs differ')
        if any(lightmap_size) and (mesh.width, mesh.height) != tuple(lightmap_size):
            raise ValueError('PPL dimensions differ from the static-prop record')
        if lod == 0:
            result[index] = mesh
    return result


def pak_lighting(document):
    payload = document.lump_bytes(40)
    if not payload:
        return None
    try:
        return zipfile.ZipFile(io.BytesIO(payload))
    except zipfile.BadZipFile as error:
        raise ValueError('BSP pak lump is not a readable ZIP archive') from error


def source_rotation(angles):
    """Source QAngle pitch/yaw/roll, equivalent to Rz(yaw) Ry(pitch) Rx(roll)."""
    pitch, yaw, roll = map(math.radians, angles)
    cp, sp, cy, sy, cr, sr = math.cos(pitch), math.sin(pitch), math.cos(yaw), math.sin(yaw), math.cos(roll), math.sin(roll)
    return ((cy*cp, cy*sp*sr-sy*cr, cy*sp*cr+sy*sr),
            (sy*cp, sy*sp*sr+cy*cr, sy*sp*cr-cy*sr),
            (-sp, cp*sr, cp*cr))
