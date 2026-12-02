"""Render a clipped translucent decal over a surface in Cycles."""
import importlib.util
import os
from pathlib import Path
import sys
import tempfile

import bpy
from mathutils import Vector

ROOT = Path(__file__).resolve().parents[2] / 'addon'
spec = importlib.util.spec_from_file_location('sbsp_overlay_render', ROOT / '__init__.py',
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

mesh = bpy.data.meshes.new('Receiver')
mesh.from_pydata([(-2, -2, 0), (2, -2, 0), (2, 2, 0), (-2, 2, 0)], [], [(0, 1, 2, 3)])
target = bpy.data.objects.new('Receiver', mesh)
scene.collection.objects.link(target)
base = bpy.data.materials.new('Blue surface')
base.node_tree.nodes.clear()
blue = base.node_tree.nodes.new('ShaderNodeEmission')
blue.inputs['Color'].default_value = (0, 0, 1, 1)
output = base.node_tree.nodes.new('ShaderNodeOutputMaterial')
base.node_tree.links.new(blue.outputs[0], output.inputs['Surface'])
mesh.materials.append(base)

image = bpy.data.images.new('Red translucent decal', width=2, height=2, alpha=True, float_buffer=True)
image.pixels.foreach_set([1, 0, 0, .5] * 4)
image.update()
material = bpy.data.materials.new('Decal')
addon.materials.prop_material.build_prop_material(material, image, shader='unlitgeneric',
                                        parameters={'$translucent': '1', '$nocull': '1'})
overlay = addon.bsp.overlay_data.Overlay(
    0, 0, 0, (0,), 0, (0, 1), (1, 0),
    ((-1, -1, 1), (-1, 1, 0), (1, 1, 0), (1, -1, 0)), (0, 0, 0), (0, 0, 1))
obj = addon.bsp.overlay_import._build_surface(target, overlay, 'Overlay', scene.collection, material,
                                           {'import_id': 'render'}, 1.0)
assert obj and not obj.visible_shadow
addon.lightmaps.lightmap_preview.set_scene_lighting(scene, 'GAME')
camera_data = bpy.data.cameras.new('Camera')
camera = bpy.data.objects.new('Camera', camera_data)
scene.collection.objects.link(camera)
camera.location = (0, 0, 10)
camera_data.type = 'ORTHO'
camera_data.ortho_scale = 4
scene.camera = camera
with tempfile.TemporaryDirectory(dir=os.environ.get('SBSP_TEST_TMP'), ignore_cleanup_errors=True) as temp:
    scene.render.filepath = str(Path(temp) / 'overlay.exr')
    bpy.ops.render.render(write_still=True)
    rendered = bpy.data.images.load(scene.render.filepath, check_existing=False)
    def pixel(x, y):
        offset = (y * 32 + x) * 4
        return tuple(rendered.pixels[offset:offset+3])
    inside, outside = pixel(16, 16), pixel(2, 2)
    assert .3 < inside[0] < .7 and .3 < inside[2] < .7, inside
    assert outside[0] < .05 and outside[2] > .9, outside
    bpy.data.images.remove(rendered)
target.location.x = 3
bpy.context.view_layer.update()
assert abs(obj.matrix_world.translation.x - 3) < 1e-6

# A displacement has many sloped polygons rather than a single brush plane.
# Verify both static-decal surface lookup and clipping follow the actual mesh.
terrain_mesh = bpy.data.meshes.new('Displacement receiver')
terrain_mesh.from_pydata([(-2, -2, 0), (2, -2, 2), (2, 2, 2), (-2, 2, 0)],
                         [], [(0, 1, 2), (0, 2, 3)])
terrain = bpy.data.objects.new('Displacement receiver', terrain_mesh)
scene.collection.objects.link(terrain)
terrain['sbsp_face_index'] = 0
terrain['sbsp_is_displacement'] = True
tree, owners = addon.bsp.overlay_import._decal_bvh({0: terrain}, [{'flags': 0}])
hit = tree.find_nearest(Vector((0, 0, 1.5)), 2)
assert hit and owners[hit[2]] == 0 and hit[1].z > .8
sloped = addon.bsp.overlay_import._build_surface(terrain, overlay, 'Terrain overlay',
                                              scene.collection, material,
                                              {'import_id': 'terrain'}, 1.0)
assert sloped and sloped.parent == terrain and len(sloped.data.polygons) >= 2
assert all(abs(vertex.co.z - ((vertex.co.x + 2) * .5 + .05)) < 1e-5
           for vertex in sloped.data.vertices)
addon.unregister()
print('SOURCE_BSP_OVERLAY_RENDER_OK', inside, outside, flush=True)
