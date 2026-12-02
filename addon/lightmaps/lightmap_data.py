"""Source SDK 2013 RGBExp32 lightmap codec, layout validation, and RNM math."""

from dataclasses import dataclass, replace
from array import array
from collections import deque
import hashlib
from itertools import islice
import math
import operator
import struct


SURF_BUMPLIGHT = 0x0800
LIGHTMAP_ROLES = ("base", "rnm0", "rnm1", "rnm2")
RNM_BASIS = (
    (0.81649661064147949, 0.0, 0.57735025882720947),
    (-0.40824821591377258, 0.70710676908493042, 0.57735025882720947),
    (-0.40824821591377258, -0.70710676908493042, 0.57735025882720947),
)


def _integer(value, label):
    try:
        return operator.index(value)
    except TypeError as error:
        raise ValueError(f"{label} must be an integer") from error


def _dimensions(width, height):
    width = _integer(width, "Lightmap width")
    height = _integer(height, "Lightmap height")
    if width <= 0 or height <= 0:
        raise ValueError("Lightmap dimensions must be positive")
    return width, height


def decode_rgbexp32_block(blob, offset, width, height):
    """Decode exactly one validated RGBExp32 block to a flat RGBA float list."""
    width, height = _dimensions(width, height)
    offset = _integer(offset, "Lightmap offset")
    length = width * height * 4
    if offset < 0 or offset % 4 or offset + length > len(blob):
        raise ValueError("RGBExp32 block is unaligned or outside the lighting data")
    pixels = []
    for red, green, blue, exponent in struct.iter_unpack("<BBBb", blob[offset:offset + length]):
        scale = math.ldexp(1.0 / 255.0, exponent)
        pixels.extend((red * scale, green * scale, blue * scale, 1.0))
    return pixels


def encode_rgbexp32(pixels, width, height):
    """Encode flat linear RGBA (mantissa / 255 * 2**exp) to RGBExp32 bytes without clipping."""
    width, height = _dimensions(width, height)
    pixels = list(pixels)
    if len(pixels) != width * height * 4:
        raise ValueError("RGBA pixel count does not match lightmap dimensions")
    output = bytearray(len(pixels))
    max_value = math.ldexp(1.0, 127)
    for index in range(0, len(pixels), 4):
        rgba = tuple(float(value) for value in pixels[index:index + 4])
        if not all(math.isfinite(value) for value in rgba):
            raise ValueError(f"Non-finite lightmap value at pixel {index // 4}")
        rgb = rgba[:3]
        if min(rgb) < 0.0:
            raise ValueError(f"Negative lightmap value at pixel {index // 4}")
        peak = max(rgb)
        if peak > max_value:
            raise ValueError(f"RGBExp32 exponent overflow at pixel {index // 4}")
        if peak == 0.0:
            continue
        # frexp avoids log2 rounding just above powers of two.
        fraction, exponent = math.frexp(peak)
        if fraction == 0.5:
            exponent -= 1
        exponent = max(-128, exponent)
        scale = math.ldexp(255.0, -exponent)
        mantissas = tuple(min(255, round(value * scale)) for value in rgb)
        if not any(mantissas):
            continue
        output[index:index + 4] = bytes((*mantissas, exponent & 255))
    return bytes(output)


def active_styles(styles):
    """Read the four dface style bytes, stopping at Source's 255 sentinel."""
    styles = tuple(styles)
    if len(styles) != 4:
        raise ValueError("A Source dface must have exactly four style bytes")
    result = []
    ended = False
    for style in styles:
        style = _integer(style, "Light style")
        if not 0 <= style <= 255:
            raise ValueError("Light style must fit in one unsigned byte")
        if style == 255:
            ended = True
        if not ended:
            result.append(style)
    return tuple(result)


@dataclass(frozen=True)
class LightmapGroup:
    """A shared face allocation, including all its styles and summary samples."""

    lightofs: int
    width: int
    height: int
    styles: tuple
    block_count: int
    face_indices: tuple

    @property
    def block_bytes(self):
        return self.width * self.height * 4

    @property
    def allocation_start(self):
        return self.lightofs - len(self.styles) * 4

    @property
    def sample_end(self):
        return self.lightofs + len(self.styles) * self.block_count * self.block_bytes

    @property
    def is_static(self):
        return self.styles == (0,)

    def _style_slot(self, style_slot):
        style_slot = _integer(style_slot, "Style slot")
        if not 0 <= style_slot < len(self.styles):
            raise ValueError(f"Style slot {style_slot} is not active in this group")
        return style_slot

    def range_for(self, style_slot, role):
        """Return ``(byte_offset, byte_length)`` for a style slot and role."""
        style_slot = self._style_slot(style_slot)
        if role not in LIGHTMAP_ROLES[:self.block_count]:
            raise ValueError(f"Role {role!r} is not present in this lightmap group")
        block = style_slot * self.block_count + LIGHTMAP_ROLES.index(role)
        return self.lightofs + block * self.block_bytes, self.block_bytes

    def summary_offset(self, style_slot):
        """Offset of the per-channel upper median for this style slot."""
        return self.lightofs - 4 * (self._style_slot(style_slot) + 1)


def build_lightmap_layout(faces, texinfos, lighting_length):
    """Build non-overlapping LightmapGroup allocations from dface metadata and SURF_BUMPLIGHT."""
    lighting_length = _integer(lighting_length, "Lighting data size")
    if lighting_length < 0 or lighting_length % 4:
        raise ValueError("Lighting data size must be a nonnegative multiple of four")
    groups = {}
    for ordinal, face in enumerate(faces):
        face_index = _integer(face.get("index", ordinal), "Face index")
        offset = _integer(face["lightofs"], "Face light offset")
        if offset == -1:
            continue
        if offset < 0 or offset % 4:
            raise ValueError(f"Face {face_index} has an invalid light offset")
        texinfo_index = _integer(face["texinfo"], "Face texinfo index")
        if not 0 <= texinfo_index < len(texinfos):
            raise ValueError(f"Lit face {face_index} has an invalid texinfo index")
        flags = _integer(texinfos[texinfo_index]["flags"], "Surface flags")
        width, height = _dimensions(
            _integer(face["lm_size"][0], "Face lightmap X size") + 1,
            _integer(face["lm_size"][1], "Face lightmap Y size") + 1,
        )
        styles = active_styles(face["styles"])
        if not styles:
            raise ValueError(f"Lit face {face_index} has no active light style")
        group = LightmapGroup(offset, width, height, styles,
                              4 if flags & SURF_BUMPLIGHT else 1, (face_index,))
        if group.allocation_start < 0 or group.sample_end > lighting_length:
            raise ValueError(f"Face {face_index} lightmap or summary prefix exceeds lighting bounds")
        existing = groups.get(offset)
        if existing is not None:
            if (existing.width, existing.height, existing.styles, existing.block_count) != (
                    width, height, styles, group.block_count):
                raise ValueError(f"Conflicting face metadata for shared light offset {offset}")
            group = replace(existing, face_indices=existing.face_indices + (face_index,))
        groups[offset] = group
    previous = None
    for group in sorted(groups.values(), key=lambda item: item.allocation_start):
        if previous is not None and group.allocation_start < previous.sample_end:
            raise ValueError(f"Overlapping lightmap allocations at {previous.lightofs} and {group.lightofs}")
        previous = group
    return groups


def median_rgbexp32(block, width, height):
    """Encode the per-channel upper median of an RGBExp32 block (VRAD summary sample)."""
    pixels = decode_rgbexp32_block(block, 0, width, height)
    middle = width * height // 2
    median = [sorted(pixels[channel::4])[middle] for channel in range(3)]
    return encode_rgbexp32((*median, 1.0), 1, 1)


def patch_lightmap_blocks(original, layout, replacements, update_summaries=True):
    """Patch same-size (lightofs, style_slot, role) blocks, updating changed base summaries."""
    original = bytes(original)
    pending = []
    for key, payload in replacements.items():
        if len(key) != 3:
            raise ValueError("Replacement identity must be (lightofs, style_slot, role)")
        lightofs, style_slot, role = key
        group = layout.get(lightofs)
        if group is None:
            raise ValueError(f"Unknown lightmap offset {lightofs}")
        offset, length = group.range_for(style_slot, role)
        if group.allocation_start < 0 or group.sample_end > len(original):
            raise ValueError("Lightmap layout does not fit the original lighting data")
        if not isinstance(payload, (bytes, bytearray, memoryview)):
            raise ValueError("Lightmap replacement must contain RGBExp32 bytes")
        payload = bytes(payload)
        if len(payload) != length:
            raise ValueError(f"Replacement {key!r} has {len(payload)} bytes; expected {length}")
        if payload == original[offset:offset + length]:
            continue
        pending.append((offset, payload))
        if role == "base" and update_summaries:
            pending.append((group.summary_offset(style_slot),
                            median_rgbexp32(payload, group.width, group.height)))
    # Also defend callers supplying a hand-built/inconsistent layout dictionary.
    previous_end = -1
    for offset, payload in sorted(pending):
        if offset < previous_end:
            raise ValueError("Overlapping lightmap replacements")
        previous_end = offset + len(payload)
    output = bytearray(original)
    for offset, payload in pending:
        output[offset:offset + len(payload)] = payload
    return bytes(output)


def remapped_uv_transform(original_size, target_size, scale, flip_v):
    """Map normalized UVs between luxel grids with Source's half-luxel offset."""
    u, v = (old * scale / new for old, new in zip(original_size, target_size))
    du, dv = ((1 - scale) / (2 * new) for new in target_size)
    return (u, v), (du, 1 - v - dv if flip_v else dv)


def fingerprint_file(path):
    """SHA-256 of source bytes, independent of path spelling or modification time."""
    digest = hashlib.sha256()
    with open(path, "rb") as source:
        for block in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def pixel_digest(pixels):
    """Hash canonical float32 RGBA pixels, stable across Blender storage roundtrips."""
    digest = hashlib.sha256()
    if getattr(pixels, 'ndim', None) == 1 and getattr(pixels.dtype, 'kind', None) == 'f':
        import numpy as np
        if pixels.size % 4:
            raise ValueError("Image fingerprint requires complete RGBA pixels")
        if not np.isfinite(pixels).all():
            raise ValueError("Cannot fingerprint non-finite image pixels")
        with np.errstate(over='ignore'):
            canonical = np.asarray(pixels, dtype='<f4')
        if not np.isfinite(canonical).all():
            raise ValueError("Image value exceeds float32 storage range")
        digest.update(canonical.tobytes())
        return digest.hexdigest()
    count = 0
    values = map(float, pixels)
    # Pack a buffer at a time, rather than allocating bytes for every channel.
    # Keep explicit little-endian float32 and the same validation for export.
    while chunk := tuple(islice(values, 16384)):
        if not all(map(math.isfinite, chunk)):
            raise ValueError("Cannot fingerprint non-finite image pixels")
        try:
            digest.update(struct.pack(f"<{len(chunk)}f", *chunk))
        except OverflowError as error:
            raise ValueError("Image value exceeds float32 storage range") from error
        count += len(chunk)
    if count % 4:
        raise ValueError("Image fingerprint requires complete RGBA pixels")
    return digest.hexdigest()


def fill_uncovered_luxels(pixels, width, height):
    """Fill alpha==0 bake gaps via 4-neighbor dilation from covered luxels."""
    width, height = _dimensions(width, height)
    # Native bake buffers are NumPy float32 arrays. Validate and copy them in
    # bulk; keep the dependency-free path for ordinary Python callers.
    if getattr(pixels, 'ndim', None) == 1 and getattr(pixels.dtype, 'kind', None) == 'f':
        import numpy as np
        values = np.asarray(pixels, dtype=np.float32)
        if values.size != width * height * 4:
            raise ValueError('RGBA pixel count does not match lightmap dimensions')
        if not np.isfinite(values).all() or np.any(values < 0):
            raise ValueError('Bake returned invalid lightmap values')
        result = array('f')
        result.frombytes(values.tobytes())
        covered = bytearray((values[3::4] > 0).tobytes())
    else:
        result = array('f', pixels)
        if len(result) != width * height * 4:
            raise ValueError('RGBA pixel count does not match lightmap dimensions')
        if any(not math.isfinite(value) or value < 0 for value in result):
            raise ValueError('Bake returned invalid lightmap values')
        covered = bytearray(result[index + 3] > 0 for index in range(0, len(result), 4))
    missing = len(covered) - sum(covered)
    if missing == len(covered):
        raise ValueError('No luxels were covered by the brush lightmap UVs; check its sampling and geometry')
    if missing:
        queue = deque(index for index, valid in enumerate(covered) if valid)
        while queue:
            index = queue.popleft()
            x, y = index % width, index // width
            for neighbor in (index - 1 if x else -1,
                             index + 1 if x + 1 < width else -1,
                             index - width if y else -1,
                             index + width if y + 1 < height else -1):
                if neighbor < 0 or covered[neighbor]:
                    continue
                result[neighbor * 4:neighbor * 4 + 3] = result[index * 4:index * 4 + 3]
                covered[neighbor] = 1
                queue.append(neighbor)
    result[3::4] = array('f', [1.0]) * (width * height)
    return result, missing


def _vector(value, label, allow_four=False):
    value = tuple(float(component) for component in value)
    if len(value) not in ((3, 4) if allow_four else (3,)):
        raise ValueError(f"{label} must have three components")
    result = value[:3]
    if not all(math.isfinite(component) for component in result):
        raise ValueError(f"{label} must be finite")
    return result


def _dot(left, right):
    return sum(a * b for a, b in zip(left, right))


def _cross(left, right):
    return (left[1] * right[2] - left[2] * right[1],
            left[2] * right[0] - left[0] * right[2],
            left[0] * right[1] - left[1] * right[0])


def _unit(vector, label):
    length = math.hypot(*vector)
    if not math.isfinite(length) or length <= 1e-12:
        raise ValueError(f"{label} is degenerate")
    return tuple(component / length for component in vector)


def source_tangent_frame(tex_u, tex_v, flat_normal, phong_normal=None):
    """Return Source's (tangent, bitangent, normal) basis; handedness comes from flat_normal."""
    s_axis = _unit(_vector(tex_u, "Texture U", allow_four=True), "Texture U")
    t_axis = _unit(_vector(tex_v, "Texture V", allow_four=True), "Texture V")
    flat = _unit(_vector(flat_normal, "Flat normal"), "Flat normal")
    smooth = flat if phong_normal is None else _unit(
        _vector(phong_normal, "Smooth normal"), "Smooth normal")
    handedness = _dot(flat, _cross(s_axis, t_axis))
    if abs(handedness) <= 1e-12:
        raise ValueError("Texture axes have degenerate handedness on this face")
    bitangent = _unit(_cross(smooth, s_axis), "Texture tangent frame")
    tangent = _unit(_cross(bitangent, smooth), "Texture tangent frame")
    if handedness < 0.0:
        bitangent = tuple(-component for component in bitangent)
    return tangent, bitangent, smooth


def source_bump_normals(tex_u, tex_v, flat_normal, phong_normal=None):
    """Return the three Source RNM measurement normals, in SDK basis order."""
    frame = source_tangent_frame(tex_u, tex_v, flat_normal, phong_normal)
    return tuple(tuple(sum(basis[axis] * frame[axis][component] for axis in range(3))
                       for component in range(3)) for basis in RNM_BASIS)


def rnm_weights(normal):
    """Normalized clamped squared-dot RNM weights for a tangent-space normal."""
    normal = _unit(_vector(normal, "Tangent normal"), "Tangent normal")
    weights = tuple(max(0.0, _dot(normal, basis)) ** 2 for basis in RNM_BASIS)
    total = sum(weights)
    return tuple(value / total for value in weights) if total > 1e-20 else (0.0, 0.0, 0.0)


def evaluate_rnm(normal, coefficients):
    """Evaluate three shader-space RGB coefficients, with no raw-BSP conversion."""
    coefficients = tuple(_vector(rgb, "RNM coefficient") for rgb in coefficients)
    if len(coefficients) != 3:
        raise ValueError("RNM evaluation requires three RGB coefficients")
    weights = rnm_weights(normal)
    return tuple(sum(weights[index] * coefficients[index][channel] for index in range(3))
                 for channel in range(3))
