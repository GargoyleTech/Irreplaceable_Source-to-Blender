"""Render a detail sprite with transparent atlas and baked lighting."""
import importlib.util
import os
from pathlib import Path
import sys
import tempfile

import bpy
from mathutils import Vector

ROOT = Path(__file__).resolve().parents[2] / 'addon'
spec = importlib.util.spec_from_file_location('sbsp_detail_render', ROOT / '__init__.py',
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

back_mesh = bpy.data.meshes.new('Background')
back_mesh.from_pydata([(-.2, -4, -3), (-.2, 4, -3), (-.2, 4, 5), (-.2, -4, 5)], [], [(0, 1, 2, 3)])
background = bpy.data.objects.new('Background', back_mesh)
scene.collection.objects.link(background)
material = bpy.data.materials.new('Blue background')
material.node_tree.nodes.clear()
blue = material.node_tree.nodes.new('ShaderNodeEmission'); blue.inputs['Color'].default_value = (0, 0, 1, 1)
output = material.node_tree.nodes.new('ShaderNodeOutputMaterial')
material.node_tree.links.new(blue.outputs[0], output.inputs['Surface'])
back_mesh.materials.append(material)

image = bpy.data.images.new('Translucent foliage atlas', width=2, height=2, alpha=True, float_buffer=True)
image.colorspace_settings.name = 'Non-Color'
image.pixels.foreach_set([1, 0, 0, .5] * 4)
image.update()
foliage_material = addon.bsp.detail_import._sprite_material(image, {'$translucent': '1'}, True)
sprite = addon.bsp.detail_data.DetailSprite((-1, 2), (1, 0), (0, 0), (1, 1))
item = addon.bsp.detail_data.DetailObject(0, (0, 0, 0), (0, 0, 0), 0, 0, (128, 255, 255, 0),
                                      0, 0, 0, 0, 0, 0, 1, 1)
obj = addon.bsp.detail_import._sprite_batch([item], [sprite], scene.collection, foliage_material,
                                        {'import_id': 'render'}, 1, 1)
assert obj and not obj.visible_shadow
camera_data = bpy.data.cameras.new('Camera')
camera = bpy.data.objects.new('Camera', camera_data)
scene.collection.objects.link(camera)
camera.location = (4, 0, 1)
camera.rotation_euler = (Vector((0, 0, 1)) - camera.location).to_track_quat('-Z', 'Y').to_euler()
camera_data.type = 'ORTHO'; camera_data.ortho_scale = 4
scene.camera = camera
with tempfile.TemporaryDirectory(dir=os.environ.get('SBSP_TEST_TMP'), ignore_cleanup_errors=True) as temp:
    scene.render.filepath = str(Path(temp) / 'foliage.exr')
    bpy.ops.render.render(write_still=True)
    rendered = bpy.data.images.load(scene.render.filepath, check_existing=False)
    def pixel(x, y):
        offset = (y * 32 + x) * 4
        return tuple(rendered.pixels[offset:offset+3])
    inside, outside = pixel(16, 16), pixel(2, 2)
    assert .2 < inside[0] < .3 and .45 < inside[2] < .55, inside
    assert outside[0] < .05 and outside[2] > .9, outside
    bpy.data.images.remove(rendered)
addon.unregister()
print('SOURCE_BSP_DETAIL_RENDER_OK', inside, outside, flush=True)
