"""Render gm_construct's unlit color-room material without any scene lights."""
import importlib.util
import os
from pathlib import Path
import sys
import tempfile

import bpy

from sys import path as _sys_path
from pathlib import Path as _Path
_sys_path.insert(0, str(_Path(__file__).resolve().parent))
from _support import game_path

ROOT = Path(__file__).resolve().parents[2] / 'addon'
spec = importlib.util.spec_from_file_location('sbsp_gmod_unlit_test', ROOT / '__init__.py',
                                             submodule_search_locations=[str(ROOT)])
addon = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = addon
spec.loader.exec_module(addon)
addon.register()
bpy.ops.wm.read_factory_settings(use_empty=True)
scene = bpy.context.scene
scene.render.engine = 'CYCLES'; scene.cycles.device = 'CPU'; scene.cycles.samples = 16
scene.cycles.use_denoising = False
scene.render.resolution_x = scene.render.resolution_y = 16
scene.render.resolution_percentage = 100
scene.render.image_settings.file_format = 'OPEN_EXR'; scene.render.image_settings.color_depth = '32'
world = bpy.data.worlds.new('No environment light')
world.node_tree.nodes['Background'].inputs['Strength'].default_value = 0
scene.world = world
bpy.ops.mesh.primitive_plane_add(size=4)
plane = bpy.context.object
plane.data.uv_layers.active.name = 'material'
plane['sbsp_schema'] = 1; plane['sbsp_import_id'] = 'unlit-fixture'
plane['sbsp_face_index'] = 0; plane['vmt_name'] = 'gm_construct/color_room'
material = bpy.data.materials.new('Color room fixture')
plane.data.materials.append(material)
game = Path(game_path('GMOD'))
summary = addon.assets.texture_import.assign_vmt_textures_to_objects(game, [plane])
material = plane.material_slots[0].material
assert summary['objects'] == 1 and not summary['warnings'], summary
assert material.get('sbsp_brush_unlit_material') and material['sbsp_base_image'].packed_file
camera_data = bpy.data.cameras.new('Camera')
camera = bpy.data.objects.new('Camera', camera_data)
scene.collection.objects.link(camera)
camera.location = (0, 0, 4)
camera_data.type = 'ORTHO'; camera_data.ortho_scale = 2
scene.camera = camera
with tempfile.TemporaryDirectory(dir=os.environ.get('SBSP_TEST_TMP'), ignore_cleanup_errors=True) as temp:
    scene.render.filepath = str(Path(temp) / 'unlit.exr')
    values = []
    for mode in ('BLENDER', 'GAME'):
        scene.sbsp_lighting_preview = mode
        assert material.node_tree.nodes.get('Source unlit surface')
        bpy.ops.render.render(write_still=True)
        image = bpy.data.images.load(scene.render.filepath, check_existing=False)
        offset = (8 * 16 + 8) * 4
        color = tuple(image.pixels[offset:offset + 3])
        values.append(color)
        assert min(color) > .95, (mode, color)
        bpy.data.images.remove(image)
addon.unregister()
print('SOURCE_BSP_GMOD_UNLIT_RENDER_OK', values, flush=True)
