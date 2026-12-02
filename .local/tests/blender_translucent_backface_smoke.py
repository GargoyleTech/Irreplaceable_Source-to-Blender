"""Render translucent brush and prop materials from both sides."""
import importlib.util
import os
from pathlib import Path
import sys
import tempfile

import bpy


ROOT = Path(__file__).resolve().parents[2] / 'addon'
if os.environ.get('SBSP_TEST_TMP'):
    tempfile.tempdir = os.environ['SBSP_TEST_TMP']
spec = importlib.util.spec_from_file_location('sbsp_backface_test', ROOT / '__init__.py',
                                             submodule_search_locations=[str(ROOT)])
addon = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = addon
spec.loader.exec_module(addon)
bpy.ops.wm.read_factory_settings(use_empty=True)
scene = bpy.context.scene
scene.render.engine = os.environ.get('SBSP_TEST_ENGINE', 'CYCLES')
scene.cycles.device = 'CPU'
scene.cycles.samples = 128
scene.cycles.use_denoising = False
scene.cycles.use_adaptive_sampling = False
if scene.render.engine == 'BLENDER_EEVEE':
    scene.eevee.taa_render_samples = 128
scene.render.film_transparent = True
scene.render.resolution_x = scene.render.resolution_y = 16
scene.render.resolution_percentage = 100
scene.render.image_settings.file_format = 'OPEN_EXR'
scene.render.image_settings.color_mode = 'RGBA'

image = bpy.data.images.new('Half-transparent texture', width=2, height=2, alpha=True)
image.pixels[:] = [0.7, 0.5, 0.3, 0.5] * 4
image.update()
lightmap = bpy.data.images.new('Lightmap', width=1, height=1)
lightmap.pixels[:] = [1, 1, 1, 1]


def plane(name, z, reverse=False):
    mesh = bpy.data.meshes.new(name)
    verts = [(-1, -1, z), (1, -1, z), (1, 1, z), (-1, 1, z)]
    mesh.from_pydata(verts, [], [(3, 2, 1, 0) if reverse else (0, 1, 2, 3)])
    uv = mesh.uv_layers.new(name='material')
    for loop in mesh.loops:
        uv.data[loop.index].uv = (0.5, 0.5)
    obj = bpy.data.objects.new(name, mesh)
    scene.collection.objects.link(obj)
    return obj


front = plane('Front', 0)
back = plane('Opposing back', -0.01, reverse=True)
camera_data = bpy.data.cameras.new('Camera')
camera_data.type = 'ORTHO'
camera_data.ortho_scale = 2
camera = bpy.data.objects.new('Camera', camera_data)
camera.location = (0, 0, 3)
scene.collection.objects.link(camera)
scene.camera = camera


def brush(name, parameters):
    material = bpy.data.materials.new(name)
    addon.lightmaps.lightmap_preview.build_material(material, image, lightmap=lightmap, parameters=parameters, textures={})
    return material


ordinary = brush('Culled', {'$translucent': '1'})
two_sided = brush('No cull', {'$translucent': '1', '$nocull': '1'})
alpha_test = brush('Alpha test', {'$alphatest': '1', '$alphatestreference': '0.25'})
prop = bpy.data.materials.new('Translucent prop')
addon.materials.vertexlit_material.build_vertex_material(prop, image, parameters={'$translucent': '1'}, textures={})
opaque = brush('Opaque', {})
for material in (ordinary, alpha_test, prop):
    assert material.use_backface_culling
    assert material.use_backface_culling_shadow
    assert material.node_tree.nodes.get('Source backface culling')
    assert material.node_tree.nodes.get('Source face orientation')
for material in (two_sided, opaque):
    assert not material.use_backface_culling
    assert not material.node_tree.nodes.get('Source backface culling')


with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as directory:
    scene.render.filepath = str(Path(directory) / 'alpha.exr')

    def alpha(material, *, front_visible=True, back_visible=True):
        front.hide_render, back.hide_render = not front_visible, not back_visible
        for obj in (front, back):
            obj.data.materials.clear()
            obj.data.materials.append(material)
        bpy.ops.render.render(write_still=True)
        rendered = bpy.data.images.load(scene.render.filepath, check_existing=False)
        pixels = rendered.pixels[:]
        result = sum(pixels[(y * 16 + x) * 4 + 3] for y in range(6, 10) for x in range(6, 10)) / 16
        bpy.data.images.remove(rendered)
        return result

    # The front face contributes one 50% layer; its opposing back face does
    # not add a second layer. $nocull intentionally keeps both contributions.
    assert abs(alpha(ordinary, back_visible=False) - 0.5) < 0.1
    assert alpha(ordinary, front_visible=False) < 0.05
    assert abs(alpha(ordinary) - 0.5) < 0.1
    addon.lightmaps.lightmap_preview.set_material_lighting(ordinary, True)
    assert abs(alpha(ordinary) - 0.5) < 0.1
    assert abs(alpha(two_sided) - 0.75) < 0.1
    assert abs(alpha(prop) - 0.5) < 0.1
    addon.lightmaps.lightmap_preview.set_material_lighting(prop, True)
    assert abs(alpha(prop) - 0.5) < 0.1

print('SOURCE_BSP_TRANSLUCENT_BACKFACE_OK', flush=True)
