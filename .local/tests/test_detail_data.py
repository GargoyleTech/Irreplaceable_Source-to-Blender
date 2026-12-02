"""Source detail-prop table, placement and atlas regression checks."""
import math
from pathlib import Path
import struct
import sys
from types import SimpleNamespace
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'addon'))
from _support import ROOT as _ADDON_ROOT
from sbsp_unit.bsp import detail_data as detail
from sbsp_unit.bsp.bsp_lightmap_io import compress_lump


def record(kind=1, orientation=0, model=0, scale=2.0, **kwargs):
    return detail._RECORD.pack(
        *kwargs.get('origin', (10, 20, 30)), *kwargs.get('angles', (0, 0, 0)),
        model, 7, 128, 64, 32, -1, 5, 1, 20, 15, 128, orientation, kind, scale)


def fixture(records=None):
    model = b'models/props/detail.mdl'.ljust(128, b'\0')
    sprite = detail._SPRITE.pack(-1, 2, 1, 0, .1, .2, .3, .4)
    records = records if records is not None else [record()]
    return struct.pack('<i', 1) + model + struct.pack('<i', 1) + sprite + struct.pack('<i', len(records)) + b''.join(records)


class DetailTests(unittest.TestCase):
    def test_layout_light_and_fixed_sprite_geometry(self):
        models, sprites, details = detail.parse_detail_props(4, fixture())
        self.assertEqual(models, ['models/props/detail.mdl'])
        item = details[0]
        self.assertEqual((item.leaf, item.lightstyles, item.lightstyle_count, item.sway), (7, 5, 1, 20))
        self.assertEqual(detail.detail_lighting(item), (64/255, 32/255, 16/255, 1))
        quads = list(detail.sprite_quads(item, sprites[0]))
        self.assertEqual(len(quads), 1)
        vertices, uv = quads[0]
        self.assertEqual(vertices[0], (10, 22, 34))
        self.assertAlmostEqual(uv[0][0], .3, places=6)
        self.assertAlmostEqual(uv[0][1], .8, places=6)

    def test_billboard_cross_and_shaped_triangles(self):
        _, sprites, details = detail.parse_detail_props(4, fixture([
            record(orientation=2), record(kind=2), record(kind=3)]))
        self.assertEqual([len(list(detail.sprite_quads(item, sprites[0]))) for item in details], [2, 2, 3])
        scaled = list(detail.sprite_quads(details[0], sprites[0], units_scale=.5))[0][0][0]
        self.assertEqual(scaled, (5, 11, 17))
        self.assertNotEqual(list(detail.sprite_quads(details[2], sprites[0]))[0][0][0], scaled)

    def test_model_scale_is_unused(self):
        _, _, details = detail.parse_detail_props(4, fixture([record(kind=0, scale=math.nan)]))
        self.assertEqual(details[0].scale, 1)

    def test_invalid_tables_and_records(self):
        for blob in (fixture()[:-1], fixture([record(model=2)]), fixture([record(kind=7)]),
                     fixture([record(scale=math.nan)]), fixture() + b'\0'):
            with self.subTest(length=len(blob)), self.assertRaises(ValueError):
                detail.parse_detail_props(4, blob)
        with self.assertRaises(ValueError):
            detail.parse_detail_props(3, fixture())

    def test_compressed_game_lump(self):
        payload = fixture()
        compressed = compress_lump(payload)
        offset = 64
        raw = b'\0' * offset + compressed
        directory = struct.pack('<i4sHHii', 1, b'prpd', 1, 4, offset, len(payload))
        document = SimpleNamespace(data=raw, lump_bytes=lambda index: directory if index == 35 else b'')
        self.assertEqual(len(detail.detail_props(document)[2]), 1)


if __name__ == '__main__':
    unittest.main()
