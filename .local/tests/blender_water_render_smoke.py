"""Render the water approximation over an emissive surface in Cycles."""
import importlib
import importlib.util
import os
from pathlib import Path
import sys
import tempfile

import bpy

ROOT = Path(__file__).resolve().parents[2] / 'addon'
spec = importlib.util.spec_from_file_location('sbsp_water_render', ROOT / '__init__.py',
                                             submodule_search_locations=[str(ROOT)])
addon = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = addon
spec.loader.exec_module(addon)
addon.register()
bpy.ops.wm.read_factory_settings(use_empty=True)
scene = bpy.context.scene
scene.render.engine = 'CYCLES'
scene.cycles.device = 'CPU'
scene.cycles.samples = 64
scene.cycles.use_denoising = False
scene.render.resolution_x = scene.render.resolution_y = 32
scene.render.resolution_percentage = 100
scene.render.image_settings.file_format = 'OPEN_EXR'
scene.render.image_settings.color_mode = 'RGBA'
scene.render.image_settings.color_depth = '32'

background = bpy.data.materials.new('Water background')
background.node_tree.nodes.clear()
emission = background.node_tree.nodes.new('ShaderNodeEmission')
emission.inputs['Color'].default_value = (0.1, 0.4, 0.8, 1)
output = background.node_tree.nodes.new('ShaderNodeOutputMaterial')
background.node_tree.links.new(emission.outputs[0], output.inputs['Surface'])
bpy.ops.mesh.primitive_plane_add(size=8)
bpy.context.object.data.materials.append(background)

normal = bpy.data.images.new('Flat water normal', width=2, height=2, float_buffer=True)
normal.colorspace_settings.name = 'Non-Color'
normal.pixels.foreach_set([.5, .5, 1, 1] * 4)
normal.update()
water = bpy.data.materials.new('Source water test')
water_material = importlib.import_module(spec.name + '.materials.water_material')
water_material.build_water_material(water, {'$refracttint': '[1 1 1]'}, normal=normal)
bpy.ops.mesh.primitive_plane_add(size=2, location=(0, 0, 1))
bpy.context.object.data.uv_layers.active.name = 'material'
bpy.context.object.data.materials.append(water)

camera_data = bpy.data.cameras.new('Camera')
camera = bpy.data.objects.new('Camera', camera_data)
scene.collection.objects.link(camera)
camera.location = (0, 0, 8)
camera_data.type = 'ORTHO'
camera_data.ortho_scale = 4
scene.camera = camera
with tempfile.TemporaryDirectory(dir=os.environ.get('SBSP_TEST_TMP'), ignore_cleanup_errors=True) as temp:
    scene.render.filepath = str(Path(temp) / 'water.exr')
    bpy.ops.render.render(write_still=True)
    rendered = bpy.data.images.load(scene.render.filepath, check_existing=False)
    def pixel(x, y):
        offset = (y * 32 + x) * 4
        return tuple(rendered.pixels[offset:offset+3])
    through_water, outside = pixel(16, 16), pixel(2, 2)
    assert through_water[2] > .4 and through_water[1] > .2, through_water
    assert .7 < outside[2] < .9, outside
    bpy.data.images.remove(rendered)
addon.unregister()
print('SOURCE_BSP_WATER_RENDER_OK', through_water, outside, flush=True)
