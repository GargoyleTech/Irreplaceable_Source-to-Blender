"""Source SDK 2013 BSP 20/21 lump I/O, LZMA compression, and lightmap patching."""

from dataclasses import dataclass
import hashlib
import lzma
import math
import os
from pathlib import Path
import struct
import tempfile

from ..lightmaps.lightmap_data import (LIGHTMAP_ROLES, build_lightmap_layout, median_rgbexp32,
                            patch_lightmap_blocks)


HEADER_LUMPS = 64
HEADER_SIZE = 8 + 16 * HEADER_LUMPS + 4
LUMP_TEXINFO = 6
LUMP_FACES = 7
LUMP_LIGHTING = 8
LUMP_GAME_LUMP = 35
LUMP_PAKFILE = 40
LUMP_LIGHTING_HDR = 53
LUMP_FACES_HDR = 58
SUPPORTED_BSP_VERSIONS = (20, 21)
# Source SDK 2013 PC limits from public/bspfile.h.
MAX_BRUSH_LIGHTMAP_DIM = 35
MAX_MAP_TEXINFO = 12288
MAX_MAP_LIGHTING = 0x1000000
MAX_DECOMPRESSED_LUMP = 512 * 1024 * 1024
_FACE = struct.Struct("<HBBihhhh4Bif2i2iiHHI")
_TEXINFO = struct.Struct("<16fii")


def decompress_lump(raw, uncompressed_size):
    """Decode Source's 17-byte LZMA wrapper, rejecting inconsistent headers."""
    if not uncompressed_size:
        return bytes(raw)
    if not 0 < uncompressed_size <= MAX_DECOMPRESSED_LUMP:
        raise ValueError("Unsupported decompressed lump size")
    if len(raw) < 17 or raw[:4] != b"LZMA":
        raise ValueError("Compressed lump is missing its Source LZMA header")
    actual_size, compressed_size = struct.unpack_from("<II", raw, 4)
    if actual_size != uncompressed_size:
        raise ValueError("LZMA actual size disagrees with BSP lump header")
    if compressed_size != len(raw) - 17:
        raise ValueError("LZMA compressed size disagrees with lump length")
    # Python-encoded streams have an end marker; try raw decode before LZMA-alone.
    try:
        decoder = lzma.LZMADecompressor(
            format=lzma.FORMAT_RAW,
            filters=[lzma._decode_filter_properties(lzma.FILTER_LZMA1, raw[12:17])])
        result = decoder.decompress(raw[17:], max_length=actual_size + 1)
        if decoder.eof:
            if len(result) != actual_size or decoder.unused_data:
                raise ValueError("Truncated, oversized or trailing-data Source LZMA payload")
            return result
    except lzma.LZMAError:
        pass
    # Valve's encoder omits the end marker; supply actual_size via LZMA-alone header.
    stream = raw[12:17] + struct.pack("<Q", actual_size) + raw[17:]
    try:
        decoder = lzma.LZMADecompressor(format=lzma.FORMAT_ALONE)
        result = decoder.decompress(stream, max_length=actual_size + 1)
    except lzma.LZMAError as exc:
        raise ValueError(f"Invalid Source LZMA payload: {exc}") from exc
    if len(result) != actual_size or not decoder.eof or decoder.unused_data:
        raise ValueError("Truncated, oversized or trailing-data Source LZMA payload")
    return result


def compress_lump(payload):
    """Encode a Source LZMA wrapper; the BSP header stores len(payload)."""
    if not payload or len(payload) > MAX_DECOMPRESSED_LUMP:
        raise ValueError("Unsupported lighting payload size")
    stream = lzma.compress(bytes(payload), format=lzma.FORMAT_ALONE)
    compressed = stream[13:]
    return (b"LZMA" + struct.pack("<II", len(payload), len(compressed))
            + stream[:5] + compressed)


def read_headers(data):
    if len(data) < HEADER_SIZE or data[:4] != b"VBSP":
        raise ValueError("Not a complete little-endian Source BSP header")
    version = struct.unpack_from("<i", data, 4)[0]
    if version not in SUPPORTED_BSP_VERSIONS:
        raise ValueError(f"BSP version {version} is unsupported; expected standard Source BSP 20 or 21")
    lumps = []
    occupied = []
    for index in range(HEADER_LUMPS):
        offset, length, lump_version, fourcc = struct.unpack_from(
            "<iii4s", data, 8 + index * 16
        )
        if offset < 0 or length < 0 or lump_version < 0:
            raise ValueError(f"Lump {index} has a negative header value")
        if length:
            if offset < HEADER_SIZE or offset + length > len(data):
                raise ValueError(f"Lump {index} falls outside the BSP payload")
            occupied.append((offset, offset + length, index))
        elif fourcc != b"\0" * 4:
            raise ValueError(f"Empty lump {index} declares compression")
        lumps.append({"ofs": offset, "length": length, "version": lump_version,
                      "fourcc": fourcc})
    occupied.sort()
    for previous, current in zip(occupied, occupied[1:]):
        if current[0] < previous[1]:
            raise ValueError(f"Overlapping BSP lumps {previous[2]} and {current[2]}")
    return version, tuple(lumps)


def lump_bytes(data, lumps, index):
    header = lumps[index]
    raw = data[header["ofs"]:header["ofs"] + header["length"]]
    return decompress_lump(raw, struct.unpack("<I", header["fourcc"])[0])


def read_lump(path, index):
    """Read one lump without requiring the BSP to contain a lightmap pair."""
    data = Path(path).read_bytes()
    _, lumps = read_headers(data)
    return lump_bytes(data, lumps, index)


def _select_mode(lumps, requested):
    requested = requested.upper()
    if requested not in ("AUTO", "LDR", "HDR"):
        raise ValueError("Lighting mode must be AUTO, LDR or HDR")
    # Geometry-only FACES is valid on HDR-only maps. LIGHTING requires its
    # matching face table; never substitute the LDR table for missing HDR faces.
    available = {}
    for mode, face_index, light_index in (
        ("LDR", LUMP_FACES, LUMP_LIGHTING),
        ("HDR", LUMP_FACES_HDR, LUMP_LIGHTING_HDR),
    ):
        has_faces = bool(lumps[face_index]["length"])
        has_light = bool(lumps[light_index]["length"])
        if has_light and not has_faces and requested in ("AUTO", mode):
            raise ValueError(f"{mode} LIGHTING exists without matching {mode} FACES")
        available[mode] = has_faces and has_light
    mode = ("HDR" if available["HDR"] else "LDR") if requested == "AUTO" else requested
    if not available[mode]:
        raise ValueError(f"No complete {mode} FACES/LIGHTING pair is available")
    return mode


def _parse_texinfos(blob):
    if len(blob) % _TEXINFO.size:
        raise ValueError("TEXINFO length is not a multiple of 72")
    records = []
    for values in _TEXINFO.iter_unpack(blob):
        if not all(math.isfinite(value) for value in values[:16]):
            raise ValueError("TEXINFO contains non-finite texture axes")
        records.append({
            "texU": values[0:4], "texV": values[4:8],
            "lmU": values[8:12], "lmV": values[12:16],
            "flags": values[16], "texdataidx": values[17],
        })
    return records


def _parse_faces(blob, texinfos):
    if len(blob) % _FACE.size:
        raise ValueError("FACES length is not a multiple of 56")
    faces = []
    for index, fields in enumerate(_FACE.iter_unpack(blob)):
        (plane, side, on_node, firstedge, numedges, texinfo, dispinfo, fog,
         style0, style1, style2, style3, lightofs, area, min_s, min_t,
         size_s, size_t, orig_face, num_prims, first_prim, smoothing) = fields
        if texinfo < -1 or texinfo >= len(texinfos):
            raise ValueError(f"Face {index} has invalid TEXINFO index {texinfo}")
        if lightofs >= 0 and texinfo < 0:
            raise ValueError(f"Lightmapped face {index} has no TEXINFO")
        if side not in (0, 1) or not math.isfinite(area):
            raise ValueError(f"Face {index} has invalid plane-side or area data")
        faces.append({
            "index": index, "planenum": plane, "side": side, "on_node": on_node,
            "firstedge": firstedge, "numedges": numedges, "texinfo": texinfo,
            "dispinfo": dispinfo, "surface_fog_volume": fog,
            "styles": (style0, style1, style2, style3), "lightofs": lightofs,
            "area": area, "lm_mins": (min_s, min_t), "lm_size": (size_s, size_t),
            "orig_face": orig_face, "num_prims": num_prims, "first_prim": first_prim,
            "smoothing_groups": smoothing,
            "flags": texinfos[texinfo]["flags"] if texinfo >= 0 else 0,
        })
    return faces


@dataclass(frozen=True)
class BspLightmapDocument:
    data: bytes
    path: str
    version: int
    lumps: tuple
    mode: str
    face_lump_index: int
    lighting_lump_index: int
    faces: list
    texinfos: list
    lighting: bytes
    layout: dict
    source_sha256: str

    def lump_bytes(self, index):
        return lump_bytes(self.data, self.lumps, index)


def parse_document(data, path="", lighting_mode="AUTO"):
    """Validate bytes and selected lightmap layout, retaining an exact snapshot."""
    data = bytes(data)
    version, lumps = read_headers(data)
    mode = _select_mode(lumps, lighting_mode)
    face_index, light_index = ((LUMP_FACES, LUMP_LIGHTING) if mode == "LDR"
                               else (LUMP_FACES_HDR, LUMP_LIGHTING_HDR))
    for index, expected in ((face_index, 1), (light_index, 1), (LUMP_TEXINFO, 0)):
        if lumps[index]["version"] != expected:
            raise ValueError(f"Lump {index} version {lumps[index]['version']} is unsupported; expected {expected}")
    texinfos = _parse_texinfos(lump_bytes(data, lumps, LUMP_TEXINFO))
    faces = _parse_faces(lump_bytes(data, lumps, face_index), texinfos)
    lighting = lump_bytes(data, lumps, light_index)
    layout = build_lightmap_layout(faces, texinfos, len(lighting))
    return BspLightmapDocument(
        data, os.fspath(path), version, lumps, mode, face_index, light_index,
        faces, texinfos, lighting, layout, hashlib.sha256(data).hexdigest(),
    )


def read_document(path, lighting_mode="AUTO"):
    path = os.path.abspath(os.fspath(path))
    return parse_document(Path(path).read_bytes(), path=path, lighting_mode=lighting_mode)


@dataclass(frozen=True)
class BrushLightmapRemap:
    scale: float
    size: tuple
    mins: tuple
    axes: tuple


def brush_lightmap_remap(document, lightofs):
    """Double luxel density, uniformly reducing it when a brush reaches the cap."""
    group = document.layout[lightofs]
    if not group.is_static or len(group.face_indices) != 1:
        return None
    face = document.faces[group.face_indices[0]]
    if face["dispinfo"] >= 0 or face["flags"] & 0x0006:
        return None
    # dface stores the number of intervals; the sample count is one larger.
    old_size = face["lm_size"]
    longest = max(old_size)
    limit = MAX_BRUSH_LIGHTMAP_DIM - 1
    if longest == 0 or longest >= limit:
        return None
    numerator, denominator = (2, 1) if longest * 2 <= limit else (limit, longest)
    scale = numerator / denominator
    size = tuple((n * numerator + denominator - 1) // denominator + 1 for n in old_size)
    mins = tuple(round(value * scale) for value in face["lm_mins"])
    texinfo = document.texinfos[face["texinfo"]]
    axes = []
    for axis, old_min, new_min in zip((texinfo["lmU"], texinfo["lmV"]), face["lm_mins"], mins):
        axes.extend(value * scale for value in axis[:3])
        axes.append((axis[3] - old_min) * scale + new_min)
    return BrushLightmapRemap(scale, size, mins, tuple(axes))


def build_bsp_copy(document, new_lighting):
    """Return a validated BSP copy with only the selected lighting changed."""
    new_lighting = bytes(new_lighting)
    if len(new_lighting) != len(document.lighting):
        raise ValueError("Lightmap export must retain the original lighting lump size")
    if new_lighting == document.lighting:
        return document.data
    return _build_lump_copy(document, {document.lighting_lump_index: new_lighting})


def _replace_lump(data, lumps, index, payload):
    header = lumps[index]
    if header["fourcc"] == b"\0" * 4:
        encoded, uncompressed_size = payload, 0
    else:
        encoded, uncompressed_size = compress_lump(payload), len(payload)
    start = header["ofs"]
    end = start + header["length"]
    # Preserve existing alignment, including the SDK's sector-aligned pakfile.
    # Padding is newly zeroed, so none of the old lighting payload remains.
    pak = lumps[LUMP_PAKFILE]
    alignment = 2048 if pak["length"] and pak["ofs"] >= end and pak["ofs"] % 2048 == 0 else 4
    delta = -((header["length"] - len(encoded)) // alignment) * alignment
    padding = header["length"] + delta - len(encoded)
    result = bytearray(data[:start] + encoded + bytes(padding) + data[end:])

    for other, old in enumerate(lumps):
        if other == index:
            struct.pack_into("<iiiI", result, 8 + other * 16, start, len(encoded),
                             header["version"], uncompressed_size)
            continue
        offset = old["ofs"]
        if offset >= end:
            offset += delta
        elif not old["length"] and start < offset < end:
            offset = 0
        struct.pack_into("<i", result, 8 + other * 16, offset)

    if delta:
        game = lumps[LUMP_GAME_LUMP]
        if game["length"]:
            if game["fourcc"] != b"\0" * 4:
                raise ValueError("Cannot relocate a compressed game-lump directory")
            game_offset = game["ofs"] + (delta if game["ofs"] >= end else 0)
            if game["length"] < 4:
                raise ValueError("Truncated game-lump directory")
            count = struct.unpack_from("<i", result, game_offset)[0]
            if count < 0 or 4 + count * 16 > game["length"]:
                raise ValueError("Invalid game-lump directory size")
            for entry in range(count):
                pos = game_offset + 4 + entry * 16
                flags = struct.unpack_from("<H", result, pos + 4)[0]
                offset, length = struct.unpack_from("<ii", result, pos + 8)
                if offset < 0 or length < 0 or offset > len(data):
                    raise ValueError("Invalid game-lump data offset or length")
                stored_length = length
                if length and data[offset:offset + 4] == b"LZMA":
                    if offset + 17 > len(data):
                        raise ValueError("Truncated compressed game-lump header")
                    actual, compressed = struct.unpack_from("<II", data, offset + 4)
                    stored_length = 17 + compressed
                    if length not in (actual, stored_length):
                        raise ValueError("Invalid compressed game-lump length")
                elif length and flags & 1:
                    raise ValueError("Unsupported compressed game-lump data")
                if offset + stored_length > len(data):
                    raise ValueError("Game-lump data exceeds BSP bounds")
                if (start <= offset < end or
                        stored_length and offset < start < offset + stored_length):
                    raise ValueError("Game-lump data overlaps a replacement lump")
                if offset >= end:
                    struct.pack_into("<i", result, pos + 8, offset + delta)
    return bytes(result)


def _build_lump_copy(document, replacements):
    result, lumps = document.data, document.lumps
    for index, payload in replacements.items():
        result = _replace_lump(result, lumps, index, payload)
        _, lumps = read_headers(result)
    checked = parse_document(result, lighting_mode=document.mode)
    for index, payload in replacements.items():
        checked_payload = checked.lighting if index == checked.lighting_lump_index else checked.lump_bytes(index)
        if checked_payload != payload:
            raise ValueError(f"Export validation did not reproduce lump {index}")
    for other in range(HEADER_LUMPS):
        if other not in replacements and other != LUMP_GAME_LUMP:
            old = document.lumps[other]
            new = checked.lumps[other]
            if (new["length"], new["version"], new["fourcc"]) != (old["length"], old["version"], old["fourcc"]):
                raise ValueError(f"Export unexpectedly changed lump {other}'s metadata")
    return result


def build_pakfile_copy(document, replacements):
    """Replace existing embedded files, preserving other ZIP entries and lumps."""
    import copy
    import io
    import zipfile

    if not replacements:
        return document.data
    replacements = {name.replace('\\', '/').casefold(): bytes(data)
                    for name, data in replacements.items()}
    output = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(document.lump_bytes(LUMP_PAKFILE))) as source:
        names = [entry.filename.replace('\\', '/').casefold() for entry in source.infolist()]
        if any(names.count(name) != 1 for name in replacements):
            raise ValueError('Expected exactly one original pak entry per replacement')
        with zipfile.ZipFile(output, 'w') as target:
            target.comment = source.comment
            for entry, name in zip(source.infolist(), names):
                data = replacements.get(name)
                info = copy.copy(entry)
                if data is None:
                    data = source.read(entry)
                else:
                    # Source's runtime reads the HardwareTexels stream directly.
                    info.compress_type = zipfile.ZIP_STORED
                target.writestr(info, data)
    payload = output.getvalue()
    with zipfile.ZipFile(io.BytesIO(payload)) as archive:
        actual = {name.replace('\\', '/').casefold(): name for name in archive.namelist()}
        for name, data in replacements.items():
            if archive.read(actual[name]) != data:
                raise ValueError('Embedded file write validation failed')
    return _build_lump_copy(document, {LUMP_PAKFILE: payload})


def build_remapped_bsp_copy(document, replacements, remaps):
    """Repack the selected face/light table and append independent TEXINFO records."""
    original = patch_lightmap_blocks(document.lighting, document.layout, {
        key: payload for key, payload in replacements.items() if key[0] not in remaps
    })
    face_bytes = bytearray(document.lump_bytes(document.face_lump_index))
    texinfo_bytes = bytearray(document.lump_bytes(LUMP_TEXINFO))
    texinfo_indices = {
        bytes(texinfo_bytes[pos:pos + _TEXINFO.size]): pos // _TEXINFO.size
        for pos in range(0, len(texinfo_bytes), _TEXINFO.size)
    }
    lighting = bytearray()
    cursor = 0
    for offset, group in sorted(document.layout.items()):
        lighting.extend(original[cursor:group.allocation_start])
        new_offset = len(lighting) + 4 * len(group.styles)
        remap = remaps.get(offset)
        if remap is None:
            lighting.extend(original[group.allocation_start:group.sample_end])
        else:
            face = document.faces[group.face_indices[0]]
            texinfo_start = face["texinfo"] * _TEXINFO.size
            texinfo = bytes(texinfo_bytes[texinfo_start:texinfo_start + _TEXINFO.size])
            texinfo = texinfo[:32] + struct.pack("<8f", *remap.axes) + texinfo[64:]
            texinfo_index = texinfo_indices.get(texinfo)
            if texinfo_index is None:
                texinfo_index = len(texinfo_bytes) // _TEXINFO.size
                if texinfo_index >= MAX_MAP_TEXINFO:
                    raise ValueError("Resized lightmaps exceed the Source SDK TEXINFO limit")
                texinfo_indices[texinfo] = texinfo_index
                texinfo_bytes.extend(texinfo)
            face_start = face["index"] * _FACE.size
            struct.pack_into("<h", face_bytes, face_start + 10, texinfo_index)
            width, height = remap.size
            struct.pack_into("<4i", face_bytes, face_start + 28, *remap.mins, width - 1, height - 1)
            blocks = [replacements.get((offset, 0, role))
                      for role in LIGHTMAP_ROLES[:group.block_count]]
            if any(block is None or len(block) != width * height * 4 for block in blocks):
                raise ValueError(f"Resized face {face['index']} requires all of its lightmap passes")
            lighting.extend(median_rgbexp32(blocks[0], width, height))
            lighting.extend(b"".join(blocks))
        for face_index in group.face_indices:
            struct.pack_into("<i", face_bytes, face_index * _FACE.size + 20, new_offset)
        cursor = group.sample_end
    lighting.extend(original[cursor:])
    if len(lighting) > MAX_MAP_LIGHTING:
        raise ValueError("Resized lightmaps exceed the Source SDK lighting data limit")
    return _build_lump_copy(document, {
        LUMP_TEXINFO: bytes(texinfo_bytes),
        document.face_lump_index: bytes(face_bytes),
        document.lighting_lump_index: bytes(lighting),
    })


def write_bsp_copy(document, new_lighting, output_path=None, *, payload=None):
    """Atomically write a BSP copy, refusing stale source data and source aliases."""
    if not document.path:
        raise ValueError("A source file path is required when writing a BSP copy")
    source = Path(document.path).resolve()
    if hashlib.sha256(source.read_bytes()).hexdigest() != document.source_sha256:
        raise ValueError("Source BSP changed since import; reimport before exporting")
    destination = (Path(output_path) if output_path is not None
                   else source.parent / "lm" / source.name).resolve()
    if destination == source or (destination.exists() and os.path.samefile(source, destination)):
        raise ValueError("Refusing to overwrite the source BSP")
    if payload is None:
        payload = build_bsp_copy(document, new_lighting)
    return write_bsp_payload(payload, destination)


def write_bsp_payload(payload, output_path):
    """Atomically write an already-validated BSP to an explicit destination."""
    destination = Path(output_path).resolve()
    if destination.suffix.casefold() != '.bsp':
        raise ValueError('The output file must have a .bsp extension')
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary_path = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb", prefix=f".{destination.name}.", suffix=".tmp",
            dir=destination.parent, delete=False,
        ) as stream:
            temporary_path = Path(stream.name)
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        # Verify what reached disk before replacing any previous output copy.
        if temporary_path.read_bytes() != payload:
            raise OSError("Written BSP copy failed byte verification")
        os.replace(temporary_path, destination)
        temporary_path = None
    finally:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)
    return str(destination)

