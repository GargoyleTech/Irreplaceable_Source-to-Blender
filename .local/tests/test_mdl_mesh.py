"""Small synthetic Source SDK layout exercising fixups and strip winding."""
import struct
import unittest

from _support import ROOT as _ADDON_ROOT
from sbsp_unit.models.mdl_mesh import parse_model


def fixture():
    mdl = bytearray(700)
    struct.pack_into('<4sii', mdl, 0, b'IDST', 48, 42)
    struct.pack_into('<9i', mdl, 204, 1, 520, 0, 0, 1, 1, 600, 1, 240)
    struct.pack_into('<4i', mdl, 240, 0, 1, 1, 16)
    mdl[256:261] = b'test\0'
    struct.pack_into('<4i', mdl, 328, 1, 148, 4, 0)
    struct.pack_into('<4i', mdl, 404, 0, 0, 4, 0)
    struct.pack_into('<i', mdl, 520, 64)
    mdl[584:588] = b'mat\0'
    vvd = bytearray(88 + 4 * 48)
    struct.pack_into('<4siii', vvd, 0, b'IDSV', 4, 42, 1)
    struct.pack_into('<8i', vvd, 16, 4, 0, 0, 0, 0, 0, 0, 0)
    struct.pack_into('<4i', vvd, 48, 2, 64, 88, 0)
    struct.pack_into('<6i', vvd, 64, 0, 2, 2, 0, 0, 2)
    for i in range(4):
        struct.pack_into('<3f4B8f', vvd, 88 + i * 48,
                         1, 0, 0, 0, 0, 0, 1, i, 0, 0, 0, 0, 1, 0, 0)
    vtx = bytearray(180)
    struct.pack_into('<i', vtx, 0, 7)
    struct.pack_into('<5i', vtx, 16, 42, 1, 0, 1, 36)
    struct.pack_into('<2i', vtx, 36, 1, 8)
    struct.pack_into('<2i', vtx, 44, 1, 8)
    struct.pack_into('<2if', vtx, 52, 1, 12, 0)
    struct.pack_into('<2iB', vtx, 64, 1, 9, 0)
    struct.pack_into('<6iB', vtx, 73, 4, 25, 4, 61, 1, 69, 0)
    for i in range(4):
        struct.pack_into('<H', vtx, 98 + 9 * i + 4, i)
    struct.pack_into('<4H', vtx, 134, 0, 1, 2, 3)
    struct.pack_into('<4ihB2i', vtx, 142, 4, 0, 4, 0, 1, 2, 0, 0)
    return mdl, vvd, vtx


class MdlMeshTest(unittest.TestCase):
    def test_fixup_strip_and_vertex_order(self):
        model = parse_model(*fixture())
        mesh = model.models[0]
        self.assertEqual([v.position[0] for v in mesh.vertices], [2, 3, 0, 1])
        self.assertEqual(mesh.faces, ((2, 1, 0), (3, 1, 2)))
        self.assertEqual(mesh.face_materials, (0, 0))
        self.assertEqual(model.topology, ((0, 0, 4),))
        self.assertEqual(mesh.vertices[0].weights, ((0, 1.0),))

    def test_v49_extended_strip_groups(self):
        mdl, vvd, original = fixture()
        struct.pack_into('<i', mdl, 4, 49)
        vtx = bytearray(218)
        vtx[:73] = original[:73]
        struct.pack_into('<i', vtx, 64, 2)
        struct.pack_into('<6iB2i', vtx, 73, 4, 66, 4, 102, 1, 110, 0, 0, 0)
        struct.pack_into('<6iB2i', vtx, 106, 4, 33, 4, 69, 1, 77, 0, 0, 0)
        vtx[139:175] = original[98:134]
        vtx[175:183] = original[134:142]
        vtx[183:210] = original[142:169]
        model = parse_model(mdl, vvd, vtx)
        self.assertEqual(model.topology, ((0, 0, 4), (0, 0, 4)))
        self.assertEqual(model.models[0].faces,
                         ((2, 1, 0), (3, 1, 2), (6, 5, 4), (7, 5, 6)))

    def test_v49_standard_strip_groups(self):
        mdl, vvd, original = fixture()
        struct.pack_into('<i', mdl, 4, 49)
        vtx = bytearray(194)
        vtx[:73] = original[:73]
        struct.pack_into('<i', vtx, 64, 2)
        struct.pack_into('<6iB', vtx, 73, 4, 50, 4, 86, 1, 94, 0)
        struct.pack_into('<6iB', vtx, 98, 4, 25, 4, 61, 1, 69, 0)
        vtx[123:159] = original[98:134]
        vtx[159:167] = original[134:142]
        vtx[167:194] = original[142:169]
        model = parse_model(mdl, vvd, vtx)
        self.assertEqual(model.topology, ((0, 0, 4), (0, 0, 4)))
        self.assertEqual(model.models[0].faces,
                         ((2, 1, 0), (3, 1, 2), (6, 5, 4), (7, 5, 6)))

    def test_mismatched_checksum_is_rejected(self):
        mdl, vvd, vtx = fixture()
        struct.pack_into('<i', vtx, 16, 43)
        with self.assertRaisesRegex(ValueError, 'checksums'):
            parse_model(mdl, vvd, vtx)


if __name__ == '__main__':
    unittest.main()

