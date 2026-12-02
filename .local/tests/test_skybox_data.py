"""Independent checks for Source sky-camera and BSP-area parsing."""
from pathlib import Path
import struct
import sys
from types import SimpleNamespace
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'addon'))
from _support import ROOT as _ADDON_ROOT
from sbsp_unit.lighting import skybox_data as sky


def document(entities=b'{ "classname" "sky_camera" "origin" "16 4 -8" "scale" "8" }', version=1):
    stride = 56 if version == 0 else 32
    leaves = bytearray(stride * 2)
    for index, (area, first, count) in enumerate(((1, 0, 1), (3, 1, 2))):
        struct.pack_into('<ihH', leaves, index * stride, 0, index, area)
        struct.pack_into('<HH', leaves, index * stride + 20, first, count)
    models = bytearray(48)
    struct.pack_into('<i', models, 36, 0)
    blobs = {
        0: entities, 1: struct.pack('<4fi', 1, 0, 0, 0, 0),
        5: struct.pack('<iii6h2Hhh', 0, -2, -1, *(0,) * 10),
        10: bytes(leaves), 14: bytes(models), 16: struct.pack('<3H', 0, 1, 2),
    }
    lumps = [{'version': 0} for _ in range(64)]
    lumps[10]['version'] = version
    return SimpleNamespace(lump_bytes=lambda index: blobs[index], lumps=lumps,
                           faces=[{}, {}, {}], blobs=blobs)


class SkyboxDataTests(unittest.TestCase):
    def test_cameras_and_leaf_faces_use_source_units(self):
        for version in (0, 1):
            doc = document(version=version)
            cameras = sky.sky_cameras_from_document(doc, units_scale=0.5)
            self.assertEqual(cameras, [{'index': 0, 'origin': (8, 2, -4),
                                       'scale': 8, 'targetname': ''}])
            self.assertEqual(sky.sky_area_faces(doc, cameras, 0.5), {1, 2})

    def test_sky_membership_and_shared_faces(self):
        doc = document()
        camera = sky.sky_cameras_from_document(doc, units_scale=.5)
        index = sky.SkyAreaIndex(doc, camera, units_scale=.5)
        self.assertTrue(index.contains_point((2, 0, 0)))
        self.assertFalse(index.contains_point((-2, 0, 0)))
        self.assertTrue(index.contains_leaf(1))
        self.assertFalse(index.contains_leaf(0))
        self.assertEqual(index.classify_leaves([1]), 'SKY')
        self.assertEqual(index.classify_leaves([0]), 'OTHER')
        self.assertEqual(index.classify_leaves([0, 1]), 'SHARED')
        self.assertEqual(index.exclusive_faces, {1, 2})
        # Face 1 is now referenced by both areas and must not be moved.
        doc.blobs[16] = struct.pack('<3H', 1, 1, 2)
        index = sky.SkyAreaIndex(doc, camera, units_scale=.5)
        self.assertEqual(index.faces, {1, 2})
        self.assertEqual(index.exclusive_faces, {2})

    def test_entity_tokenization_defaults_and_invalid_scale(self):
        doc = document(b'// comment\n{"classname" "worldspawn"}'
                       b'{"ClassName" "sky_camera" "targetname" "{sky}//1" "scale" "nan"}'
                       b'{"classname" "sky_camera" "origin" "2 3 4" "scale" "-1"}')
        cameras = sky.sky_cameras_from_document(doc)
        self.assertEqual([camera['scale'] for camera in cameras], [16, 16])
        self.assertEqual(cameras[0]['targetname'], '{sky}//1')
        self.assertEqual(cameras[1]['origin'], (2, 3, 4))
        self.assertEqual(sky.sky_cameras_from_document(document(b'{"classname" "worldspawn"}')), [])

    def test_rejects_invalid_camera_and_tree(self):
        for origin in ('1 2', 'nan 2 3', 'x 2 3'):
            doc = document(('{"classname" "sky_camera" "origin" "%s"}' % origin).encode())
            with self.subTest(origin=origin), self.assertRaises(ValueError):
                sky.sky_cameras_from_document(doc)
        doc = document()
        cameras = sky.sky_cameras_from_document(doc)
        doc.blobs[5] = struct.pack('<iii6h2Hhh', 0, 0, -1, *(0,) * 10)
        with self.assertRaisesRegex(ValueError, 'node tree'):
            sky.sky_area_faces(doc, cameras)
        doc = document(version=2)
        with self.assertRaisesRegex(ValueError, 'unsupported layout'):
            sky.sky_area_faces(doc, sky.sky_cameras_from_document(doc))

    def test_rejects_bad_leaf_face_range(self):
        doc = document()
        leaves = bytearray(doc.blobs[10])
        struct.pack_into('<HH', leaves, 32 + 20, 2, 2)
        doc.blobs[10] = bytes(leaves)
        with self.assertRaisesRegex(ValueError, 'leaf face range'):
            sky.sky_area_faces(doc, sky.sky_cameras_from_document(doc))


if __name__ == '__main__':
    unittest.main()
