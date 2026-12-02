"""Synthetic unsupported-DDS VTF formats retain decoded precision and orientation."""
import importlib
from pathlib import Path
import struct
import sys
import tempfile
import types

import bpy

ROOT = Path(__file__).resolve().parents[2] / 'addon'
package = types.ModuleType('source_bsp_fallback_test'); package.__path__ = [str(ROOT)]
sys.modules[package.__name__] = package
adapter = importlib.import_module(package.__name__ + '.assets.vtf_texture')


def vtf(format_id, body):
    header = bytearray(80)
    header[:4] = b'VTF\0'
    struct.pack_into('<3I', header, 4, 7, 2, 80)
    struct.pack_into('<HHIH', header, 16, 4, 4, 0, 1)
    struct.pack_into('<I', header, 52, int(format_id))
    header[56] = 1
    struct.pack_into('<i', header, 57, -1)
    struct.pack_into('<H', header, 63, 1)
    return bytes(header) + body


with tempfile.TemporaryDirectory() as temporary:
    loader = adapter.TextureLoader()
    try:
        loader.load_bytes(vtf(5, b'\x20' * 16), 'unsupported.vtf', 'normal')
        raise AssertionError('Unsupported VTF format was accepted')
    except ValueError as error:
        assert 'Unsupported VTF texture format 5' in str(error)
    hdr = Path(temporary) / 'hdr.vtf'
    body = b''.join(struct.pack('<4e', float(y + 2), 0.25, 0.5, 1.0)
                    for y in range(4) for x in range(4))
    hdr.write_bytes(vtf(24, body))
    image = loader.load(hdr, 'base')
    assert image.is_float
    assert image['sbsp_texture_encoding'] == 'DECODED_FLOAT'
    assert abs(image.pixels[0] - 5.0) < 1e-6, image.pixels[0]
    assert abs(image.pixels[4 * 12] - 2.0) < 1e-6
    assert image.colorspace_settings.name == 'Linear Rec.709'
    assert adapter.TextureLoader().load(hdr, 'base') == image
    fixed = vtf(25, struct.pack('<4H', 4096, 8192, 16384, 0) * 16)
    image = loader.load_bytes(fixed, 'bsp://fixture/hdr.vtf', 'sky_hdr_base')
    assert tuple(image.pixels[:4]) == (1.0, 2.0, 4.0, 1.0), tuple(image.pixels[:4])
    assert image.file_format == 'OPEN_EXR' and image.packed_file
    assert loader.load_bytes(fixed, 'bsp://fixture/hdr.vtf', 'sky_hdr_base') == image
print('SOURCE_BSP_TEXTURE_FALLBACK_OK')
