"""PPL storage, linear mip filtering, LOD traversal and pak preservation."""
import io
from pathlib import Path
import struct
import sys
import unittest
import zipfile

import numpy as np

ROOT = Path(__file__).resolve().parents[2] / 'addon'
sys.path.insert(0, str(ROOT))
from _support import ROOT as _ADDON_ROOT
from sbsp_unit.models.prop_data import PplLighting, PplMesh, parse_ppl
from sbsp_unit.models.ppl_data import build_ppl, encode_ppl_mips, ppl_uv_tiles, shared_lod0_groups
from sbsp_unit.bsp import bsp_lightmap_io as storage
from sbsp_unit.models.mdl_mesh import parse_model
from test_mdl_mesh import fixture as model_fixture
from test_bsp_lightmap_io import fixture as bsp_fixture


def two_lod_model():
    mdl, vvd, old = model_fixture()
    struct.pack_into('<I', mdl, 152, 0x10)
    # Two LOD tables point to the same valid strip data, retaining global indices.
    vtx = old[:64] + bytearray(12) + old[64:]
    struct.pack_into('<i', vtx, 20, 2)
    struct.pack_into('<i', vtx, 44, 2)
    struct.pack_into('<2if', vtx, 52, 1, 24, 0)
    struct.pack_into('<2if', vtx, 64, 1, 12, 10)
    for i, (x, y) in enumerate(((1, -1), (1, 1), (-1, -1), (-1, 1))):
        struct.pack_into('<8f', vvd, 88 + i*48 + 16, x, y, 0, 0, 0, 1, (x+1)/2, (1-y)/2)
    return bytes(mdl), bytes(vvd), bytes(vtx)


def ppl_fixture(width=8, height=8):
    mips = encode_ppl_mips(np.tile((.2, .1, .05, 1), width*height), width, height)
    return build_ppl(PplLighting(42, 'BGRA8888', tuple(PplMesh(lod, width, height, mips) for lod in (0, 1))))


def map_fixture(prop_count=1):
    output = io.BytesIO()
    with zipfile.ZipFile(output, 'w') as archive:
        archive.comment = b'keep pak comment'
        for index in range(prop_count):
            archive.writestr(f'texelslighting_{index}.ppl', ppl_fixture())
        archive.writestr('unrelated.txt', b'keep unrelated bytes', compress_type=zipfile.ZIP_DEFLATED)
        for extension, payload in zip(('.mdl', '.vvd', '.dx90.vtx'), two_lod_model()):
            archive.writestr('models/props/test' + extension, payload)
    document = storage.parse_document(bsp_fixture())
    return storage._build_lump_copy(document, {40: output.getvalue()})


class PplTests(unittest.TestCase):
    def test_lod0_reuse_requires_one_base_and_a_complete_matching_lod(self):
        lighting = parse_ppl(ppl_fixture())
        base, lower = lighting.meshes
        changed_mip = PplMesh(1, 8, 8, (*lower.mips[:-1], bytes(4)))
        other_lod = PplMesh(2, 8, 8, base.mips)
        self.assertEqual(shared_lod0_groups(lighting), {1: 0})
        self.assertEqual(shared_lod0_groups(
            PplLighting(42, lighting.format, (base, lower, changed_mip, other_lod))), {3: 0})
        self.assertEqual(shared_lod0_groups(PplLighting(42, lighting.format, (base, base, lower))), {})

    def test_wrapped_uv_tiles_keep_boundaries_and_negative_islands(self):
        quad = ((0, 0), (1, 0), (1, 1), (0, 1))
        def triangles(points):
            return (tuple(points[i] for i in (0, 1, 2)), tuple(points[i] for i in (0, 2, 3)))
        self.assertEqual(ppl_uv_tiles(triangles(quad)), {(0, 0)})
        translated = [(u-3, v+7) for u, v in quad]
        self.assertEqual(ppl_uv_tiles(triangles(translated)), {(-3, 7)})
        crossing = [(u-.25, v-.5) for u, v in quad]
        self.assertEqual(ppl_uv_tiles(triangles(crossing)), {(-1, -1), (0, -1), (-1, 0), (0, 0)})
        repeated = [(u*2, v) for u, v in quad]
        self.assertEqual(ppl_uv_tiles(triangles(repeated)), {(0, 0), (1, 0)})
        # The bounding box includes (1,1), but this triangle does not occupy it.
        self.assertEqual(ppl_uv_tiles([((0, 0), (2, 0), (0, 2))]), {(0, 0), (1, 0), (0, 1)})

    def test_layout_alignment_and_mip_order(self):
        payload = ppl_fixture()
        lighting = parse_ppl(payload)
        self.assertEqual([mesh.lod for mesh in lighting.meshes], [0, 1])
        self.assertEqual([len(mip) for mip in lighting.meshes[0].mips], [256, 64, 16, 4])
        self.assertEqual(len(payload) % 512, 0)
        self.assertEqual(struct.unpack_from('<I', payload, 36)[0] % 512, 0)
        self.assertEqual(build_ppl(lighting), payload)

    def test_source_transfer_orientation_and_linear_mips(self):
        # Blender bottom row black, top row HDR red. First disk row must be red.
        pixels = (0, 0, 0, 1, 4, 0, 0, 1)
        fine, coarse = encode_ppl_mips(pixels, 1, 2)
        self.assertEqual(fine, bytes((0, 0, 239, 255, 0, 0, 0, 255)))
        self.assertEqual(coarse, bytes((0, 0, 175, 255)))  # linear mean = 2, not encoded mean
        self.assertEqual(encode_ppl_mips(pixels, 1, 2, format_name='RGB888'),
                         (bytes((239, 0, 0, 0, 0, 0)), bytes((175, 0, 0))))
        self.assertEqual(encode_ppl_mips((-1, 100, 1, 1), 1, 1)[0], bytes((128, 255, 0, 255)))
        with self.assertRaises(ValueError):
            encode_ppl_mips((float('nan'), 0, 0, 1), 1, 1)

    def test_odd_size_mips_include_edges(self):
        pixels = np.tile((0., 0., 0., 1.), 3)
        pixels[-4] = 3
        self.assertEqual(encode_ppl_mips(pixels, 3, 1)[-1], bytes((0, 0, 128, 255)))

    def test_requested_lod_preserves_strip_group_identity(self):
        first, second = (parse_model(*two_lod_model(), lod=lod) for lod in (0, 1))
        self.assertEqual(first.topology, second.topology)
        self.assertEqual(first.models[0].face_groups, (0, 0))
        self.assertEqual(second.models[0].face_groups, (1, 1))
        self.assertEqual(first.models[0].faces, second.models[0].faces)

    def test_pak_replacement_preserves_other_data(self):
        doc = storage.parse_document(map_fixture())
        payload = storage.build_pakfile_copy(doc, {'texelslighting_0.ppl': ppl_fixture(4, 4)})
        result = storage.parse_document(payload)
        for index in range(64):
            if index != 40:
                self.assertEqual(doc.lump_bytes(index), result.lump_bytes(index))
        with zipfile.ZipFile(io.BytesIO(result.lump_bytes(40))) as archive:
            self.assertEqual(archive.read('unrelated.txt'), b'keep unrelated bytes')
            self.assertEqual(archive.comment, b'keep pak comment')
            self.assertEqual(archive.read('texelslighting_0.ppl'), ppl_fixture(4, 4))
        with self.assertRaises(ValueError):
            storage.build_pakfile_copy(doc, {'texelslighting_123.ppl': ppl_fixture()})


if __name__ == '__main__':
    unittest.main()
