"""Numerical and byte-preservation tests; runnable without Blender."""

import hashlib
import math
from pathlib import Path
import random
import struct
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'addon'))
from _support import ROOT as _ADDON_ROOT
from sbsp_unit.lightmaps.lightmap_data import (
    LIGHTMAP_ROLES, RNM_BASIS, SURF_BUMPLIGHT, active_styles,
    build_lightmap_layout, decode_rgbexp32_block, encode_rgbexp32,
    evaluate_rnm, fingerprint_file, median_rgbexp32, patch_lightmap_blocks,
    fill_uncovered_luxels, pixel_digest, rnm_weights, source_bump_normals, source_tangent_frame,
)


def face(offset=4, size=(1, 0), styles=(0, 255, 255, 255), index=0, texinfo=0):
    return {"index": index, "lightofs": offset, "lm_size": size,
            "styles": styles, "texinfo": texinfo}


class CodecTests(unittest.TestCase):
    def test_signed_exponent_and_raw_brightness(self):
        pixels = decode_rgbexp32_block(bytes((128, 64, 32, 1, 255, 128, 0, 255)), 0, 2, 1)
        self.assertEqual(pixels[0], 128 / 255 * 2)
        self.assertGreater(pixels[0], 1.0)  # The previous importer compressed this to 0.8025.
        self.assertEqual(pixels[4], 0.5)
        self.assertEqual(pixels[7], 1.0)

    def test_encoder_preserves_high_values(self):
        original = [4.0, 2.0, 0.0, 1.0]
        encoded = encode_rgbexp32(original, 1, 1)
        self.assertEqual(encoded, bytes((255, 128, 0, 2)))
        decoded = decode_rgbexp32_block(encoded, 0, 1, 1)
        self.assertAlmostEqual(decoded[0], 4.0)
        self.assertLess(abs(decoded[1] - 2.0), 4.0 / 255)

    def test_black_and_subquantum_values(self):
        self.assertEqual(encode_rgbexp32((0, 0, 0, 1), 1, 1), bytes(4))
        self.assertEqual(encode_rgbexp32((1e-100, 0, 0, 1), 1, 1), bytes(4))
        self.assertEqual(decode_rgbexp32_block(bytes(4), 0, 1, 1), [0.0, 0.0, 0.0, 1.0])

    def test_encoder_edges_and_random_quantization(self):
        rng = random.Random(1827)
        for exponent in range(-128, 128):
            peak = math.ldexp(1.0, exponent)
            rgb = [peak, rng.random() * peak, rng.random() * peak, 1.0]
            decoded = decode_rgbexp32_block(encode_rgbexp32(rgb, 1, 1), 0, 1, 1)
            for before, after in zip(rgb[:3], decoded[:3]):
                self.assertLessEqual(abs(before - after), peak / 510 + peak * 1e-15)
        # log2-based exponent selection can overflow the mantissa immediately above a power of two.
        above_one = math.nextafter(1.0, math.inf)
        self.assertEqual(encode_rgbexp32((above_one, 0, 0, 1), 1, 1)[3], 1)

    def test_rejects_invalid_input_instead_of_padding_or_clipping(self):
        for bad in (math.inf, -math.inf, math.nan, -0.01, math.ldexp(1, 128)):
            with self.subTest(value=bad), self.assertRaises(ValueError):
                encode_rgbexp32((bad, 0, 0, 1), 1, 1)
        with self.assertRaises(ValueError):
            encode_rgbexp32((0, 0, 0, math.nan), 1, 1)
        for args in ((b"", 0, 1, 1), (bytes(8), -4, 1, 1), (bytes(8), 1, 1, 1),
                     (bytes(8), 0, 0, 1), (bytes(8), 0, 1.0, 1)):
            with self.subTest(args=args), self.assertRaises(ValueError):
                decode_rgbexp32_block(*args)
        with self.assertRaises(ValueError):
            encode_rgbexp32((1, 1, 1), 1, 1)


class CoverageTests(unittest.TestCase):
    def test_numpy_buffers_keep_the_same_dilation_and_hashes(self):
        try:
            import numpy as np
        except ImportError:
            self.skipTest('NumPy is supplied by Blender')
        pixels = [0, 0, 0, 1, 9, 9, 9, 0, 2, 4, 6, 1,
                  9, 9, 9, 0, 9, 9, 9, 0, 9, 9, 9, 0]
        expected, count = fill_uncovered_luxels(pixels, 3, 2)
        for dtype in ('float32', 'float64', '>f4'):
            values = np.array(pixels, dtype=dtype)
            actual, filled = fill_uncovered_luxels(values, 3, 2)
            self.assertEqual(actual, expected)
            self.assertEqual(filled, count)
            self.assertEqual(pixel_digest(values), pixel_digest(pixels))
        for values in ([math.inf, 0, 0, 1], [1e40, 0, 0, 1], [0, 0, 0]):
            with self.assertRaises(ValueError):
                pixel_digest(np.asarray(values, dtype=np.float64))

    def test_fills_clipped_polygon_and_retains_covered_black(self):
        pixels = [0, 0, 0, 1, 9, 9, 9, 0, 2, 4, 6, 1,
                  9, 9, 9, 0, 9, 9, 9, 0, 9, 9, 9, 0]
        result, count = fill_uncovered_luxels(pixels, 3, 2)
        self.assertEqual(count, 4)
        self.assertEqual(list(result[:4]), [0, 0, 0, 1])
        self.assertEqual(list(result[12:16]), [0, 0, 0, 1])
        self.assertEqual(list(result[20:24]), [2, 4, 6, 1])
        self.assertEqual(list(result[3::4]), [1] * 6)
        self.assertEqual(pixels[4:8], [9, 9, 9, 0])

    def test_single_row_column_and_fully_covered_images(self):
        for width, height in ((1, 5), (5, 1)):
            pixels = [0, 0, 0, 0] * 2 + [3, 2, 1, 1] + [0, 0, 0, 0] * 2
            result, count = fill_uncovered_luxels(pixels, width, height)
            self.assertEqual(list(result), [3, 2, 1, 1] * 5)
            self.assertEqual(count, 4)
        self.assertEqual(fill_uncovered_luxels([0, 0, 0, 1], 1, 1)[1], 0)

    def test_empty_coverage_and_invalid_data_fail_before_export(self):
        for pixels, message in (([0, 0, 0, 0] * 4, 'No luxels'),
                                ([math.nan, 0, 0, 1] * 4, 'invalid'),
                                ([-1, 0, 0, 1] * 4, 'invalid'),
                                ([0, 0, 0, 1], 'pixel count')):
            with self.subTest(message=message), self.assertRaisesRegex(ValueError, message):
                fill_uncovered_luxels(pixels, 2, 2)


class LayoutTests(unittest.TestCase):
    def test_style_major_directional_blocks_and_reverse_summary(self):
        group = build_lightmap_layout(
            [face(8, styles=(0, 7, 255, 255))], [{"flags": SURF_BUMPLIGHT}], 72)[8]
        self.assertEqual(group.styles, (0, 7))
        self.assertEqual(group.block_count, 4)
        self.assertEqual(group.block_bytes, 8)
        self.assertEqual(group.allocation_start, 0)
        self.assertEqual(group.sample_end, 72)
        self.assertEqual(group.summary_offset(0), 4)
        self.assertEqual(group.summary_offset(1), 0)
        for slot in range(2):
            for index, role in enumerate(LIGHTMAP_ROLES):
                self.assertEqual(group.range_for(slot, role), (8 + (slot * 4 + index) * 8, 8))

    def test_gap_is_not_interpreted_as_directional(self):
        groups = build_lightmap_layout([face(4), face(100, index=1)], [{"flags": 0}], 108)
        self.assertEqual(groups[4].block_count, 1)
        self.assertEqual(groups[4].sample_end, 12)
        with self.assertRaises(ValueError):
            groups[4].range_for(0, "rnm0")

    def test_shared_offsets_require_identical_metadata(self):
        groups = build_lightmap_layout([face(), face(index=8)], [{"flags": 0}], 12)
        self.assertEqual(groups[4].face_indices, (0, 8))
        for other in (face(size=(0, 1)), face(styles=(7, 255, 255, 255)), face(texinfo=1)):
            with self.subTest(other=other), self.assertRaises(ValueError):
                build_lightmap_layout([face(), other], [{"flags": 0}, {"flags": SURF_BUMPLIGHT}], 100)

    def test_overlap_including_prefix_is_rejected(self):
        # First group samples [4,12); second group's prefix [8,12) overlaps it.
        with self.assertRaises(ValueError):
            build_lightmap_layout([face(4), face(12, index=1)], [{"flags": 0}], 24)

    def test_bounds_styles_and_missing_texinfo_are_rejected(self):
        for item, size in ((face(0), 100), (face(4), 8), (face(-2), 100),
                           (face(2), 100), (face(texinfo=-1), 100),
                           (face(styles=(255, 255, 255, 255)), 100),
                           (face(size=(-1, 0)), 100)):
            with self.subTest(face=item), self.assertRaises(ValueError):
                build_lightmap_layout([item], [{"flags": 0}], size)
        with self.assertRaises(ValueError):
            build_lightmap_layout([], [], 3)
        self.assertEqual(build_lightmap_layout([face(-1, texinfo=-1)], [], 0), {})

    def test_style_sentinel_and_style_slot_validation(self):
        self.assertEqual(active_styles((0, 255, 7, 255)), (0,))
        self.assertEqual(active_styles((0, 7, 9, 11)), (0, 7, 9, 11))
        for styles in ((0,), (256, 255, 255, 255), (0.1, 255, 255, 255)):
            with self.assertRaises(ValueError):
                active_styles(styles)
        group = build_lightmap_layout([face()], [{"flags": 0}], 12)[4]
        self.assertTrue(group.is_static)
        for slot in (-1, 1, 0.5):
            with self.assertRaises(ValueError):
                group.range_for(slot, "base")


class PreservationTests(unittest.TestCase):
    def setUp(self):
        self.original = bytes(range(80))
        self.layout = build_lightmap_layout(
            [face(8, styles=(0, 7, 255, 255))], [{"flags": SURF_BUMPLIGHT}], len(self.original))

    def test_no_op_preserves_noncanonical_encoding_and_prefix(self):
        self.assertEqual(patch_lightmap_blocks(self.original, self.layout, {}), self.original)
        self.assertEqual(patch_lightmap_blocks(self.original, self.layout,
                                               {(8, 0, "base"): self.original[8:16]}), self.original)

    def test_base_change_only_affects_block_and_its_median(self):
        replacement = encode_rgbexp32((0, 3, 2, 1, 4, 1, 2, 1), 2, 1)
        result = patch_lightmap_blocks(self.original, self.layout, {(8, 0, "base"): replacement})
        self.assertEqual(result[:4], self.original[:4])  # Style 7's reverse summary.
        self.assertEqual(result[4:8], median_rgbexp32(replacement, 2, 1))
        self.assertEqual(result[8:16], replacement)
        self.assertEqual(result[16:], self.original[16:])  # Three RNM blocks, other style, tail.
        self.assertEqual(len(result), len(self.original))

    def test_median_is_upper_value_for_even_sample_count(self):
        replacement = encode_rgbexp32((0, 1, 2, 1, 4, 3, 2, 1), 2, 1)
        decoded = decode_rgbexp32_block(median_rgbexp32(replacement, 2, 1), 0, 1, 1)
        self.assertAlmostEqual(decoded[0], 4)
        self.assertLess(abs(decoded[1] - 3), 4 / 255)

    def test_nonbase_change_retains_all_summary_samples(self):
        result = patch_lightmap_blocks(self.original, self.layout, {(8, 1, "rnm2"): bytes(8)})
        self.assertEqual(result[:64], self.original[:64])
        self.assertEqual(result[64:72], bytes(8))
        self.assertEqual(result[72:], self.original[72:])

    def test_unsafe_replacement_is_rejected_before_any_mutation(self):
        for replacement in ({(99, 0, "base"): bytes(8)}, {(8, 0, "base"): bytes(4)},
                            {(8, 2, "base"): bytes(8)}, {(8, 0, "other"): bytes(8)},
                            {(8, 0, "base"): [0] * 8}):
            with self.subTest(replacement=replacement), self.assertRaises(ValueError):
                patch_lightmap_blocks(self.original, self.layout, replacement)
        self.assertEqual(self.original, bytes(range(80)))


class ProvenanceTests(unittest.TestCase):
    def test_file_digest_is_content_based(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "map.bsp"
            path.write_bytes(b"example BSP content")
            self.assertEqual(fingerprint_file(path), hashlib.sha256(path.read_bytes()).hexdigest())

    def test_pixels_digest_survives_float32_storage(self):
        pixels = [1.003921568627451, 0.1, 0.0, 1.0]
        stored = struct.unpack("<4f", struct.pack("<4f", *pixels))
        self.assertEqual(pixel_digest(pixels), pixel_digest(stored))
        changed = list(stored)
        changed[0] = 2.0
        self.assertNotEqual(pixel_digest(stored), pixel_digest(changed))
        with self.assertRaises(ValueError):
            pixel_digest([math.nan, 0, 0, 1])

    def test_pixel_digest_chunk_boundaries_and_generators(self):
        for count in (0, 4, 16380, 16384, 16388, 32772):
            pixels = [0.1, -0.0, 2.0, 1.0] * (count // 4)
            expected = hashlib.sha256(b''.join(struct.pack('<f', v) for v in pixels)).hexdigest()
            self.assertEqual(pixel_digest(iter(pixels)), expected)
        for pixels in ([0.0] * 16385, [1e40, 0, 0, 1], [math.inf, 0, 0, 1]):
            with self.assertRaises(ValueError):
                pixel_digest(pixels)


class RNMTests(unittest.TestCase):
    def assertVectorClose(self, left, right, places=6):
        for a, b in zip(left, right):
            self.assertAlmostEqual(a, b, places=places)

    def test_flat_normal_is_equal_weight_and_basis_normals_select_channels(self):
        self.assertVectorClose(rnm_weights((0, 0, 1)), (1 / 3, 1 / 3, 1 / 3))
        colors = ((3, 0, 0), (0, 3, 0), (0, 0, 3))
        self.assertVectorClose(evaluate_rnm((0, 0, 1), colors), (1, 1, 1))
        for index, normal in enumerate(RNM_BASIS):
            self.assertVectorClose(evaluate_rnm(normal, colors), colors[index])
        self.assertEqual(rnm_weights((0, 0, -1)), (0, 0, 0))

    def test_standard_frame_and_scaled_texture_axes(self):
        expected = ((1, 0, 0), (0, 1, 0), (0, 0, 1))
        actual = source_tangent_frame((2, 0, 0, 50), (0, 0.5, 0, -2), (0, 0, 1))
        for actual_axis, expected_axis in zip(actual, expected):
            self.assertVectorClose(actual_axis, expected_axis)
        for actual_normal, local in zip(source_bump_normals((1, 0, 0), (0, 1, 0), (0, 0, 1)), RNM_BASIS):
            self.assertVectorClose(actual_normal, local)

    def test_mirrored_v_swaps_rnm1_and_rnm2_but_not_rnm0(self):
        normals = source_bump_normals((1, 0, 0), (0, -1, 0), (0, 0, 1))
        self.assertVectorClose(normals[0], RNM_BASIS[0])
        self.assertVectorClose(normals[1], RNM_BASIS[2])
        self.assertVectorClose(normals[2], RNM_BASIS[1])

    def test_rotated_texture_u_rotates_frame(self):
        rotated = source_bump_normals((0, 1, 0), (-1, 0, 0), (0, 0, 1))
        for actual, basis in zip(rotated, RNM_BASIS):
            self.assertVectorClose(actual, (-basis[1], basis[0], basis[2]))

    def test_invalid_vectors_fail_explicitly(self):
        for axes in (((0, 0, 0), (0, 1, 0)), ((1, 0, 0), (1, 0, 0)),
                     ((0, 0, 1), (0, 1, 0))):
            with self.assertRaises(ValueError):
                source_tangent_frame(*axes, (0, 0, 1))
        with self.assertRaises(ValueError):
            rnm_weights((0, 0, 0))
        with self.assertRaises(ValueError):
            evaluate_rnm((0, 0, 1), [(1, 1, 1)])


if __name__ == "__main__":
    unittest.main()
