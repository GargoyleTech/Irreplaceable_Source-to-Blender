"""Verify the optional scene-only import with real Itemtest assets."""
import hashlib
import importlib.util
from pathlib import Path
import sys

import bpy

from sys import path as _sys_path
from pathlib import Path as _Path
_sys_path.insert(0, str(_Path(__file__).resolve().parent))
from _support import game_path

root = Path(__file__).resolve().parents[2] / 'addon'
sys.path.insert(0, str(root.parent))
spec = importlib.util.spec_from_file_location('sbsp_fast_test', root / '__init__.py',
                                             submodule_search_locations=[str(root)])
addon = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = addon
spec.loader.exec_module(addon)
addon.register()
bpy.ops.wm.read_factory_settings(use_empty=True)
game = Path(game_path('SFM_TF'))
path = game / 'maps' / 'itemtest.bsp'
before = hashlib.sha256(path.read_bytes()).hexdigest()
assert bpy.ops.import_scene.tf2_bsp_faces_lightmaps(
    filepath=str(path), tf_materials_dir=str(game), load_lightmap_images=False, load_static_props=False) == {'FINISHED'}
objects = list(bpy.context.scene.objects)
meshes = [obj for obj in objects if obj.type == 'MESH' and obj.get('sbsp_schema') == 1]
assert len(meshes) == 553
assert len([obj for obj in objects if obj.type == 'LIGHT' and obj.get('sbsp_light_engine') == 'CYCLES']) == 23
assert len([obj for obj in objects if obj.type == 'LIGHT' and obj.get('sbsp_light_engine') == 'EEVEE']) == 23
assert len([obj for obj in meshes if obj.get('sbsp_is_displacement')]) == 20
assert all(obj.data.has_custom_normals for obj in meshes if obj.get('sbsp_is_displacement'))
assert all(obj.data.uv_layers.get('material') and obj.data.uv_layers.get('lightmap_atlas') for obj in meshes)
assert len([obj for obj in meshes if addon.assets.texture_import.object_textures(obj)[0]]) >= 508
assert bpy.context.scene.world.get('sbsp_skybox_2d') == 'sky_day01_01'
assert not any(image.get('sbsp_kind') in ('original', 'preview_rnm') for image in bpy.data.images)
assert len(bpy.data.materials) < 50  # Materials are shared per VMT without per-face lightmaps.
for mode in ('GAME', 'BLENDER'):
    bpy.context.scene.sbsp_lighting_preview = mode
assert bpy.context.scene['sbsp_lighting_status'] == '0 directional / 0 ordinary'
receiver = next(obj for obj in meshes if obj.get('sbsp_lightofs', -1) >= 0
                and not obj.get('sbsp_is_displacement') and not obj.get('sbsp_sky'))
receiver.select_set(True)
bpy.context.view_layer.objects.active = receiver
try:
    addon.baking.lightmap_bake.eligible_receivers(bpy.context)
except ValueError as error:
    assert 'reimport' in str(error), error
else:
    raise AssertionError('Baking without imported lightmap images must request a reimport')
assert hashlib.sha256(path.read_bytes()).hexdigest() == before
addon.unregister()
print('SOURCE_BSP_FAST_IMPORT_OK', bpy.app.version_string)
