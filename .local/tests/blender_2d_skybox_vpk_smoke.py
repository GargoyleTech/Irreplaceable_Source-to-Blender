"""Resolve and pack a sky from a VPK-only game, without loose materials."""
import importlib.util
import os
from pathlib import Path
import struct
import sys
import tempfile
import zlib

import bpy

ROOT = Path(__file__).resolve().parents[2] / 'addon'
sys.path.insert(0, str(ROOT.parent))
spec = importlib.util.spec_from_file_location('sbsp_sky_vpk', ROOT / '__init__.py',
                                             submodule_search_locations=[str(ROOT)])
addon = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = addon
spec.loader.exec_module(addon)
from types import SimpleNamespace


def make_vtf():
    header = bytearray(80)
    header[:4] = b'VTF\0'
    struct.pack_into('<3I', header, 4, 7, 2, 80)
    struct.pack_into('<HHIH', header, 16, 4, 4, 0xC, 1)
    struct.pack_into('<I', header, 52, 12)  # Source SDK IMAGE_FORMAT_BGRA8888
    header[56] = 1
    struct.pack_into('<i', header, 57, -1)
    struct.pack_into('<H', header, 63, 1)
    return bytes(header) + bytes((32, 96, 192, 255)) * 16


with tempfile.TemporaryDirectory(dir=os.environ.get('SBSP_TEST_TMP'), ignore_cleanup_errors=True) as temporary:
    game = Path(temporary) / 'game'
    game.mkdir()
    (game / 'gameinfo.txt').write_text(
        '"GameInfo" { "FileSystem" { "SteamAppId" "440" '
        '"SearchPaths" { "Game" "|gameinfo_path|." } } }')
    files = {'vtf': {'shared': make_vtf()}, 'vmt': {}}
    for side in addon.lighting.skybox_assets.FACE_NAMES:
        files['vmt']['fixture' + side] = b'Sky { "$basetexture" "skybox/shared" }'
    tree, payload = bytearray(), bytearray()
    for extension, entries in files.items():
        tree.extend(extension.encode() + b'\0materials/skybox\0')
        for name, data in entries.items():
            tree.extend(name.encode() + b'\0')
            tree.extend(struct.pack('<IHHIIH', zlib.crc32(data), 0, 0x7fff,
                                    len(payload), len(data), 0xffff))
            payload.extend(data)
        tree.extend(b'\0\0')
    tree.extend(b'\0')
    (game / 'pak01_dir.vpk').write_bytes(struct.pack('<III', 0x55aa1234, 1, len(tree)) + tree + payload)
    document = SimpleNamespace(mode='LDR', source_sha256='vpk-fixture',
                               lump_bytes=lambda index: (b'{"classname" "worldspawn" "skyname" "fixture"}'
                                                         if index == 0 else b''))
    sky = addon.lighting.skybox_assets.sky_faces(document, game)
    assert len(sky['faces']) == 6 and not sky['warnings'], sky['warnings']
    assert all(face['texture'].source.startswith('game://') for face in sky['faces'].values())
    group, warnings = addon.lighting.skybox_nodes.create_sky_group(sky, 'vpk-fixture')
    assert group and not warnings, warnings
    assert all(group.nodes['Sky ' + side.upper()].image.packed_file
               for side in addon.lighting.skybox_assets.FACE_NAMES)
print('SOURCE_BSP_2D_SKY_VPK_OK', flush=True)
