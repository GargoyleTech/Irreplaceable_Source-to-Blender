"""Exercise the full map operator with detail foliage and meter conversion."""
import importlib.util
import math
from pathlib import Path
import sys

import bpy

from sys import path as _sys_path
from pathlib import Path as _Path
_sys_path.insert(0, str(_Path(__file__).resolve().parent))
from _support import game_path

ROOT = Path(__file__).resolve().parents[2] / 'addon'
spec = importlib.util.spec_from_file_location('sbsp_foliage_integration', ROOT / '__init__.py',
                                             submodule_search_locations=[str(ROOT)])
addon = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = addon
spec.loader.exec_module(addon)
addon.register()
bpy.ops.wm.read_factory_settings(use_empty=True)
game = Path(game_path('SFM_TF'))
assert bpy.ops.import_scene.tf2_bsp_faces_lightmaps.get_rna_type().properties['import_foliage'].default
assert bpy.ops.sbsp.browse_mounted_maps.get_rna_type().properties['import_foliage'].default
result = bpy.ops.import_scene.tf2_bsp_faces_lightmaps(
    filepath=str(game / 'maps' / 'arena_watchtower.bsp'), tf_materials_dir=str(game),
    auto_load_textures=False, load_static_props=False, load_lightmap_images=False,
    import_lights=False, import_2d_skybox=False, import_3d_skybox=False,
    import_entities=False, import_decals=False, import_foliage=True, convert_to_meters=True)
assert result == {'FINISHED'}, result
batches = [obj for obj in bpy.context.scene.objects if obj.get('sbsp_detail_foliage')]
assert len(batches) == 8 and sum(obj['sbsp_detail_count'] for obj in batches) > 14000
assert all(obj.parent and obj.parent.get('sbsp_kind') == 'map_root' for obj in batches)
assert all(math.isclose(obj.parent.scale.x, .0254, rel_tol=1e-6) for obj in batches)
material = batches[0].material_slots[0].material
assert not material.get('sbsp_base_image')
for mode in ('GAME', 'BLENDER'):
    bpy.context.scene.sbsp_lighting_preview = mode
    assert material['sbsp_use_game_lightmaps'] == (mode == 'GAME')
print('SOURCE_BSP_FOLIAGE_IMPORT_OK', len(batches), sum(obj['sbsp_detail_count'] for obj in batches), flush=True)

# Also exercise a modern compressed TF2 map through the complete operator,
# loading its foliage atlas and brush materials directly from game VPKs.
bpy.ops.wm.read_factory_settings(use_empty=True)
game = Path(game_path('TF2'))
result = bpy.ops.import_scene.tf2_bsp_faces_lightmaps(
    filepath=str(game / 'maps' / 'ctf_2fort.bsp'), tf_materials_dir=str(game),
    auto_load_textures=True, load_static_props=False, load_lightmap_images=False,
    import_lights=False, import_2d_skybox=False, import_3d_skybox=False,
    import_entities=False, import_decals=False, import_foliage=True)
assert result == {'FINISHED'}, result
batches = [obj for obj in bpy.context.scene.objects if obj.get('sbsp_detail_foliage')]
assert len(batches) == 1 and batches[0]['sbsp_detail_count'] > 1600
assert batches[0].material_slots[0].material['sbsp_base_image'].packed_file
assert sum(1 for obj in bpy.context.scene.objects if obj.get('sbsp_face_index') is not None) > 10000
print('SOURCE_BSP_TF2_COMPRESSED_FOLIAGE_OK', batches[0]['sbsp_detail_count'], flush=True)
addon.unregister()
