"""Import real TF2/SFM detail foliage, plus a model-backed detail fixture."""
import importlib.util
import math
import os
from pathlib import Path
import struct
import sys
import tempfile
from types import SimpleNamespace

import bpy

from sys import path as _sys_path
from pathlib import Path as _Path
_sys_path.insert(0, str(_Path(__file__).resolve().parent))
from _support import game_path

ROOT = Path(__file__).resolve().parents[2] / 'addon'
sys.path.insert(0, str(ROOT.parent))
spec = importlib.util.spec_from_file_location('sbsp_detail_test', ROOT / '__init__.py',
                                             submodule_search_locations=[str(ROOT)])
addon = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = addon
spec.loader.exec_module(addon)
addon.register()


def real_map(game, name, minimum, unit_scale=1.0):
    bpy.ops.wm.read_factory_settings(use_empty=True)
    document = addon.bsp.bsp_lightmap_io.read_document(game / 'maps' / name)
    names, sprites, details = addon.bsp.detail_data.detail_props(document)
    metadata = dict(import_id='detail-fixture', source_sha256=document.source_sha256,
                    source_path=document.path, lighting_mode=document.mode)
    result = addon.bsp.detail_import.import_detail_props(bpy.context, document, metadata, game,
                                      load_models=True, load_textures=True,
                                      mount=addon.assets.game_mount.GameMount(game), units_scale=unit_scale)
    assert len(details) >= minimum and result['total'] == len(details), result
    assert result['sprites'] >= minimum and not result['warnings'], result
    batches = [obj for obj in bpy.context.scene.objects if obj.get('sbsp_detail_foliage')]
    assert len(batches) == math.ceil(result['sprites'] / 2048), len(batches)
    assert sum(obj['sbsp_detail_count'] for obj in batches) == result['sprites']
    assert all(not obj.visible_shadow and obj.data.uv_layers.get('material') for obj in batches)
    material = batches[0].material_slots[0].material
    assert material.get('sbsp_base_image') and material['sbsp_base_image'].packed_file
    assert material['sbsp_vmt_name'].startswith('detail/detailsprites')
    mesh = batches[0].data
    assert mesh.color_attributes.get('SourceDetailLighting')
    assert mesh.attributes['SourceDetailIndex'].data[0].value == details[0].index
    expected = next(addon.bsp.detail_data.sprite_quads(details[0], sprites[details[0].model], unit_scale))[0][0]
    assert all(abs(mesh.vertices[0].co[i] - expected[i]) < .001 for i in range(3))
    for mode in ('GAME', 'BLENDER'):
        bpy.context.scene.sbsp_lighting_preview = mode
        assert material['sbsp_use_game_lightmaps'] == (mode == 'GAME')
        assert material.node_tree.nodes.get('Game foliage lighting')
    if name == 'ctf_2fort.bsp':
        with tempfile.TemporaryDirectory(dir=os.environ.get('SBSP_TEST_TMP'), ignore_cleanup_errors=True) as temp:
            path = str(Path(temp) / 'foliage.blend')
            bpy.ops.wm.save_as_mainfile(filepath=path)
            bpy.ops.wm.open_mainfile(filepath=path)
            batch = next(obj for obj in bpy.context.scene.objects if obj.get('sbsp_detail_foliage'))
            restored = batch.material_slots[0].material
            assert restored['sbsp_base_image'].packed_file and batch.data.color_attributes.get('SourceDetailLighting')
            bpy.context.scene.sbsp_lighting_preview = 'GAME'
            bpy.context.scene.frame_set(2)
            assert restored['sbsp_use_game_lightmaps']
            assert restored.node_tree.nodes['Use lightmap preview'].outputs[0].default_value > .5
    print('SOURCE_BSP_DETAIL_MAP_OK', name, result['sprites'], len(batches), flush=True)


tf = Path(game_path('TF2'))
sfm = Path(game_path('SFM_TF'))
real_map(tf, 'ctf_2fort.bsp', 1000, .5)
real_map(sfm, 'arena_watchtower.bsp', 10000)

# A real model from the game in a synthetic detail lump exercises the rarer
# model-backed detail-object path independently of sprite-only stock maps.
bpy.ops.wm.read_factory_settings(use_empty=True)
name = b'models/props_foliage/tree_deciduous_01a.mdl'
record = addon.bsp.detail_data._RECORD.pack(10, 20, 30, 0, 90, 0, 0, 1,
                                        128, 64, 32, 0, 0, 0, 0, 0, 0, 0, 0, 1)
payload = (struct.pack('<i', 1) + name.ljust(128, b'\0') + struct.pack('<ii', 0, 1) + record)
offset = 64
directory = struct.pack('<i4sHHii', 1, b'prpd', 0, 4, offset, len(payload))
document = SimpleNamespace(data=b'\0' * offset + payload, source_sha256='fixture',
                           lump_bytes=lambda index: directory if index == 35 else
                           b'{"classname" "worldspawn"}' if index == 0 else b'')
metadata = dict(import_id='detail-model', source_sha256='fixture', source_path='fixture.bsp', lighting_mode='HDR')
result = addon.bsp.detail_import.import_detail_props(bpy.context, document, metadata, tf,
                                   load_models=True, load_textures=True,
                                   mount=addon.assets.game_mount.GameMount(tf))
assert result['models'] == 1, result
root = next(obj for obj in bpy.context.scene.objects if obj.get('sbsp_detail_model'))
assert root.children_recursive and any(obj.type == 'MESH' for obj in root.children_recursive)
assert all(not obj.visible_shadow for obj in root.children_recursive if obj.type == 'MESH')
print('SOURCE_BSP_DETAIL_MODEL_OK', result['models'], flush=True)
addon.unregister()
