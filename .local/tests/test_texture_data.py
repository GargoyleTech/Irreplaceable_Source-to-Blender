from pathlib import Path
import struct
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'addon'))
from _support import ROOT as _ADDON_ROOT
from sbsp_unit.assets.texture_data import (parse_keyvalues, read_vmt, asset_path, material_reference, wrap_dds,
                          stored_vtf_mips, stored_vtf_cubemap_mips)


class VmtTests(unittest.TestCase):
    def test_root_values_comments_mixed_case_and_proxies(self):
        shader, values = parse_keyvalues('''"LightmappedGeneric" {
            // "$basetexture" "wrong"
            "$BaseTexture" "Concrete/floor" /* "$bumpmap" "wrong" */
            Proxies { Dummy { "$basetexture" "also_wrong" } }
            "$bumpmap" Concrete/floor_normal
            "$basetexture" windows/floor [$WIN32]
            "$basetexture" console/floor [$X360]
        }''')
        self.assertEqual(shader, 'lightmappedgeneric')
        self.assertEqual(values['$basetexture'], 'windows/floor')
        self.assertEqual(values['$bumpmap'], 'Concrete/floor_normal')

    def test_patch_inherits_insert_replace_and_case_insensitive_assets(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'BASE.vmt').write_text('LightmappedGeneric { $basetexture first $bumpmap normal }')
            (root / 'patch.vmt').write_text('Patch { include "materials/base.vmt" insert { $basetexture ignored } replace { $basetexture second } }')
            shader, values = read_vmt(root / 'patch.vmt', root)
            self.assertEqual(shader, 'lightmappedgeneric')
            self.assertEqual(values['$basetexture'], 'second')
            self.assertEqual(values['$bumpmap'], 'normal')

    def test_cyclic_include_and_unsafe_paths_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'loop.vmt'
            path.write_text('Patch { include loop }')
            with self.assertRaisesRegex(ValueError, 'Cyclic'):
                read_vmt(path, directory)
            for name in ('../outside', 'C:/outside', 'folder/../../outside',
                         'materials/folder/../../outside', 'folder/..', '/', '/materials/',
                         '/../../outside', '/materials/../outside', '/C:/outside',
                         '//server/share/outside', r'\\server\share\outside'):
                with self.subTest(name=name), self.assertRaises(ValueError):
                    asset_path(directory, name, '.vtf')

    def test_source_root_relative_paths_stay_in_materials(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            target = root / 'models' / 'props_medieval' / 'fort_wall.vmt'
            target.parent.mkdir(parents=True)
            target.write_text('VertexLitGeneric { $basetexture models/props_medieval/fort_wall.vtf }')
            for reference in ('/models/props_medieval/fort_wall',
                              r'\models\props_medieval\fort_wall.vmt',
                              '/MATERIALS/models/props_medieval/FORT_WALL.VMT',
                              '/models/props_forest/../props_medieval/fort_wall'):
                with self.subTest(reference=reference):
                    self.assertEqual(asset_path(root, reference, '.vmt'), target)
                    self.assertEqual(material_reference(reference, '.vmt').lower(),
                                     'models/props_medieval/fort_wall.vmt')
            patch = root / 'patch.vmt'
            patch.write_text('Patch { include /materials/models/props_medieval/fort_wall.vmt }')
            shader, values = read_vmt(patch, root)
            self.assertEqual(shader, 'vertexlitgeneric')
            self.assertEqual(values['$basetexture'], 'models/props_medieval/fort_wall.vtf')

    def test_parent_components_are_allowed_only_inside_materials(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'models' / 'props_forest').mkdir(parents=True)
            target = root / 'models' / 'props_forest' / 'train_gate001_forest.vmt'
            target.write_text('VertexLitGeneric {}')
            for reference in ('models/props_trainyard/../props_forest/train_gate001_forest',
                              r'MATERIALS\models\props_trainyard\..\props_forest\TRAIN_GATE001_FOREST.VMT'):
                with self.subTest(reference=reference):
                    self.assertEqual(asset_path(root, reference, '.vmt'), target)
                    self.assertEqual(material_reference(reference, '.vmt').lower(),
                                     'models/props_forest/train_gate001_forest.vmt')

    def test_malformed_blocks_rejected(self):
        for value in ('Shader { $basetexture }', 'Shader { key value', '{}', 'Shader { a b } Other {}'):
            with self.subTest(value=value), self.assertRaises(ValueError):
                parse_keyvalues(value)


def vtf_fixture(*, resources=False, frames=1):
    """8x8 DXT1: four mips with unique per-level, per-frame bytes."""
    header = bytearray(88 if resources else 80)
    header[:4] = b'VTF\0'
    struct.pack_into('<3I', header, 4, 7, 3 if resources else 2, len(header))
    struct.pack_into('<HHIH', header, 16, 8, 8, 0, frames)
    struct.pack_into('<I', header, 52, 13)
    header[56] = 4
    struct.pack_into('<i', header, 57, -1)
    struct.pack_into('<H', header, 63, 1)
    if resources:
        struct.pack_into('<I', header, 68, 1)
        header[80:84] = b'\x30\0\0\0'
        struct.pack_into('<I', header, 84, len(header))
    mips = [bytes([mip + 1]) * size for mip, size in enumerate((32, 8, 8, 8))]
    body = b''.join(mips[mip] if frame == 0 else bytes([90]) * len(mips[mip])
                    for mip in range(3, -1, -1) for frame in range(frames))
    return bytes(header) + body, mips


class DdsTests(unittest.TestCase):
    def test_wrap_preserves_exact_payload_and_mip_order(self):
        source, original = vtf_fixture()
        width, height, mips = stored_vtf_mips(source, 'DXT1')
        self.assertEqual(mips, original)
        dds = wrap_dds(width, height, 'DXT1', mips)
        self.assertEqual(dds[:4], b'DDS ')
        self.assertEqual(struct.unpack_from('<2I', dds, 12), (8, 8))
        self.assertEqual(struct.unpack_from('<I', dds, 28)[0], 4)
        self.assertEqual(dds[84:88], b'DXT1')
        self.assertEqual(dds[128:], b''.join(original))

    def test_resource_directory_and_animation_first_frame(self):
        source, original = vtf_fixture(resources=True, frames=3)
        self.assertEqual(stored_vtf_mips(source, 'DXT1')[2], original)

    def test_cubemap_mips_faces_and_animation_order(self):
        source, _ = vtf_fixture(resources=True, frames=2)
        header = bytearray(source[:88])
        struct.pack_into('<I', header, 20, 0x4000)
        sizes = (32, 8, 8, 8)
        for count in (6, 7):
            expected = [[bytes([face * 10 + mip]) * sizes[mip] for mip in range(4)] for face in range(count)]
            body = b''.join(expected[face][mip] if frame == 0 else b'Z' * sizes[mip]
                            for mip in range(3, -1, -1) for frame in range(2) for face in range(count))
            cube = bytes(header) + body
            self.assertEqual(stored_vtf_cubemap_mips(cube, 'DXT1', count), (8, 8, expected))
            with self.assertRaises(ValueError):
                stored_vtf_mips(cube, 'DXT1')
            with self.assertRaises(ValueError):
                stored_vtf_cubemap_mips(cube[:-1], 'DXT1', count)
        with self.assertRaises(ValueError):
            stored_vtf_cubemap_mips(cube, 'DXT1', 5)

    def test_partial_compression_blocks_and_rgba_masks(self):
        dds = wrap_dds(5, 3, 'DXT5', [bytes(32), bytes(16), bytes(16)])
        self.assertEqual(len(dds), 128 + 64)
        rgba = wrap_dds(2, 2, 'RGBA8888', [bytes(16)])
        self.assertEqual(struct.unpack_from('<5I', rgba, 88), (32, 0xff, 0xff00, 0xff0000, 0xff000000))

    def test_truncated_resource_and_mips_fail(self):
        source, _ = vtf_fixture(resources=True)
        with self.assertRaises(ValueError):
            stored_vtf_mips(source[:-1], 'DXT1')
        bad = bytearray(source); struct.pack_into('<I', bad, 84, 1)
        with self.assertRaises(ValueError):
            stored_vtf_mips(bad, 'DXT1')
        with self.assertRaises(ValueError):
            wrap_dds(8, 8, 'DXT1', [b'too short'])
        with self.assertRaises(ValueError):
            wrap_dds(8, 8, 'UNKNOWN', [bytes(32)])


if __name__ == '__main__':
    unittest.main()
