"""Search ordering and actual VPK directory/chunk access without Blender."""
import io
from pathlib import Path
import struct
import sys
import tempfile
from types import SimpleNamespace
import unittest
import zipfile
import zlib

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'addon'))
from _support import ROOT as _ADDON_ROOT
from sbsp_unit.assets.game_mount import GameAssets, GameMount, VPK
from sbsp_unit.lighting.skybox_assets import MaterialAssets
from sbsp_unit.assets.texture_data import materials_directory


def make_vpk(path, files, *, version=1, split=False):
    """Build a small directory with preload bytes and optional archive chunk."""
    groups = {}
    for name, data in files.items():
        name = Path(name)
        groups.setdefault((name.suffix[1:] or ' ', name.parent.as_posix() if name.parent != Path('.') else ' '), []).append((name.stem, data))
    tree, payload = bytearray(), bytearray()
    extensions = {}
    for (extension, directory), entries in groups.items():
        extensions.setdefault(extension, []).append((directory, entries))
    for extension, directories in extensions.items():
        tree.extend(extension.encode() + b'\0')
        for directory, entries in directories:
            tree.extend(directory.encode() + b'\0')
            for name, data in entries:
                preload, body = data[:3], data[3:]
                tree.extend(name.encode() + b'\0')
                tree.extend(struct.pack('<IHHIIH', zlib.crc32(data), len(preload),
                                        0 if split else 0x7fff, len(payload), len(body), 0xffff))
                tree.extend(preload)
                payload.extend(body)
            tree.extend(b'\0')
        tree.extend(b'\0')
    tree.extend(b'\0')
    header = struct.pack('<III', 0x55aa1234, version, len(tree))
    if version == 2:
        header += bytes(16)
    path.write_bytes(header + tree + (b'' if split else payload))
    if split:
        stem = path.stem.removesuffix('_dir')
        path.with_name(stem + '_000.vpk').write_bytes(payload)


class MountTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parent)
        self.root = Path(self.temp.name)
        self.game = self.root / 'tf'
        self.game.mkdir()

    def tearDown(self):
        self.temp.cleanup()

    def test_vpk_versions_split_inline_preload_and_case(self):
        files = {'maps/Example.bsp': b'preloaded map bytes', 'readme': b'xy',
                 'materials/test/sample.vmt': b'VertexLitGeneric {}'}
        for version, split in ((1, False), (2, True)):
            with self.subTest(version=version, split=split):
                path = self.game / f'fixture{version}_dir.vpk'
                make_vpk(path, files, version=version, split=split)
                archive = VPK(path)
                self.assertEqual(set(archive.names()), set(files))
                self.assertEqual(archive.read('MAPS/example.BSP'), files['maps/Example.bsp'])
                self.assertEqual(archive.read('readme'), b'xy')
                self.assertIsNone(archive.read('maps/missing.bsp'))
                with self.assertRaises(ValueError):
                    archive.read('../outside')

    def test_search_order_custom_combined_labels_shared_and_embedded(self):
        custom = self.game / 'custom' / '01_override' / 'materials' / 'test'
        custom.mkdir(parents=True)
        (custom / 'asset.vmt').write_bytes(b'custom loose')
        shared = self.root / 'hl2' / 'materials' / 'test'
        shared.mkdir(parents=True)
        (shared / 'shared.vmt').write_bytes(b'hl2 loose')
        make_vpk(self.game / 'official_dir.vpk', {
            'materials/test/asset.vmt': b'official',
            'models/test.mdl': b'model data',
            'maps/fixture.bsp': b'packaged map',
        }, split=True)
        (self.game / 'gameinfo.txt').write_text('''"GameInfo" { "FileSystem" { "SearchPaths" {
            game+mod+custom_mod "tf/custom/*"
            game+mod "tf/official.vpk"
            game "|all_source_engine_paths|hl2"
            mod+mod_write "|gameinfo_path|."
        } } }''')
        mount = GameMount(self.root)
        self.assertEqual(mount.game, self.game)
        self.assertEqual(mount.find('MATERIALS/test/asset.vmt').data, b'custom loose')
        self.assertEqual(mount.find('materials/test/shared.vmt').data, b'hl2 loose')
        self.assertEqual(mount.find('models/test.mdl').data, b'model data')
        self.assertEqual(mount.find('models//test.mdl').data, b'model data')
        with self.assertRaises(ValueError):
            mount.find('models/../../outside.mdl')
        self.assertEqual([(entry.path, entry.archive) for entry in mount.maps()], [('maps/fixture.bsp', True)])
        pak = io.BytesIO()
        with zipfile.ZipFile(pak, 'w') as archive:
            archive.writestr('models/test.mdl', b'map override')
        document = SimpleNamespace(source_sha256='map-hash', lump_bytes=lambda index: pak.getvalue() if index == 40 else b'')
        assets = GameAssets(document, mount)
        try:
            self.assertEqual(assets.find('MODELS/test.mdl').data, b'map override')
            self.assertEqual(assets.find('materials/test/asset.vmt').data, b'custom loose')
        finally:
            assets.close()

    def test_bad_archive_and_missing_chunk_are_reported(self):
        path = self.game / 'bad_dir.vpk'
        path.write_bytes(b'bad header')
        with self.assertRaises(ValueError):
            list(VPK(path).names())
        make_vpk(path, {'models/test.mdl': b'preload and body'}, split=True)
        path.with_name('bad_000.vpk').unlink()
        with self.assertRaises(FileNotFoundError):
            VPK(path).read('models/test.mdl')

    def test_garrys_mod_install_game_and_maps_directories(self):
        install = self.root / 'GarrysMod'
        game = install / 'garrysmod'
        (game / 'maps').mkdir(parents=True)
        (game / 'maps' / 'gm_construct.bsp').write_bytes(b'fixture map')
        (game / 'gameinfo.txt').write_text('''"GameInfo" { "FileSystem" { "SearchPaths" {
            game+mod "garrysmod/garrysmod.vpk"
            mod "|gameinfo_path|."
        } } }''')
        make_vpk(game / 'garrysmod_dir.vpk', {'materials/test/concrete.vmt': b'LightmappedGeneric {}'}, split=True)
        for folder in (install, game, game / 'maps'):
            with self.subTest(folder=folder):
                mount = GameMount(folder)
                self.assertEqual(mount.game, game)
                self.assertEqual(mount.find('materials/test/concrete.vmt').data, b'LightmappedGeneric {}')
                self.assertIn('maps/gm_construct.bsp', [entry.path for entry in mount.maps()])
                self.assertEqual(materials_directory(folder), game / 'materials')
                assets = MaterialAssets(None, folder)
                try:
                    self.assertEqual(assets.material('test/concrete')[0], 'lightmappedgeneric')
                finally:
                    assets.close()

    def test_portal2_install_game_and_maps_use_latest_dlc_search_order(self):
        install = self.root / 'Portal 2'
        base, dlc1, dlc2 = (install / name for name in ('portal2', 'portal2_dlc1', 'portal2_dlc2'))
        for game, search in ((base, ('|gameinfo_path|.',)),
                             (dlc1, ('|gameinfo_path|.', 'portal2')),
                             (dlc2, ('|gameinfo_path|.', 'portal2_dlc1', 'portal2'))):
            (game / 'maps').mkdir(parents=True)
            paths = ' '.join(f'game "{path}"' for path in search)
            (game / 'gameinfo.txt').write_text(f'"GameInfo" {{ "FileSystem" {{ "SearchPaths" {{ {paths} }} }} }}')
        (base / 'maps' / 'base.bsp').write_bytes(b'base map')
        (dlc1 / 'maps' / 'dlc1.bsp').write_bytes(b'dlc1 map')
        (dlc2 / 'maps' / 'dlc2.bsp').write_bytes(b'dlc2 map')
        make_vpk(base / 'pak01_dir.vpk', {'materials/test/base.vmt': b'LightmappedGeneric {}'})
        make_vpk(dlc1 / 'pak01_dir.vpk', {'materials/test/shared.vmt': b'LightmappedGeneric { "$detail" "dlc1" }'})
        make_vpk(dlc2 / 'pak01_dir.vpk', {'materials/test/shared.vmt': b'LightmappedGeneric { "$detail" "dlc2" }'})

        for folder in (install, base, base / 'maps'):
            with self.subTest(folder=folder):
                mount = GameMount(folder)
                self.assertEqual(mount.game, base)
                self.assertEqual([entry.path for entry in mount.maps()],
                                 ['maps/base.bsp', 'maps/dlc1.bsp', 'maps/dlc2.bsp'])
                self.assertEqual(mount.find('maps/dlc1.bsp').data, b'dlc1 map')
                self.assertEqual(mount.find('materials/test/shared.vmt').data,
                                 b'LightmappedGeneric { "$detail" "dlc2" }')
                self.assertEqual(materials_directory(folder), base / 'materials')
                assets = MaterialAssets(None, folder)
                try:
                    self.assertEqual(assets.material('test/shared')[1]['$detail'], 'dlc2')
                    self.assertEqual(assets.material('test/base')[0], 'lightmappedgeneric')
                finally:
                    assets.close()

        # Selecting an older DLC explicitly keeps that game's declared paths.
        self.assertNotIn('maps/dlc2.bsp', [entry.path for entry in GameMount(dlc1).maps()])


if __name__ == '__main__':
    unittest.main()
