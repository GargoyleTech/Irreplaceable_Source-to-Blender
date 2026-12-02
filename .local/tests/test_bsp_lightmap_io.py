"""Synthetic byte fixtures; no game assets or Blender installation required."""

from pathlib import Path
import struct
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'addon'))
from _support import ROOT as _ADDON_ROOT
from sbsp_unit.bsp import bsp_lightmap_io as storage


def face_bytes(lightofs=8, styles=(0, 255, 255, 255), texinfo=0, size=(1, 1), mins=(0, 0)):
    return struct.pack(
        "<HBBihhhh4Bif2i2iiHHI",
        0, 0, 1, 0, 4, texinfo, -1, -1, *styles, lightofs, 4.0,
        *mins, *size, -1, 0, 0, 0,
    )


def fixture(*, compressed=False, ldr=True, hdr=False, bump=False,
            face_version=1, light_version=1, bsp_version=20, size=(1, 1), mins=(0, 0)):
    """One group in each selected mode, plus opaque unrelated payloads."""
    result = bytearray(storage.HEADER_SIZE)
    result[:4] = b"VBSP"
    struct.pack_into("<i", result, 4, bsp_version)
    struct.pack_into("<i", result, storage.HEADER_SIZE - 4, 42)

    def add(index, data, version=0, use_compression=False):
        result.extend(b"\xA5" * (-len(result) % 4))
        offset = len(result)
        encoded = storage.compress_lump(data) if use_compression else data
        result.extend(encoded)
        struct.pack_into("<iiiI", result, 8 + index * 16,
                         offset, len(encoded), version,
                         len(data) if use_compression else 0)

    texinfo = struct.pack("<16fii", 1, 0, 0, 0, 0, 1, 0, 0,
                          1, 0, 0, 0, 0, 1, 0, 0, 0x800 if bump else 0, 0)
    add(0, b'{ "classname" "worldspawn" }\0')
    add(6, texinfo)
    sample_count = (size[0] + 1) * (size[1] + 1) * (4 if bump else 1)
    samples = b"".join(bytes((40 + k % 100, 70, 100, 0)) for k in range(sample_count))
    # Retain non-sample gaps and the stored per-style summary prefix.
    lighting = b"GAP!" + bytes((45, 75, 105, 0)) + samples + b"TAIL"
    if ldr:
        add(7, face_bytes(size=size, mins=mins), face_version, compressed)
        add(8, lighting, light_version, compressed)
    if hdr:
        add(58, face_bytes(size=size, mins=mins), face_version, compressed)
        hdr_lighting = lighting[:8] + bytes((250, 2, 3, 1)) + lighting[12:]
        add(53, hdr_lighting, light_version, compressed)
    add(40, b"opaque-pak-data\0do-not-repack")
    result.extend(b"TRAILING FILE DATA")
    return bytes(result)


class ReadingTests(unittest.TestCase):
    def test_standard_sfm_version21_uses_same_layout(self):
        doc = storage.parse_document(fixture(bsp_version=21, hdr=True, bump=True))
        self.assertEqual((doc.version, doc.mode, doc.layout[8].block_count), (21, 'HDR', 4))

    def test_reads_sdk_versions_and_face_metadata(self):
        doc = storage.parse_document(fixture(bump=True))
        self.assertEqual((doc.version, doc.mode), (20, "LDR"))
        self.assertEqual((doc.face_lump_index, doc.lighting_lump_index), (7, 8))
        self.assertEqual(doc.faces[0]["styles"], (0, 255, 255, 255))
        self.assertEqual(doc.faces[0]["lm_size"], (1, 1))
        self.assertEqual(doc.layout[8].block_count, 4)
        self.assertEqual(doc.texinfos[0]["texU"], (1, 0, 0, 0))

    def test_auto_prefers_matching_hdr_pair_and_explicit_ldr_works(self):
        data = fixture(hdr=True)
        hdr = storage.parse_document(data)
        ldr = storage.parse_document(data, lighting_mode="LDR")
        self.assertEqual(hdr.mode, "HDR")
        self.assertEqual((hdr.face_lump_index, hdr.lighting_lump_index), (58, 53))
        self.assertNotEqual(hdr.lighting, ldr.lighting)
        self.assertEqual(storage.parse_document(fixture(ldr=False, hdr=True)).mode, "HDR")

    def test_rejects_hdr_without_matching_faces(self):
        data = bytearray(fixture(hdr=True))
        struct.pack_into("<iiiI", data, 8 + 58 * 16, 0, 0, 0, 0)
        with self.assertRaisesRegex(ValueError, "matching HDR FACES"):
            storage.parse_document(data)
        # An explicit valid LDR edit can preserve unsupported HDR data intact.
        self.assertEqual(storage.parse_document(data, lighting_mode="LDR").mode, "LDR")

    def test_rejects_unsupported_versions_and_partial_records(self):
        for kwargs in ({"bsp_version": 22}, {"face_version": 0}, {"light_version": 2}):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                storage.parse_document(fixture(**kwargs))
        data = bytearray(fixture())
        length = struct.unpack_from("<i", data, 8 + 7 * 16 + 4)[0]
        struct.pack_into("<i", data, 8 + 7 * 16 + 4, length - 1)
        with self.assertRaisesRegex(ValueError, "multiple of 56"):
            storage.parse_document(data)

    def test_rejects_truncation_and_overlapping_lumps(self):
        data = fixture()
        with self.assertRaises(ValueError):
            storage.parse_document(data[:100])
        doc = storage.parse_document(data)
        bad = bytearray(data)
        struct.pack_into("<i", bad, 8 + 8 * 16, doc.lumps[7]["ofs"] + 4)
        with self.assertRaisesRegex(ValueError, "Overlapping"):
            storage.parse_document(bad)
        bad = bytearray(data)
        struct.pack_into("<i", bad, 8 + 8 * 16, len(data) - 1)
        with self.assertRaisesRegex(ValueError, "outside"):
            storage.parse_document(bad)

    def test_source_lzma_rejects_bad_size_or_truncation(self):
        data = fixture(compressed=True)
        doc = storage.parse_document(data)
        start = doc.lumps[8]["ofs"]
        for offset, value in ((start + 4, 999), (start + 8, 999)):
            bad = bytearray(data)
            struct.pack_into("<I", bad, offset, value)
            with self.assertRaises(ValueError):
                storage.parse_document(bad)
        bad = bytearray(data)
        bad[start:start + 4] = b"NOPE"
        with self.assertRaisesRegex(ValueError, "LZMA header"):
            storage.parse_document(bad)

    def test_source_lzma_without_end_marker_uses_declared_size(self):
        # A markerless Source/LZMA stream containing the integer 3.
        source = bytes.fromhex('4c5a4d4104000000080000005d000000010001803896c40000')
        self.assertEqual(storage.decompress_lump(source, 4), b'\x03\0\0\0')
        for bad in (source[:-1], source + b'\0'):
            with self.assertRaises(ValueError):
                storage.decompress_lump(bad, 4)


class CopyTests(unittest.TestCase):
    def test_resized_bump_face_rebuilds_selected_mode_and_reuses_material_axes(self):
        doc = storage.parse_document(fixture(compressed=True, ldr=True, hdr=True, bump=True))
        remap = storage.brush_lightmap_remap(doc, 8)
        self.assertEqual(remap.size, (3, 3))
        blocks = {(8, 0, role): bytes((70 + i, 90, 120, 0)) * 9
                  for i, role in enumerate(storage.LIGHTMAP_ROLES)}
        checked = storage.parse_document(storage.build_remapped_bsp_copy(doc, blocks, {8: remap}))
        group = checked.layout[checked.faces[0]["lightofs"]]
        self.assertEqual((group.width, group.height), (3, 3))
        self.assertEqual(checked.texinfos[1]["texU"], doc.texinfos[0]["texU"])
        self.assertEqual(checked.texinfos[1]["lmU"], (2, 0, 0, 0))
        self.assertEqual(checked.texinfos[0], doc.texinfos[0])
        self.assertEqual(checked.lump_bytes(storage.LUMP_FACES), doc.lump_bytes(storage.LUMP_FACES))
        self.assertEqual(checked.lump_bytes(storage.LUMP_LIGHTING), doc.lump_bytes(storage.LUMP_LIGHTING))
        self.assertEqual(checked.lighting[:4], b"GAP!")
        self.assertEqual(checked.lighting[-4:], b"TAIL")
        for (_, slot, role), block in blocks.items():
            offset, length = group.range_for(slot, role)
            self.assertEqual(checked.lighting[offset:offset + length], block)

    def test_resized_grid_caps_the_longest_axis_and_keeps_flipped_uvs_aligned(self):
        from sbsp_unit.lightmaps.lightmap_data import remapped_uv_transform

        doc = storage.parse_document(fixture(size=(25, 9), mins=(-13, 7)))
        remap = storage.brush_lightmap_remap(doc, 8)
        self.assertEqual(remap.size, (35, 14))
        scale, offset = remapped_uv_transform((26, 10), remap.size, remap.scale, flip_v=True)
        old_u, old_v = (4.5 / 26, 1 - 6.5 / 10)
        self.assertAlmostEqual(old_u * scale[0] + offset[0], (4 * remap.scale + .5) / 35)
        self.assertAlmostEqual(old_v * scale[1] + offset[1], 1 - (6 * remap.scale + .5) / 14)
        capped = storage.parse_document(fixture(size=(34, 9)))
        self.assertIsNone(storage.brush_lightmap_remap(capped, 8))

    def test_noop_is_entire_file_identical_in_both_compression_modes(self):
        for compressed in (False, True):
            with self.subTest(compressed=compressed):
                original = fixture(compressed=compressed, hdr=True, bump=True)
                doc = storage.parse_document(original)
                self.assertEqual(storage.build_bsp_copy(doc, doc.lighting), original)

    def test_plain_patch_changes_only_requested_lighting_bytes(self):
        original = fixture(hdr=True, bump=True)
        doc = storage.parse_document(original, lighting_mode="LDR")
        light = bytearray(doc.lighting)
        light[8:12] = bytes((255, 0, 0, 1))
        output = storage.build_bsp_copy(doc, light)
        start = doc.lumps[8]["ofs"] + 8
        self.assertEqual(output[:start], original[:start])
        self.assertEqual(output[start + 4:], original[start + 4:])
        result = storage.parse_document(output, lighting_mode="LDR")
        self.assertEqual(result.lumps, doc.lumps)
        self.assertEqual(result.lump_bytes(53), doc.lump_bytes(53))
        self.assertEqual(result.lighting[:8], doc.lighting[:8])
        self.assertEqual(result.lighting[12:], doc.lighting[12:])

    def test_compressed_patch_replaces_payload_and_preserves_other_lumps(self):
        original = fixture(compressed=True, hdr=True, bump=True)
        doc = storage.parse_document(original)
        light = bytearray(doc.lighting)
        light[8:12] = bytes((99, 21, 7, 3))
        output = storage.build_bsp_copy(doc, light)
        checked = storage.parse_document(output)
        self.assertEqual(checked.lumps[53]["ofs"], doc.lumps[53]["ofs"])
        self.assertEqual(checked.lumps[53]["ofs"] % 4, 0)
        self.assertEqual(checked.lighting, light)
        old = doc.lumps[53]
        old_payload = original[old['ofs']:old['ofs'] + old['length']]
        self.assertNotIn(old_payload, output)
        self.assertTrue(output.endswith(b'TRAILING FILE DATA'))
        for index in (0, 6, 7, 8, 40, 58):
            self.assertEqual(checked.lump_bytes(index), doc.lump_bytes(index))

    def test_game_lump_offsets_move_with_their_data(self):
        for before in (False, True):
            with self.subTest(game_directory_before_lighting=before):
                original = bytearray(fixture(compressed=True, bump=True))
                original_doc = storage.parse_document(original)
                position = storage.HEADER_SIZE if before else len(original)
                payload = storage.compress_lump(b'game data' * 20)
                size = 4 + 2 * 16 + len(payload)
                size += -size % 4
                original[position:position] = bytes(size)
                if before:
                    for index, item in enumerate(original_doc.lumps):
                        if item['ofs'] >= position:
                            struct.pack_into('<i', original, 8 + index * 16, item['ofs'] + size)
                struct.pack_into('<iiiI', original, 8 + 35 * 16, position, size, 0, 0)
                struct.pack_into('<i', original, position, 2)
                data_offset = position + 36
                struct.pack_into('<4sHHii', original, position + 4, b'prps', 1, 4, data_offset, 180)
                struct.pack_into('<4sHHii', original, position + 20, bytes(4), 0, 0, data_offset + len(payload), 0)
                original[data_offset:data_offset + len(payload)] = payload
                doc = storage.parse_document(original)
                light = bytes((i * 73 + 19) % 256 for i in range(len(doc.lighting)))
                output = storage.build_bsp_copy(doc, light)
                checked = storage.parse_document(output)
                delta = len(output) - len(original)
                self.assertNotEqual(delta, 0)
                new_game = checked.lumps[35]['ofs']
                new_offset, expanded = struct.unpack_from('<ii', output, new_game + 12)
                self.assertEqual(new_offset, data_offset + (0 if before else delta))
                self.assertEqual(expanded, 180)
                self.assertEqual(output[new_offset:new_offset + len(payload)], payload)
                terminal = struct.unpack_from('<i', output, new_game + 28)[0]
                self.assertEqual(terminal, new_offset + len(payload))

    def test_relocation_rejects_invalid_game_directory(self):
        data = bytearray(fixture(compressed=True, bump=True))
        offset = len(data)
        data.extend(struct.pack('<i', 100))
        struct.pack_into('<iiiI', data, 8 + 35 * 16, offset, 4, 0, 0)
        doc = storage.parse_document(data)
        light = bytes((i * 73 + 19) % 256 for i in range(len(doc.lighting)))
        with self.assertRaisesRegex(ValueError, 'game-lump directory'):
            storage.build_bsp_copy(doc, light)

    def test_smaller_compressed_payload_removes_old_bytes(self):
        doc = storage.parse_document(fixture(compressed=True, bump=True))
        varied = bytes((i * 73 + 19) % 256 for i in range(len(doc.lighting)))
        expanded = storage.parse_document(storage.build_bsp_copy(doc, varied))
        output = storage.build_bsp_copy(expanded, bytes(len(varied)))
        old = expanded.lumps[8]
        self.assertLess(len(output), len(expanded.data))
        self.assertNotIn(expanded.data[old['ofs']:old['ofs'] + old['length']], output)
        self.assertEqual(storage.parse_document(output).lighting, bytes(len(varied)))

    def test_sector_aligned_pakfile_stays_aligned(self):
        data = bytearray(fixture(compressed=True, bump=True))
        doc = storage.parse_document(data)
        pak_offset = doc.lumps[40]['ofs']
        padding = -pak_offset % 2048
        data[pak_offset:pak_offset] = bytes(padding)
        struct.pack_into('<i', data, 8 + 40 * 16, pak_offset + padding)
        doc = storage.parse_document(data)
        light = bytes((i * 73 + 19) % 256 for i in range(len(doc.lighting)))
        result = storage.parse_document(storage.build_bsp_copy(doc, light))
        self.assertEqual(result.lumps[40]['ofs'] % 2048, 0)
        self.assertEqual(result.lump_bytes(40), doc.lump_bytes(40))

    def test_refuses_resizing(self):
        doc = storage.parse_document(fixture())
        with self.assertRaisesRegex(ValueError, "original lighting lump size"):
            storage.build_bsp_copy(doc, doc.lighting + bytes(4))

    def test_atomic_copy_never_modifies_source_or_keeps_failed_temp(self):
        with tempfile.TemporaryDirectory(dir=Path(__file__).parent) as temp:
            source = Path(temp) / "test.bsp"
            original = fixture(compressed=True)
            source.write_bytes(original)
            doc = storage.read_document(source)
            light = bytearray(doc.lighting)
            light[8] += 1
            output = Path(storage.write_bsp_copy(doc, light))
            self.assertEqual(output, source.parent / "lm" / source.name)
            self.assertEqual(source.read_bytes(), original)
            self.assertEqual(storage.read_document(output).lighting, light)
            with self.assertRaisesRegex(ValueError, "source BSP"):
                storage.write_bsp_copy(doc, light, source)
            prior_output = output.read_bytes()
            with patch.object(storage.os, "replace", side_effect=OSError("simulated replace error")):
                with self.assertRaisesRegex(OSError, "simulated"):
                    storage.write_bsp_copy(doc, doc.lighting, output)
            self.assertEqual(output.read_bytes(), prior_output)
            self.assertEqual(list(output.parent.glob("*.tmp")), [])
            self.assertEqual(source.read_bytes(), original)

    def test_refuses_stale_source(self):
        with tempfile.TemporaryDirectory(dir=Path(__file__).parent) as temp:
            source = Path(temp) / "test.bsp"
            source.write_bytes(fixture())
            doc = storage.read_document(source)
            source.write_bytes(doc.data + b"changed")
            with self.assertRaisesRegex(ValueError, "changed since import"):
                storage.write_bsp_copy(doc, doc.lighting)
            self.assertFalse((source.parent / "lm").exists())


if __name__ == "__main__":
    unittest.main()
