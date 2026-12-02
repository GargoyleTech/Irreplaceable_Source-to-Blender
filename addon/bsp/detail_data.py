"""Compiled Source detail-object dictionaries and sprite geometry."""
from dataclasses import dataclass
import math
import struct

from ..models.prop_data import game_lump, source_rotation


_RECORD = struct.Struct('<6fHHBBBbI5B3xB3xf')
_SPRITE = struct.Struct('<8f')


@dataclass(frozen=True)
class DetailSprite:
    upper_left: tuple
    lower_right: tuple
    tex_upper_left: tuple
    tex_lower_right: tuple


@dataclass(frozen=True)
class DetailObject:
    index: int
    origin: tuple
    angles: tuple
    model: int
    leaf: int
    lighting: tuple
    lightstyles: int
    lightstyle_count: int
    sway: int
    shape_angle: int
    shape_size: int
    orientation: int
    kind: int
    scale: float


def detail_props(document):
    result = game_lump(document, (b'dprp', b'prpd'), 'Detail-prop')
    return parse_detail_props(*result) if result else ([], [], [])


def parse_detail_props(version, raw):
    if version != 4:
        raise ValueError(f'Unsupported detail-prop game-lump version {version}')
    position = 0

    def read_table(stride):
        nonlocal position
        if position + 4 > len(raw):
            raise ValueError('Truncated detail-prop table count')
        count = struct.unpack_from('<i', raw, position)[0]
        position += 4
        if count < 0 or position + count * stride > len(raw):
            raise ValueError('Detail-prop table exceeds available data')
        start = position
        position += count * stride
        return count, start

    count, start = read_table(128)
    models = [raw[start + i * 128:start + (i + 1) * 128].split(b'\0', 1)[0].decode('ascii', 'replace')
              for i in range(count)]
    count, start = read_table(_SPRITE.size)
    sprites = []
    for index in range(count):
        values = _SPRITE.unpack_from(raw, start + index * _SPRITE.size)
        if not all(math.isfinite(value) for value in values):
            raise ValueError(f'Detail sprite {index} has non-finite coordinates')
        sprites.append(DetailSprite(*[tuple(values[i:i + 2]) for i in range(0, 8, 2)]))
    count, start = read_table(_RECORD.size)
    if position != len(raw):
        raise ValueError('Unexpected trailing detail-prop data')
    details = []
    for index in range(count):
        values = _RECORD.unpack_from(raw, start + index * _RECORD.size)
        origin, angles = tuple(values[:3]), tuple(values[3:6])
        model, leaf = values[6:8]
        lighting, styles = tuple(values[8:12]), values[12]
        style_count, sway, shape_angle, shape_size, orientation, kind, scale = values[13:20]
        if not all(math.isfinite(value) for value in (*origin, *angles)):
            raise ValueError(f'Detail prop {index} has non-finite placement')
        if kind not in (0, 1, 2, 3) or orientation not in (0, 1, 2):
            raise ValueError(f'Detail prop {index} has an unsupported type or orientation')
        if model >= len(models if kind == 0 else sprites):
            raise ValueError(f'Detail prop {index} references a missing dictionary entry')
        # Model scale is not initialized by the Source compiler and is unused.
        if kind and not math.isfinite(scale):
            raise ValueError(f'Detail prop {index} has an invalid sprite scale')
        details.append(DetailObject(index, origin, angles, model, leaf, lighting, styles,
                                    style_count, sway, shape_angle, shape_size,
                                    orientation, kind, scale if kind else 1.0))
    return models, sprites, details


def detail_lighting(detail):
    r, g, b, exponent = detail.lighting
    scale = math.ldexp(1.0 / 255.0, exponent)
    return r * scale, g * scale, b * scale, 1.0


def _multiply(a, b):
    return tuple(tuple(sum(a[row][k] * b[k][column] for k in range(3))
                       for column in range(3)) for row in range(3))


def _quad(detail, sprite, rotation, origin, scale, uv_ratio=1.0):
    # AngleVectors returns right as the negative of the rotation's Y column.
    right = tuple(-rotation[i][1] for i in range(3))
    up = tuple(rotation[i][2] for i in range(3))
    ul, lr = sprite.upper_left, sprite.lower_right
    coordinates = ((ul[0], ul[1]), (ul[0], lr[1]),
                   (lr[0], lr[1]), (lr[0], ul[1]))
    vertices = [tuple((origin[i] + scale * (right[i] * x + up[i] * y)) for i in range(3))
                for x, y in coordinates]
    u0, u1 = sprite.tex_upper_left[0], sprite.tex_lower_right[0]
    if detail.index % 2 == 0:  # SDK alternates the horizontal flip on load.
        u0, u1 = u1, u0
    v0, v1 = (1 - sprite.tex_upper_left[1] * uv_ratio,
              1 - sprite.tex_lower_right[1] * uv_ratio)
    return vertices, ((u0, v0), (u0, v1), (u1, v1), (u1, v0))


def sprite_quads(detail, sprite, units_scale=1.0, uv_ratio=1.0):
    """Return textured quads in map coordinates; billboards use crossed upright cards."""
    origin = tuple(value * units_scale for value in detail.origin)
    scale = detail.scale * units_scale
    angles = (0, detail.angles[1], 0) if detail.kind == 1 and detail.orientation else detail.angles
    rotation = source_rotation(angles)
    if detail.kind == 3:
        width = (sprite.lower_right[0] - sprite.upper_left[0]) * scale
        for angle in (0, 120, 240):
            transform = _multiply(rotation, source_rotation((detail.shape_angle, angle, 0)))
            displacement = width * detail.shape_size / 255.0
            shifted = tuple(origin[i] + transform[i][0] * displacement for i in range(3))
            yield _quad(detail, sprite, transform, shifted, scale, uv_ratio)
    elif detail.kind == 2 or (detail.kind == 1 and detail.orientation):
        for angle in (0, 90):
            transform = _multiply(rotation, source_rotation((0, angle, 0)))
            yield _quad(detail, sprite, transform, origin, scale, uv_ratio)
    elif detail.kind == 1:
        yield _quad(detail, sprite, rotation, origin, scale, uv_ratio)
