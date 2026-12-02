"""Source sky lookup, HDR fallback and embedded BSP assets."""
import io
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'addon'))
from _support import ROOT as _ADDON_ROOT
from sbsp_unit.lighting.skybox_assets import FACE_NAMES, MaterialAssets, sky_faces, sky_name


def document(entries, mode='HDR', entity=b'{"classname" "worldspawn" "skyname" "fixture"}'):
    data = io.BytesIO()
    with zipfile.ZipFile(data, 'w') as archive:
        for name, content in entries.items():
            archive.writestr(name, content)
    return SimpleNamespace(mode=mode, source_sha256='fixture-digest',
                           lump_bytes=lambda index: entity if index == 0 else data.getvalue())


class SkyAssetsTests(unittest.TestCase):
    def test_source_root_relative_embedded_material_and_texture(self):
        entries = {
            'materials/models/props_medieval/fort_wall.vmt':
                'VertexLitGeneric { $basetexture /models/props_medieval/fort_wall.vtf }',
            'materials/fixture/patch.vmt':
                'Patch { include /materials/models/props_medieval/fort_wall.vmt }',
            'materials/models/props_medieval/fort_wall.vtf': b'wall texture',
        }
        assets = MaterialAssets(document(entries), 'nonexistent-game')
        try:
            shader, values = assets.material('/fixture/patch')
            self.assertEqual(shader, 'vertexlitgeneric')
            texture = assets.find(values['$basetexture'], '.vtf')
            self.assertEqual(texture.data, b'wall texture')
            self.assertIs(texture, assets.find('models/props_medieval/fort_wall', '.vtf'))
            self.assertIn('/materials/models/props_medieval/fort_wall.vtf', texture.source)
        finally:
            assets.close()

    def test_cubemap_patch_preserves_included_proxy_block(self):
        entries = {
            'materials/water/base.vmt': 'Water { $envmap env_cubemap Proxies { Sine { resultvar $wave } } }',
            'materials/water/patched.vmt': 'Patch { include water/base replace { $envmap maps/cube Proxies { } } }',
        }
        assets = MaterialAssets(document(entries), 'nonexistent-game')
        try:
            shader, values = assets.material('water/patched')
            self.assertEqual(shader, 'water')
            self.assertEqual(values['$envmap'], 'maps/cube')
            self.assertEqual(values['proxies'][0][0], 'sine')
        finally:
            assets.close()

    def test_embedded_hdr_materials_and_shared_transformed_texture(self):
        entries = {}
        for side in FACE_NAMES:
            entries[f'materials/skybox/fixture{side}.vmt'] = 'sky { $basetexture skybox/ldr }'
            entries[f'MATERIALS/SKYBOX/FIXTURE_hdr{side}.vmt'] = (
                'sky { $hdrcompressedtexture skybox/shared $basetexture skybox/ldr '
                '$basetexturetransform "center 0 0 scale 1 2 rotate 0 translate 0 0" }')
        entries['materials/skybox/shared.vtf'] = b'hdr bytes'
        entries['materials/skybox/ldr.vtf'] = b'ldr bytes'
        doc = document(entries)
        self.assertEqual(sky_name(doc), 'fixture')
        result = sky_faces(doc, 'nonexistent-game')
        self.assertEqual(set(result['faces']), set(FACE_NAMES))
        self.assertEqual(result['warnings'], [])
        for record in result['faces'].values():
            self.assertEqual(record['parameter'], '$hdrcompressedtexture')
            self.assertEqual(record['texture'].data, b'hdr bytes')
            self.assertIn('scale 1 2', record['values']['$basetexturetransform'])
            self.assertTrue(record['texture'].source.startswith('bsp://fixture-digest/'))
        ldr = sky_faces(document(entries, mode='LDR'), 'nonexistent-game')
        self.assertTrue(all(record['parameter'] == '$basetexture' for record in ldr['faces'].values()))

    def test_patch_material_and_missing_hdr_texture_fall_back(self):
        entries = {'materials/skybox/base.vmt': 'sky { $basetexture skybox/ldr }',
                   'materials/skybox/ldr.vtf': b'ldr'}
        for side in FACE_NAMES:
            entries[f'materials/skybox/fixture{side}.vmt'] = (
                'patch { include skybox/base insert { $hdrbasetexture skybox/missing } }')
        result = sky_faces(document(entries), 'nonexistent-game')
        self.assertEqual(result['warnings'], [])
        self.assertTrue(all(record['parameter'] == '$basetexture' for record in result['faces'].values()))

    def test_falls_back_to_regular_material_and_uses_compressed_priority(self):
        entries = {'materials/skybox/ldr.vtf': b'ldr',
                   'materials/skybox/hdr.vtf': b'hdr',
                   'materials/skybox/encoded.vtf': b'encoded'}
        for side in FACE_NAMES:
            entries[f'materials/skybox/fixture_hdr{side}.vmt'] = 'sky { $hdrcompressedtexture ../invalid }'
            entries[f'materials/skybox/fixture{side}.vmt'] = (
                'sky { $hdrbasetexture skybox/hdr $hdrcompressedtexture skybox/encoded '
                '$basetexture skybox/ldr }')
        result = sky_faces(document(entries), 'nonexistent-game')
        self.assertEqual(result['warnings'], [])
        self.assertTrue(all(record['parameter'] == '$hdrcompressedtexture'
                            for record in result['faces'].values()))

    def test_three_exposures_and_default_sky(self):
        entries = {f'materials/skybox/e{index}.vtf': bytes([index]) for index in range(3)}
        for side in FACE_NAMES:
            entries[f'materials/skybox/fixture{side}.vmt'] = (
                'sky { $hdrcompressedtexture0 skybox/e0 $hdrcompressedtexture1 skybox/e1 '
                '$hdrcompressedtexture2 skybox/e2 }')
        result = sky_faces(document(entries), 'nonexistent-game')
        self.assertEqual(result['warnings'], [])
        self.assertTrue(all(len(record['textures']) == 3 for record in result['faces'].values()))
        doc = document({}, entity=b'{"classname" "worldspawn"}')
        doc.faces = [{'flags': 0x4}]
        self.assertEqual(sky_name(doc), 'sky_day01_01')

    def test_absent_sky_and_missing_face_are_reported(self):
        no_sky = document({}, entity=b'{"classname" "worldspawn"}')
        self.assertEqual(sky_faces(no_sky, 'nonexistent-game')['faces'], {})
        result = sky_faces(document({}), 'nonexistent-game')
        self.assertEqual(len(result['warnings']), 6)
        self.assertFalse(result['faces'])


if __name__ == '__main__':
    unittest.main()
