"""Coverage hints avoid empty native bakes without changing the output grid."""
import unittest

from _support import ROOT as _ADDON_ROOT
from sbsp_unit.baking import bake_sampling as sampling


def square(extent):
    return [((0, 0), (extent, 0), (extent, extent)),
            ((0, 0), (extent, extent), (0, extent))]


class CoverageTests(unittest.TestCase):
    def test_ordinary_and_thin_charts(self):
        for extent, expected in ((1, 1), (.03, 4), (.01, 16), (.002, 64)):
            self.assertEqual(sampling.suggested_raster_scale(square(extent), 8, 8), expected)
            reversed_triangles = [tuple(reversed(tri)) for tri in square(extent)]
            self.assertEqual(sampling.suggested_raster_scale(reversed_triangles, 8, 8), expected)

    def test_boundary_degenerate_and_outside_charts_retain_native_fallback(self):
        self.assertEqual(sampling.suggested_raster_scale(square(.5), 1, 1), 1)
        self.assertEqual(sampling.suggested_raster_scale(square(0), 8, 8), 1)
        self.assertEqual(sampling.suggested_raster_scale([((2, 2), (3, 2), (2, 3))], 8, 8), 1)

    def test_retry_budget(self):
        self.assertEqual(sampling.next_raster_scale(8, 8, 16), 64)
        self.assertIsNone(sampling.next_raster_scale(1024, 1024, 1))
        self.assertIsNone(sampling.next_raster_scale(8, 8, 64))
