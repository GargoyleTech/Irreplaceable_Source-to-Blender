"""Pure packing checks; no Blender installation or game assets required."""
import importlib
from pathlib import Path
import random
import sys
import types
import unittest

root = Path(__file__).resolve().parents[2] / 'addon'
package = types.ModuleType('sbsp_atlas_unit'); package.__path__ = [str(root)]
sys.modules[package.__name__] = package
atlas = importlib.import_module(package.__name__ + '.lightmaps.lightmap_atlas')


class PackingTests(unittest.TestCase):
    def test_preserves_dimensions_gutters_and_separation(self):
        rng = random.Random(27)
        rectangles = [(i, rng.randrange(1, 40), rng.randrange(1, 40)) for i in range(400)]
        rectangles += [(400, 200, 3), (401, 2, 170)]
        pages, placements = atlas.pack_rectangles(rectangles, page_size=64, gutter=2)
        self.assertEqual(len(placements), len(rectangles))
        for key, width, height in rectangles:
            page, (x, y, w, h) = placements[key]
            self.assertEqual((w, h), (width, height))
            self.assertGreaterEqual(min(x, y), 2)
            self.assertLessEqual(x+w+2, pages[page][0])
            self.assertLessEqual(y+h+2, pages[page][1])
            for other, (p2, (x2, y2, w2, h2)) in placements.items():
                if other >= key or p2 != page:
                    continue
                self.assertTrue(x+w+4 <= x2 or x2+w2+4 <= x
                                or y+h+4 <= y2 or y2+h2+4 <= y)
        rng.shuffle(rectangles)
        self.assertEqual(atlas.pack_rectangles(rectangles, 64, 2), (pages, placements))

    def test_empty_and_invalid_input(self):
        self.assertEqual(atlas.pack_rectangles([]), ([], {}))
        for entries in ([(0, 0, 1)], [(0, 1, -1)], [(0, 1, 1), (0, 2, 2)]):
            with self.assertRaises(ValueError):
                atlas.pack_rectangles(entries)
        with self.assertRaises(ValueError):
            atlas.pack_rectangles([], gutter=0)


class BakeQueueTests(unittest.TestCase):
    def test_bake_batches_can_span_original_storage_pages(self):
        entries = [(0, 8, 8, 0, True), (1, 8, 8, 1, False), (2, 8, 8, 2, True)]
        self.assertEqual(atlas.plan_bake_batches(entries, True, 32, preserve_pages=False), [
            ('packed:0', 'base', (0, 1, 2)), ('packed:0', 'rnm0', (0, 2)),
            ('packed:0', 'rnm1', (0, 2)), ('packed:0', 'rnm2', (0, 2))])

    def test_page_major_pass_order_and_ordinary_face_culling(self):
        entries = [(0, 2, 3, 1, True), (1, 4, 5, 0, True), (2, 6, 7, 0, False)]
        self.assertEqual(atlas.plan_bake_batches(entries, directional=True), [
            ('atlas:0', 'base', (1, 2)), ('atlas:0', 'rnm0', (1,)),
            ('atlas:0', 'rnm1', (1,)), ('atlas:0', 'rnm2', (1,)),
            ('atlas:1', 'base', (0,)), ('atlas:1', 'rnm0', (0,)),
            ('atlas:1', 'rnm1', (0,)), ('atlas:1', 'rnm2', (0,))])

    def test_individual_images_share_bounded_virtual_pages(self):
        entries = [(0, 2, 2, None, True), (1, 2, 2, None, False)]
        self.assertEqual(atlas.plan_bake_batches(entries, page_size=16), [('packed:0', 'base', (0, 1))])
        self.assertEqual(atlas.plan_bake_batches(entries, page_size=6), [
            ('packed:0', 'base', (0,)), ('packed:1', 'base', (1,))])

    def test_empty_and_invalid_receivers(self):
        self.assertEqual(atlas.plan_bake_batches([], True), [])
        for entries in ([(0, 1, 1, 0, False)] * 2, [(0, 0, 1, 0, False)]):
            with self.assertRaises(ValueError):
                atlas.plan_bake_batches(entries)
