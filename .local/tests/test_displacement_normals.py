"""Numerical seam tests and binary layout fixtures, independent of Blender."""
import math
from pathlib import Path
import struct
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'addon'))
from _support import ROOT as _ADDON_ROOT
from sbsp_unit.bsp.displacement_normals import decode_neighbor_records, grid_normals, shared_edge_vertices, stitch_displacement_normals


def unit(v):
    length = math.sqrt(sum(x*x for x in v))
    return tuple(x/length for x in v)


def patch(power=2, transform=lambda x, y: (x, y), curve=lambda x, y: 0.3*x*x + 0.17*y*y):
    n = 1 << power
    points = []
    for y in range(n+1):
        for x in range(n+1):
            wx, wy = transform(x/n, y/n)
            points.append((wx, wy, curve(wx, wy)))
    return {'power': power, 'positions': points, 'edge_neighbors': [[None, None] for _ in range(4)],
            'corner_neighbors': [[] for _ in range(4)]}


def connect(a, edge, b, other, orientation=0, span=0, neighbor_span=0, slot=0):
    a['edge_neighbors'][edge][slot] = {'index': other, 'orientation': orientation,
                                      'span': span, 'neighbor_span': neighbor_span}
    return a['edge_neighbors'][edge][slot]


def adjacent(power_a=2, power_b=2, orientation=0):
    transforms = (lambda x, y: (1+x, y), lambda x, y: (2-y, x),
                  lambda x, y: (2-x, 1-y), lambda x, y: (1+y, 1-x))
    a, b = patch(power_a), patch(power_b, transforms[orientation])
    link = connect(a, 2, b, 1, orientation)
    connect(b, (4+orientation) % 4, a, 0, (-orientation) % 4)
    return {0: a, 1: b}, link


class RecordTests(unittest.TestCase):
    def record(self):
        record = bytearray(176)
        for edge in range(4):
            for sub in range(2):
                struct.pack_into('<HBBB', record, 48+edge*12+sub*6, 0xffff, 255, 255, 255)
        return record

    def test_edge_orientation_spans_and_corner_indices(self):
        record = self.record()
        struct.pack_into('<HBBB', record, 48+2*12+6, 2, 3, 2, 0)
        struct.pack_into('<4HB', record, 96+10, 1, 2, 0xffff, 0xffff, 2)
        edges, corners = decode_neighbor_records(record, 0, 3)
        self.assertIsNone(edges[2][0])
        self.assertEqual(edges[2][1], dict(index=2, orientation=3, span=2, neighbor_span=0))
        self.assertEqual(corners, ((), (1, 2), (), ()))

    def test_invalid_indices_spans_counts_and_truncation_rejected(self):
        for index, orientation, span, other_span in ((9, 0, 0, 0), (1, 4, 0, 0), (1, 0, 3, 0), (1, 0, 1, 1)):
            record = self.record()
            struct.pack_into('<HBBB', record, 48, index, orientation, span, other_span)
            with self.assertRaises(ValueError):
                decode_neighbor_records(record, 0, 3)
        record = self.record(); record[104] = 5
        with self.assertRaises(ValueError):
            decode_neighbor_records(record, 0, 3)
        with self.assertRaises(ValueError):
            decode_neighbor_records(record[:-1], 0, 3)


class VectorCase(unittest.TestCase):
    def assertVector(self, actual, expected, places=10):
        for a, b in zip(actual, expected):
            self.assertAlmostEqual(a, b, places=places)


class GridTests(VectorCase):
    def test_plane_uses_source_winding_and_unit_triangle_weights(self):
        source = patch(curve=lambda x, y: 0.2*x+0.4*y)
        for normal in grid_normals(source['positions'], 2):
            self.assertVector(normal, unit((-0.2, -0.4, 1)))

    def test_incident_cell_includes_both_triangles_even_at_outer_corner(self):
        source = patch(curve=lambda x, y: 1.0 if x == y == 0.25 else 0.0)
        raw = grid_normals(source['positions'], 2)[0]
        tilted = unit((-0.25, -0.25, 0.0625))
        self.assertVector(raw, tuple((x+y)/2 for x, y in zip((0, 0, 1), tilted)))

    def test_invalid_surface_rejected(self):
        with self.assertRaises(ValueError):
            grid_normals([(0, 0, 0)] * 25, 2)
        with self.assertRaises(ValueError):
            grid_normals([(0, 0, 0)] * 24, 2)
        with self.assertRaises(ValueError):
            grid_normals([(0, 0, 0)] * 25, 8)
        source = patch(); source['positions'][0] = (math.nan, 0, 0)
        with self.assertRaises(ValueError):
            grid_normals(source['positions'], 2)


class StitchTests(VectorCase):
    def test_all_neighbor_rotations_pair_coincident_vertices(self):
        for orientation in range(4):
            with self.subTest(orientation=orientation):
                patches, link = adjacent(orientation=orientation)
                pairs = shared_edge_vertices(2, 2, 2, link)
                self.assertEqual(len(pairs), 5)
                result = stitch_displacement_normals(patches)
                self.assertFalse(result.warnings)
                for a, b in pairs:
                    self.assertVector(patches[0]['positions'][a], patches[1]['positions'][b])
                    self.assertVector(result.normals[0][a], result.normals[1][b])

    def test_boundary_disagreement_removed_but_interior_unchanged(self):
        patches, link = adjacent()
        before = {i: grid_normals(p['positions'], p['power']) for i, p in patches.items()}
        self.assertGreater(abs(unit(before[0][14])[0] - unit(before[1][10])[0]), 0.02)
        result = stitch_displacement_normals(patches)
        self.assertVector(result.normals[0][14], result.normals[1][10])
        self.assertVector(result.normals[0][12], unit(before[0][12]))
        self.assertEqual(result.stats['edge_pairs'], 3)

    def test_higher_resolution_side_interpolates_shared_samples(self):
        for powers in ((2, 3), (4, 2)):
            with self.subTest(powers=powers):
                patches, link = adjacent(*powers)
                result = stitch_displacement_normals(patches)
                pairs = shared_edge_vertices(powers[0], 2, powers[1], link)
                for a, b in pairs:
                    self.assertVector(result.normals[0][a], result.normals[1][b])
                high = 0 if powers[0] > powers[1] else 1
                samples = [pair[high] for pair in pairs]
                side = (1 << powers[high]) + 1
                for a, b in zip(samples, samples[1:]):
                    steps = abs(b-a)//side
                    stride = side if b > a else -side
                    for step in range(1, steps):
                        t = step/steps
                        expected = unit(tuple((1-t)*x+t*y for x, y in zip(result.normals[high][a], result.normals[high][b])))
                        self.assertVector(result.normals[high][a+step*stride], expected)
                self.assertGreater(result.stats['interpolated_vertices'], 0)

    def test_two_partial_neighbors_share_tjunction_and_interpolate(self):
        a = patch()
        b = patch(transform=lambda x, y: (1+x, y/2))
        c = patch(transform=lambda x, y: (1+x, 0.5+y/2))
        connect(a, 2, b, 1, span=1)
        connect(a, 2, c, 2, span=2, slot=1)
        connect(b, 0, a, 0, neighbor_span=1)
        connect(c, 0, a, 0, neighbor_span=2)
        connect(b, 1, c, 2)
        connect(c, 3, b, 1)
        result = stitch_displacement_normals({0: a, 1: b, 2: c})
        self.assertFalse(result.warnings)
        self.assertEqual(result.stats['junctions'], 1)
        self.assertVector(result.normals[0][14], result.normals[1][20])
        self.assertVector(result.normals[0][14], result.normals[2][0])
        self.assertGreater(result.stats['interpolated_vertices'], 0)

    def test_corner_only_neighbor_blends_exactly_that_corner(self):
        a = patch()
        b = patch(transform=lambda x, y: (1+x, 1+y))
        a['corner_neighbors'][2] = [1]
        b['corner_neighbors'][0] = [0]
        result = stitch_displacement_normals({0: a, 1: b})
        self.assertVector(result.normals[0][24], result.normals[1][0])
        self.assertEqual(result.stats['corners'], 1)
        self.assertEqual(result.stats['edge_pairs'], 0)

    def test_rotated_partial_spans_match_positions_at_different_powers(self):
        for orientation in range(4):
            for span, neighbor_span in ((1, 0), (2, 0), (0, 1), (0, 2)):
                with self.subTest(orientation=orientation, spans=(span, neighbor_span)):
                    patches, _ = adjacent(3, 2, orientation)
                    if span:
                        offset = 0.5 if span == 2 else 0.0
                        patches[1]['positions'] = [(x, y/2+offset, 0.0) for x, y, z in patches[1]['positions']]
                    else:
                        # neighbor_span refers to its free grid coordinate;
                        # for rotations2/3 that coordinate runs against world Y.
                        offset = (0.5 if neighbor_span == 2 else 0.0) if orientation < 2 else (0.5 if neighbor_span == 1 else 0.0)
                        patches[0]['positions'] = [(x, y/2+offset, 0.0) for x, y, z in patches[0]['positions']]
                    for p in patches.values():
                        p['positions'] = [(x, y, 0.3*x*x+0.17*y*y) for x, y, z in p['positions']]
                    link = connect(patches[0], 2, patches[1], 1, orientation, span, neighbor_span)
                    connect(patches[1], orientation, patches[0], 0, (-orientation)%4, neighbor_span, span)
                    pairs = shared_edge_vertices(3, 2, 2, link)
                    result = stitch_displacement_normals(patches)
                    self.assertFalse(result.warnings)
                    for a, b in pairs:
                        self.assertVector(patches[0]['positions'][a], patches[1]['positions'][b])
                        self.assertVector(result.normals[0][a], result.normals[1][b])

    def test_overlapping_corner_neighbor_lists_share_one_final_normal(self):
        patches = {0: patch(), 1: patch(transform=lambda x, y: (1+x, y)),
                   2: patch(transform=lambda x, y: (1+x, 1+y)),
                   3: patch(transform=lambda x, y: (x, 1+y))}
        # A connected multi-way corner, deliberately described by overlapping
        # subsets. Averaging each subset in sequence can reopen an earlier seam.
        patches[0]['corner_neighbors'][2] = [1, 3]
        patches[1]['corner_neighbors'][1] = [0, 2]
        patches[2]['corner_neighbors'][0] = [1, 3]
        patches[3]['corner_neighbors'][3] = [0, 2]
        result = stitch_displacement_normals(patches)
        vertices = ((0, 24), (1, 20), (2, 0), (3, 4))
        for index, vertex in vertices[1:]:
            self.assertVector(result.normals[0][24], result.normals[index][vertex])

    def test_coincident_but_unconnected_displacements_keep_separate_normals(self):
        patches, link = adjacent()
        patches[0]['edge_neighbors'][2] = [None, None]
        patches[1]['edge_neighbors'][0] = [None, None]
        result = stitch_displacement_normals(patches)
        self.assertGreater(abs(result.normals[0][14][0] - result.normals[1][10][0]), 0.02)
        self.assertEqual(result.stats['edge_pairs'], 0)

    def test_missing_or_geometrically_disjoint_neighbors_are_reported(self):
        patches, link = adjacent()
        result = stitch_displacement_normals({0: patches[0]})
        self.assertEqual(result.stats['skipped_edges'], 1)
        self.assertTrue(result.warnings)
        patches[1]['positions'] = [(x+0.5, y, z) for x, y, z in patches[1]['positions']]
        result = stitch_displacement_normals(patches)
        self.assertTrue(result.warnings)
        self.assertEqual(result.stats['edge_pairs'], 0)

    def test_reordering_patch_dictionary_does_not_change_output(self):
        patches, _ = adjacent(2, 3, 1)
        first = stitch_displacement_normals(patches)
        second = stitch_displacement_normals(dict(reversed(list(patches.items()))))
        self.assertEqual(first.normals, second.normals)


if __name__ == '__main__':
    unittest.main()
