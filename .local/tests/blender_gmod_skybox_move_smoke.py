"""Group and move gm_construct's real stacked 3D skybox and static props."""
import importlib.util
from pathlib import Path
import sys

import bpy

from sys import path as _sys_path
from pathlib import Path as _Path
_sys_path.insert(0, str(_Path(__file__).resolve().parent))
from _support import game_path
from mathutils import Vector

ROOT = Path(__file__).resolve().parents[2] / 'addon'
spec = importlib.util.spec_from_file_location('sbsp_gmod_sky_test', ROOT / '__init__.py',
                                             submodule_search_locations=[str(ROOT)])
addon = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = addon
spec.loader.exec_module(addon)
addon.register()
bpy.ops.wm.read_factory_settings(use_empty=True)
game = Path(game_path('GMOD'))
assert bpy.ops.import_scene.tf2_bsp_faces_lightmaps(
    filepath=str(game / 'maps' / 'gm_construct.bsp'), tf_materials_dir=str(game),
    auto_load_textures=True, load_static_props=True, load_prop_vertex_lighting=False,
    load_lightmap_images=True, import_lights=True, import_2d_skybox=True,
    import_3d_skybox=True, import_entities=True, import_decals=True, import_foliage=True) == {'FINISHED'}
scene = bpy.context.scene
import_id = scene['sbsp_import_id']
controls = [obj for obj in scene.objects if obj.get('sbsp_kind') == 'sky_camera'
            and obj.get('sbsp_import_id') == import_id]
assert len(controls) == 1
control = controls[0]
assert bpy.ops.sbsp.select_skybox_camera() == {'FINISHED'}
assert bpy.context.view_layer.objects.active == control and control.select_get()
children = list(control.children)
faces = [obj for obj in children if obj.get('sbsp_face_index') is not None]
props = [obj for obj in children if obj.get('sbsp_prop_index') is not None]
assert len(faces) > 400 and len(props) >= 150, (len(faces), len(props))
assert any(not obj.get('sbsp_sky') for obj in faces)
assert any(obj.get('sbsp_skybox_role') == 'background' for obj in faces)
playable_prop = next(obj for obj in scene.objects if obj.get('sbsp_prop_index') is not None
                     and obj.parent != control)
sun = next(obj for obj in scene.objects if obj.type == 'LIGHT' and obj.data.type == 'SUN'
           and obj.get('sbsp_light_engine') == 'CYCLES')
assert sun.parent != control
portal = next(obj for obj in scene.objects if obj.get('sbsp_skybox_role') == 'portal')
assert portal.parent != control
offset = portal.material_slots[0].material.node_tree.nodes['Sky camera origin'].inputs[1]
bpy.context.view_layer.update()
sky_before = faces[0].matrix_world.copy()
prop_before = props[0].matrix_world.copy()
world_before = playable_prop.matrix_world.copy()
sun_before = sun.matrix_world.copy()
camera_before = Vector(offset.default_value)
shift = Vector((20000, -3000, 500))
control.location += shift
bpy.context.view_layer.update()
assert (faces[0].matrix_world.translation - sky_before.translation - shift).length < .01
assert (props[0].matrix_world.translation - prop_before.translation - shift).length < .01
assert (playable_prop.matrix_world.translation - world_before.translation).length < .01
assert sun.matrix_world == sun_before
assert (Vector(offset.default_value) - camera_before - shift).length < .01
assert scene.world.get('sbsp_skybox_2d')
print('SOURCE_BSP_GMOD_SKY_MOVE_OK', len(faces), len(props), tuple(offset.default_value), flush=True)
addon.unregister()
