"""Source overlay records, clipping, orientation and UV interpolation."""
from pathlib import Path
import struct
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'addon'))
from _support import ROOT as _ADDON_ROOT
from sbsp_unit.bsp.overlay_data import Overlay, overlay_basis, parse_overlays, project_polygon


def fixture(*, water=False, count=1, flip=False):
    size = 256 if water else 64
    points = (-1., -1., 1., -1., 1., 0., 1., 1., 0., 1., -1., float(flip))
    return struct.pack(f'<ihH{size}i4f12f3f3f',
                       17, 4, count | (2 << 14), *([23] + [0] * (size - 1)),
                       0, 1, 1, 0, *points, 10, 20, 30, 0, 0, 1)


class OverlayTests(unittest.TestCase):
    def test_standard_and_water_records(self):
        for water in (False, True):
            with self.subTest(water=water):
                overlay = parse_overlays(fixture(water=water), water=water)[0]
                self.assertEqual((overlay.overlay_id, overlay.texinfo, overlay.faces, overlay.order),
                                 (17, 4, (23,), 2))
                self.assertEqual(overlay_basis(overlay), ((1., 0., 0.), (0., 1., 0.), (0., 0., 1.)))
                self.assertEqual(overlay_basis(parse_overlays(fixture(water=water, flip=True), water=water)[0])[1],
                                 (-0., -1., -0.))

    def test_clips_to_quad_and_interpolates_uv_and_lightmap(self):
        overlay = parse_overlays(fixture())[0]
        source = [((x, y, 30), (x, y)) for x, y in ((8, 18), (12, 18), (12, 22), (8, 22))]
        pieces = project_polygon(overlay, source)
        self.assertEqual(len(pieces), 2)
        for polygon in pieces:
            for position, uv, payload in polygon:
                self.assertTrue(9 - 1e-6 <= position[0] <= 11 + 1e-6)
                self.assertTrue(19 - 1e-6 <= position[1] <= 21 + 1e-6)
                self.assertAlmostEqual(position[0], payload[0])
                self.assertAlmostEqual(position[1], payload[1])
                self.assertTrue(-1e-6 <= uv[0] <= 1 + 1e-6)
                self.assertTrue(-1 - 1e-6 <= uv[1] <= 1e-6)
        self.assertFalse(project_polygon(overlay, [((100+x, 100+y, 30), ())
                                                   for x, y in ((0, 0), (1, 0), (1, 1))]))

    def test_rejects_bad_records(self):
        with self.assertRaises(ValueError):
            parse_overlays(fixture()[:-1])
        with self.assertRaises(ValueError):
            parse_overlays(fixture(count=65))
        with self.assertRaises(ValueError):
            overlay_basis(Overlay(0, 0, 0, (), 0, (0, 1), (0, 1),
                                  ((0, 0, 0),) * 4, (0, 0, 0), (0, 0, 1)))


if __name__ == '__main__':
    unittest.main()
