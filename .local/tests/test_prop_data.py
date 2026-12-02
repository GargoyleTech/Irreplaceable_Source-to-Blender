from pathlib import Path
import math
import struct
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'addon'))
from _support import ROOT as _ADDON_ROOT
from sbsp_unit.models.prop_data import static_props, parse_static_props, parse_vhv, match_vhv, source_rotation, decode_vhv_bgra


def static_fixture(version=6, *, model_id=0, skin=2, lighting_origin=(0, 0, 0)):
    name = b'models/props/test.mdl\0'.ljust(128, b'\0')
    prefix = struct.pack('<i', 1) + name + struct.pack('<iHi', 1, 12, 1)
    record = struct.pack('<6f3HBBi2f3f', 1, 2, 3, 10, 20, 30, model_id, 0, 1, 6, 0, skin,
                         0, 1000, *lighting_origin)
    stride = {4: 56, 5: 60, 6: 64, 9: 72}[version]
    return prefix + record.ljust(stride, b'\0')


def vhv_fixture(meshes=((0, bytes((10, 20, 30, 255, 50, 60, 70, 128))),), checksum=123):
    header = bytearray(40 + len(meshes) * 28)
    struct.pack_into('<6I', header, 0, 2, checksum, 4, 4, sum(len(data)//4 for _, data in meshes), len(meshes))
    for i, (lod, colors) in enumerate(meshes):
        struct.pack_into('<3I', header, 40 + 28 * i, lod, len(colors)//4, len(header))
        header.extend(colors)
    return bytes(header)


class StaticPropTests(unittest.TestCase):
    def test_compressed_game_lump_length_is_expanded_size(self):
        from sbsp_unit.bsp.bsp_lightmap_io import compress_lump
        from types import SimpleNamespace
        raw = static_fixture(version=6)
        compressed = compress_lump(raw)
        offset = 20
        table = struct.pack('<i4sHHii', 1, b'prps', 1, 6, offset, len(raw))
        document = SimpleNamespace(data=table + compressed + b'unrelated trailing BSP data',
                                   lump_bytes=lambda index: table)
        self.assertEqual(static_props(document)[0].model, 'models/props/test.mdl')
        stored_table = struct.pack('<i4sHHii', 1, b'prps', 1, 6, offset, len(compressed))
        stored = SimpleNamespace(data=stored_table + compressed, lump_bytes=lambda index: stored_table)
        self.assertEqual(static_props(stored)[0].model, 'models/props/test.mdl')
        bad_table = struct.pack('<i4sHHii', 1, b'prps', 1, 6, offset, len(raw) + 1)
        bad = SimpleNamespace(data=bad_table + compressed, lump_bytes=lambda index: bad_table)
        with self.assertRaisesRegex(ValueError, 'game-lump size'):
            static_props(bad)

    def test_supported_versions_and_identity(self):
        for version in (4, 5, 6, 9):
            with self.subTest(version=version):
                props = parse_static_props(static_fixture(version), version)
                self.assertEqual(len(props), 1)
                prop = props[0]
                self.assertEqual((prop.index, prop.model, prop.skin), (0, 'models/props/test.mdl', 2))
                self.assertEqual(prop.origin, (1, 2, 3))
                self.assertEqual(prop.angles, (10, 20, 30))
                self.assertEqual(prop.leaves, (12,))

    def test_invalid_model_truncation_and_layout(self):
        for raw, version in ((static_fixture(model_id=2), 6), (static_fixture()[:-1], 6),
                             (static_fixture(), 11), (b'\xff' * 4, 6)):
            with self.assertRaises(ValueError):
                parse_static_props(raw, version)

    def test_unused_lighting_origin_may_contain_uninitialized_nan(self):
        props = parse_static_props(static_fixture(lighting_origin=(float('nan'), 0, 0)), 6)
        self.assertTrue(math.isnan(props[0].lighting_origin[0]))

    def test_empty_map_has_no_props(self):
        self.assertEqual(parse_static_props(bytes(12), 5), [])

    def test_rotation_matches_source_pitch_yaw_roll(self):
        yaw = source_rotation((0, 90, 0))
        self.assertAlmostEqual(yaw[0][0], 0)
        self.assertAlmostEqual(yaw[1][0], 1)
        pitch = source_rotation((90, 0, 0))
        self.assertAlmostEqual(pitch[2][0], -1)
        roll = source_rotation((0, 0, 90))
        self.assertAlmostEqual(roll[2][1], 1)


class VhvTests(unittest.TestCase):
    def test_sdk_pc_static_light_overbright_and_gamma(self):
        # common_vs_fxc.h: DoLighting uses GammaToLinear(color * 2).
        # Byte 128 is approximately unit linear lighting, not 0.22.
        decoded = decode_vhv_bgra(bytes((0, 128, 255, 64)))
        self.assertAlmostEqual(decoded[0], 4.59479342, places=6)
        self.assertAlmostEqual(decoded[1], 1.00864780, places=6)
        self.assertEqual(decoded[2], 0.0)
        self.assertAlmostEqual(decoded[3], 64 / 255, places=7)

    def test_vrad_overbright_roundtrip_and_quantization(self):
        # VRAD's LinearToVertexLight applies gamma 1/2.2 then scales by 0.5.
        for linear in (0.01, 0.1, 0.25, 0.5, 1.0, 2.0, 3.0):
            encoded = round((linear ** (1 / 2.2)) * 0.5 * 255)
            decoded = decode_vhv_bgra(bytes((encoded, encoded, encoded, 255)))
            lower = max(0, (encoded - 0.5) * 2 / 255) ** 2.2
            upper = ((encoded + 0.5) * 2 / 255) ** 2.2
            self.assertGreaterEqual(linear, lower)
            self.assertLessEqual(linear, upper)
            self.assertLessEqual(abs(decoded[0] - linear), upper - lower)
            self.assertEqual(decoded[3], 1.0)
        self.assertEqual(list(decode_vhv_bgra(b'')), [])
        with self.assertRaises(ValueError):
            decode_vhv_bgra(b'abc')

    def test_checksum_is_metadata_and_preserves_original_bgra(self):
        for checksum in (123, 124, 0xffffffff):
            with self.subTest(checksum=checksum):
                lighting = parse_vhv(vhv_fixture(checksum=checksum))
                self.assertEqual(lighting.checksum, checksum)
                self.assertEqual(match_vhv(lighting, ((0, 0, 2),)),
                                 {0: bytes((10, 20, 30, 255, 50, 60, 70, 128))})

    def test_lod0_groups_are_concatenated_per_model_in_render_order(self):
        groups = ((0, b'aaaa' * 2), (0, b'bbbb'), (1, b'cccc'), (0, b'dddd'))
        lighting = parse_vhv(vhv_fixture(groups))
        colors = match_vhv(lighting, ((0, 0, 2), (0, 0, 1), (0, 1, 1), (1, 0, 1)))
        self.assertEqual(colors, {0: b'aaaaaaaabbbb', 1: b'dddd'})

    def test_equal_totals_do_not_hide_per_group_mismatch(self):
        lighting = parse_vhv(vhv_fixture(((0, b'aaaa' * 2), (0, b'bbbb'))))
        with self.assertRaisesRegex(ValueError, 'counts differ'):
            match_vhv(lighting, ((0, 0, 1), (0, 0, 2)))
        with self.assertRaises(ValueError):
            match_vhv(lighting, ((0, 1, 2), (0, 0, 1)))
        with self.assertRaises(ValueError):
            match_vhv(lighting, ((0, 0, 3),))

    def test_invalid_bounds_version_format_and_total_are_rejected(self):
        for offset, value in ((0, 1), (8, 0), (12, 12), (16, 999), (48, 4)):
            raw = bytearray(vhv_fixture()); struct.pack_into('<I', raw, offset, value)
            with self.subTest(offset=offset), self.assertRaises(ValueError):
                parse_vhv(raw)
        with self.assertRaises(ValueError):
            parse_vhv(vhv_fixture()[:-1])


if __name__ == '__main__':
    unittest.main()
