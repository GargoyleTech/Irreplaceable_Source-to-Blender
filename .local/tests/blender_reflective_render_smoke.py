"""Render Source reflective glass as live reflection and transmission."""
import importlib
import importlib.util
import os
from pathlib import Path
import sys
import tempfile

import bpy

ROOT = Path(__file__).resolve().parents[2] / 'addon'
spec = importlib.util.spec_from_file_location('sbsp_reflective_test', ROOT / '__init__.py',
                                             submodule_search_locations=[str(ROOT)])
addon = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = addon
spec.loader.exec_module(addon)
addon.register()
bpy.ops.wm.read_factory_settings(use_empty=True)
scene = bpy.context.scene
scene.render.engine = 'CYCLES'; scene.cycles.device = 'CPU'; scene.cycles.samples = 64
scene.cycles.use_denoising = False
scene.render.resolution_x = scene.render.resolution_y = 16
scene.render.resolution_percentage = 100
scene.render.image_settings.file_format = 'OPEN_EXR'
scene.render.image_settings.color_mode = 'RGBA'
scene.render.image_settings.color_depth = '32'
world = bpy.data.worlds.new('Red reflection')
world.node_tree.nodes['Background'].inputs['Color'].default_value = (1, 0, 0, 1)
world.node_tree.nodes['Background'].inputs['Strength'].default_value = 1
scene.world = world

background = bpy.data.materials.new('Blue transmission')
background.node_tree.nodes.clear()
blue = background.node_tree.nodes.new('ShaderNodeEmission')
blue.inputs['Color'].default_value = (0, 0, 1, 1)
output = background.node_tree.nodes.new('ShaderNodeOutputMaterial')
background.node_tree.links.new(blue.outputs[0], output.inputs['Surface'])
bpy.ops.mesh.primitive_plane_add(size=10, location=(0, 0, -1))
bpy.context.object.data.materials.append(background)

reflective = importlib.import_module(spec.name + '.materials.reflective_material')
mirror = bpy.data.materials.new('Source mirror')
reflective.build_reflective_material(mirror, {'$minreflectivity': '.8', '$maxreflectivity': '1',
                                               '$fresnelpower': '0'})
bpy.ops.mesh.primitive_plane_add(size=4)
surface = bpy.context.object
surface.data.uv_layers.active.name = 'material'
surface.data.materials.append(mirror)
surface['sbsp_schema'] = 1
surface['sbsp_import_id'] = 'mirror-test'
surface['sbsp_face_index'] = 0

camera_data = bpy.data.cameras.new('Camera')
camera = bpy.data.objects.new('Camera', camera_data)
scene.collection.objects.link(camera)
camera.location = (0, 0, 5)
camera_data.type = 'ORTHO'; camera_data.ortho_scale = 2
scene.camera = camera
with tempfile.TemporaryDirectory(dir=os.environ.get('SBSP_TEST_TMP'), ignore_cleanup_errors=True) as temp:
    scene.render.filepath = str(Path(temp) / 'reflective.exr')
    def sample():
        bpy.ops.render.render(write_still=True)
        image = bpy.data.images.load(scene.render.filepath, check_existing=False)
        offset = (8 * 16 + 8) * 4
        value = tuple(image.pixels[offset:offset + 3])
        bpy.data.images.remove(image)
        return value
    reflected = sample()
    assert reflected[0] > .9 and reflected[2] < .05, reflected
    for mode in ('GAME', 'BLENDER'):
        addon.lightmaps.lightmap_preview.set_scene_lighting(scene, mode)
        assert mirror.node_tree.nodes.get('Source live reflection')
    reflective.build_reflective_material(mirror, {'$minreflectivity': '0', '$maxreflectivity': '0'})
    transmitted = sample()
    assert transmitted[0] < .05 and transmitted[2] > .9, transmitted
addon.unregister()
print('SOURCE_BSP_REFLECTIVE_RENDER_OK', reflected, transmitted, flush=True)
