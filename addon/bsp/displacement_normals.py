"""Source displacement grid normals and BSP neighbor stitching (x: c0->c3, y: c0->c1)."""
from dataclasses import dataclass
import math
import struct


def decode_neighbor_records(data, offset, displacement_count):
    """Decode the neighbor portion of a standard 176-byte ddispinfo record."""
    if offset < 0 or offset + 176 > len(data):
        raise ValueError('Truncated displacement info record')

    def validate_neighbor(index):
        if not 0 <= index < displacement_count:
            raise ValueError(f'Displacement neighbor index {index} is outside the displacement table')

    edges = []
    for edge in range(4):
        subneighbors = []
        for sub in range(2):
            index, orientation, span, neighbor_span = struct.unpack_from('<HBBB', data, offset + 48 + edge * 12 + sub * 6)
            if index == 0xffff:
                subneighbors.append(None)
                continue
            validate_neighbor(index)
            if orientation > 3 or span > 2 or neighbor_span > 2:
                raise ValueError('Invalid displacement neighbor orientation or span')
            if span and neighbor_span:
                raise ValueError('Source displacement neighbors cannot both use partial spans')
            subneighbors.append({'index': index, 'orientation': orientation,
                                 'span': span, 'neighbor_span': neighbor_span})
        edges.append(tuple(subneighbors))
    corners = []
    for corner in range(4):
        *indices, count = struct.unpack_from('<4HB', data, offset + 96 + corner * 10)
        if count > 4:
            raise ValueError('Too many displacement corner neighbors')
        indices = tuple(indices[:count])
        for index in indices:
            validate_neighbor(index)
        corners.append(indices)
    return tuple(edges), tuple(corners)


def _add(a, b):
    return tuple(x + y for x, y in zip(a, b))


def _sub(a, b):
    return tuple(x - y for x, y in zip(a, b))


def _cross(a, b):
    return (a[1]*b[2]-a[2]*b[1], a[2]*b[0]-a[0]*b[2], a[0]*b[1]-a[1]*b[0])


def _unit(v, fallback=(0.0, 0.0, 1.0)):
    length = math.sqrt(sum(x*x for x in v))
    return tuple(x / length for x in v) if length > 1e-20 else fallback


def grid_normals(positions, power):
    """Unnormalized mean of unit normals for both anti-diagonal triangles per incident cell."""
    if not isinstance(power, int) or not 2 <= power <= 4:
        raise ValueError('Source displacement power must be 2, 3 or 4')
    side = (1 << power) + 1
    if len(positions) != side * side:
        raise ValueError('Displacement position count does not match its power')
    positions = [tuple(float(v) for v in point) for point in positions]
    if any(len(point) != 3 or not all(math.isfinite(v) for v in point) for point in positions):
        raise ValueError('Displacement positions must contain finite XYZ values')
    accum = [(0.0, 0.0, 0.0)] * len(positions)
    counts = [0] * len(positions)
    for y in range(side - 1):
        for x in range(side - 1):
            a, b, c, d = y*side+x, y*side+x+1, (y+1)*side+x, (y+1)*side+x+1
            first = _unit(_cross(_sub(positions[b], positions[a]), _sub(positions[c], positions[a])), (0, 0, 0))
            second = _unit(_cross(_sub(positions[d], positions[b]), _sub(positions[c], positions[b])), (0, 0, 0))
            total = _add(first, second)
            for index in (a, b, c, d):
                accum[index] = _add(accum[index], total)
                counts[index] += 2
    if not any(any(v) for v in accum):
        raise ValueError('Displacement surface has no nondegenerate grid cells')
    return [tuple(v / count for v in vector) for vector, count in zip(accum, counts)]


def _corners(power):
    n = 1 << power
    return ((0, 0), (0, n), (n, n), (n, 0))


def _index(power, xy):
    return xy[1] * ((1 << power) + 1) + xy[0]


def _span(power, edge, span):
    if edge not in range(4) or span not in range(3):
        raise ValueError('Invalid displacement edge/span')
    start, end = list(_corners(power)[edge]), list(_corners(power)[(edge + 1) % 4])
    free = 1 if edge in (0, 2) else 0
    midpoint = 1 << (power - 1)
    if edge in (2, 3):
        if span == 1:
            start[free] = midpoint
        elif span == 2:
            end[free] = midpoint
    elif span == 1:
        end[free] = midpoint
    elif span == 2:
        start[free] = midpoint
    return start, end


def shared_edge_vertices(power, edge, neighbor_power, neighbor):
    """Shared grid vertex pairs, including endpoints, in increasing local x/y."""
    orientation, span, neighbor_span = (neighbor[k] for k in ('orientation', 'span', 'neighbor_span'))
    if orientation not in range(4) or (span and neighbor_span):
        raise ValueError('Invalid Source displacement neighbor relationship')
    src_a, src_b = _span(power, edge, span)
    nb_edge = (edge + 2 + orientation) % 4
    dst_b, dst_a = _span(neighbor_power, nb_edge, neighbor_span)
    free = 1 if edge in (0, 2) else 0
    nb_free = 1 if nb_edge in (0, 2) else 0
    my_segments = abs(src_b[free] - src_a[free])
    nb_segments = abs(dst_b[nb_free] - dst_a[nb_free])
    intervals = min(my_segments, nb_segments)
    pairs = []
    for step in range(intervals + 1):
        src = tuple(a + (b-a) * step // intervals for a, b in zip(src_a, src_b))
        dst = tuple(a + (b-a) * step // intervals for a, b in zip(dst_a, dst_b))
        pairs.append((_index(power, src), _index(neighbor_power, dst)))
    return sorted(pairs, key=lambda pair: pair[0])


@dataclass
class NormalResult:
    normals: dict
    stats: dict
    warnings: list


def stitch_displacement_normals(patches, tolerance=0.1):
    """Stitch displacement boundary normals using only BSP neighbor records."""
    if not math.isfinite(tolerance) or tolerance < 0:
        raise ValueError('Normal stitching tolerance must be finite and nonnegative')
    normals = {index: grid_normals(patch['positions'], patch['power']) for index, patch in patches.items()}
    stats = dict(surfaces=len(patches), junctions=0, corners=0, edge_pairs=0,
                 interpolated_vertices=0, skipped_edges=0)
    warnings = []
    parents = {}

    def root(vertex):
        parents.setdefault(vertex, vertex)
        first = vertex
        while parents[vertex] != vertex:
            vertex = parents[vertex]
        while parents[first] != first:
            parent = parents[first]
            parents[first] = vertex
            first = parent
        return vertex

    def connect(vertices):
        first = root(vertices[0])
        for vertex in vertices[1:]:
            parents[root(vertex)] = first

    def close(a, b):
        return sum((x-y)**2 for x, y in zip(a, b)) <= tolerance*tolerance

    def corner_match(index, position):
        patch = patches[index]
        indices = [_index(patch['power'], xy) for xy in _corners(patch['power'])]
        closest = min(indices, key=lambda i: sum(v*v for v in _sub(patch['positions'][i], position)))
        return closest if close(patch['positions'][closest], position) else None

    def blend(vertices):
        total = (0.0, 0.0, 0.0)
        for disp, vert in vertices:
            total = _add(total, normals[disp][vert])
        average = _unit(total, _unit(normals[vertices[0][0]][vertices[0][1]]))
        for disp, vert in vertices:
            normals[disp][vert] = average

    # Stage 1: a large edge midpoint can meet the corners of two smaller patches.
    for index in sorted(patches):
        patch = patches[index]
        power = patch['power']
        for edge, neighbors in enumerate(patch.get('edge_neighbors', ((None, None),) * 4)):
            if not all(neighbor is not None and neighbor['index'] in patches for neighbor in neighbors):
                continue
            if neighbors[0]['index'] == neighbors[1]['index'] or any(n['index'] == index for n in neighbors):
                continue
            a, b = _span(power, edge, 0)
            midpoint = _index(power, tuple((x+y)//2 for x, y in zip(a, b)))
            position = patch['positions'][midpoint]
            matches = [(n['index'], corner_match(n['index'], position)) for n in neighbors]
            if all(vertex is not None for _, vertex in matches):
                connect([(index, midpoint)] + matches)
                stats['junctions'] += 1

    # Stage 2: corners use only BSP-listed edge/corner neighbors, as in VRAD.
    touched = set()
    for index in sorted(patches):
        patch = patches[index]
        neighbor_ids = set(n['index'] for edge in patch.get('edge_neighbors', ()) for n in edge if n)
        neighbor_ids.update(n for corner in patch.get('corner_neighbors', ()) for n in corner)
        for xy in _corners(patch['power']):
            vertex = _index(patch['power'], xy)
            position = patch['positions'][vertex]
            matches = [(index, vertex)]
            for other in sorted(neighbor_ids):
                if other not in patches or other == index:
                    continue
                match = corner_match(other, position)
                if match is not None:
                    matches.append((other, match))
            key = tuple(sorted(matches))
            if len(matches) > 1 and key not in touched:
                connect(matches)
                stats['corners'] += 1
                touched.add(key)

    # Stage 3a: union all shared edge/corner constraints before averaging once per group.
    links = []
    seen_edges = set()
    for index in sorted(patches):
        patch = patches[index]
        for edge, neighbors in enumerate(patch.get('edge_neighbors', ((None, None),) * 4)):
            for neighbor in neighbors:
                if neighbor is None:
                    continue
                other = neighbor['index']
                if other not in patches or other == index:
                    stats['skipped_edges'] += 1
                    warnings.append(f'Displacement {index}: neighbor {other} is unavailable; edge normals not blended')
                    continue
                pairs = shared_edge_vertices(patch['power'], edge, patches[other]['power'], neighbor)
                key = tuple(sorted(tuple(sorted(((index, a), (other, b)))) for a, b in pairs))
                if key in seen_edges:
                    continue
                seen_edges.add(key)
                if any(not close(patch['positions'][a], patches[other]['positions'][b]) for a, b in pairs):
                    stats['skipped_edges'] += 1
                    warnings.append(f'Displacement {index}/{other}: recorded edge vertices do not coincide; edge stitching skipped')
                    continue
                links.append((index, other, pairs))
                for a, b in pairs:
                    connect([(index, a), (other, b)])
                for a, b in pairs[1:-1]:
                    stats['edge_pairs'] += 1

    groups = {}
    for vertex in parents:
        groups.setdefault(root(vertex), []).append(vertex)
    for vertices in groups.values():
        blend(sorted(vertices))
    stats['boundary_groups'] = len(groups)

    # Stage 3b: normalized linear interpolation in either patch's finer grid.
    for index, other, pairs in links:
        for source, samples in ((index, [a for a, _ in pairs]), (other, [b for _, b in pairs])):
            side = (1 << patches[source]['power']) + 1
            for a, b in zip(samples, samples[1:]):
                stride = side if a % side == b % side else 1
                steps = abs(b-a) // stride
                direction = stride if b > a else -stride
                for step in range(1, steps):
                    t = step / steps
                    normals[source][a + direction*step] = _unit(tuple((1-t)*x+t*y for x, y in zip(normals[source][a], normals[source][b])))
                    stats['interpolated_vertices'] += 1
    normals = {index: [_unit(normal) for normal in values] for index, values in normals.items()}
    return NormalResult(normals, stats, warnings)
