"""Source BSP overlay records and polygon clipping."""
from dataclasses import dataclass
import math
import struct


@dataclass(frozen=True)
class Overlay:
    index: int
    overlay_id: int
    texinfo: int
    faces: tuple
    order: int
    u: tuple
    v: tuple
    points: tuple
    origin: tuple
    normal: tuple
    water: bool = False


def parse_overlays(blob, *, water=False):
    face_capacity = 256 if water else 64
    record = struct.Struct(f'<ihH{face_capacity}i4f12f3f3f')
    if len(blob) % record.size:
        raise ValueError(f'Overlay lump length is not a multiple of {record.size}')
    result = []
    for index, fields in enumerate(record.iter_unpack(blob)):
        overlay_id, texinfo, packed = fields[:3]
        count = packed & 0x3fff
        if count > face_capacity:
            raise ValueError(f'Overlay {index} has too many target faces')
        pos = 3 + face_capacity
        u, v = tuple(fields[pos:pos + 2]), tuple(fields[pos + 2:pos + 4])
        pos += 4
        points = tuple(tuple(fields[pos + 3*i:pos + 3*i + 3]) for i in range(4))
        pos += 12
        origin, normal = tuple(fields[pos:pos + 3]), tuple(fields[pos + 3:pos + 6])
        if not all(math.isfinite(x) for x in (*u, *v, *origin, *normal, *(c for p in points for c in p))):
            raise ValueError(f'Overlay {index} contains non-finite coordinates')
        result.append(Overlay(index, overlay_id, texinfo, tuple(fields[3:3 + count]), packed >> 14,
                              u, v, points, origin, normal, water))
    return result


def _cross(a, b):
    return (a[1]*b[2] - a[2]*b[1], a[2]*b[0] - a[0]*b[2], a[0]*b[1] - a[1]*b[0])


def _unit(v):
    length = math.sqrt(sum(c*c for c in v))
    if length < 1e-8:
        raise ValueError('Overlay has a degenerate projection basis')
    return tuple(c / length for c in v)


def overlay_basis(overlay):
    normal = _unit(overlay.normal)
    u = _unit(tuple(overlay.points[i][2] for i in range(3)))
    v = _unit(_cross(normal, u))
    if overlay.points[3][2] != 0:
        v = tuple(-x for x in v)
    return u, v, normal


def _cross2(a, b, c):
    return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])


def _clip_polygon(subject, triangle):
    orientation = _cross2(*triangle)
    if abs(orientation) < 1e-10:
        return []
    sign = 1 if orientation > 0 else -1
    for a, b in zip(triangle, triangle[1:] + triangle[:1]):
        if not subject:
            break
        clipped = []
        for start, end in zip(subject, subject[1:] + subject[:1]):
            d0 = sign * _cross2(a, b, start)
            d1 = sign * _cross2(a, b, end)
            if d0 >= -1e-7:
                clipped.append(start)
            if (d0 < -1e-7) != (d1 < -1e-7):
                t = d0 / (d0 - d1)
                clipped.append(tuple(x + t * (y - x) for x, y in zip(start, end)))
        subject = clipped
    return subject


def project_polygon(overlay, vertices, units_scale=1.0):
    """Clip a surface polygon of (world_pos, payload) to the overlay quad -> (pos, uv, payload)."""
    if len(vertices) < 3 or units_scale <= 0:
        return []
    axis_u, axis_v, _ = overlay_basis(overlay)
    origin = tuple(c * units_scale for c in overlay.origin)
    quad = [(point[0] * units_scale, point[1] * units_scale) for point in overlay.points]
    texcoords = ((overlay.u[0], -overlay.v[0]), (overlay.u[0], -overlay.v[1]),
                 (overlay.u[1], -overlay.v[1]), (overlay.u[1], -overlay.v[0]))
    projected = []
    for position, payload in vertices:
        delta = tuple(position[i] - origin[i] for i in range(3))
        projected.append((sum(delta[i]*axis_u[i] for i in range(3)),
                          sum(delta[i]*axis_v[i] for i in range(3)), *position, *payload))
    result = []
    for indices in ((0, 1, 2), (0, 2, 3)):
        triangle = tuple(quad[i] for i in indices)
        denominator = _cross2(*triangle)
        if abs(denominator) < 1e-10:
            continue
        clipped = _clip_polygon(projected, triangle)
        compact = []
        for point in clipped:
            if not compact or sum((point[i] - compact[-1][i]) ** 2 for i in range(2)) > 1e-14:
                compact.append(point)
        if len(compact) > 1 and sum((compact[0][i] - compact[-1][i]) ** 2 for i in range(2)) < 1e-14:
            compact.pop()
        clipped = compact
        if len(clipped) < 3:
            continue
        polygon = []
        for point in clipped:
            weights = (_cross2(triangle[1], triangle[2], point) / denominator,
                       _cross2(triangle[2], triangle[0], point) / denominator,
                       _cross2(triangle[0], triangle[1], point) / denominator)
            uv = tuple(sum(weights[j] * texcoords[indices[j]][axis] for j in range(3)) for axis in range(2))
            polygon.append((tuple(point[2:5]), uv, tuple(point[5:])))
        # Clipping at a shared edge can yield duplicate vertices/zero area.
        area = sum(p[0] * q[1] - p[1] * q[0]
                   for p, q in zip(clipped, clipped[1:] + clipped[:1]))
        if abs(area) > 1e-8:
            result.append(polygon)
    return result
