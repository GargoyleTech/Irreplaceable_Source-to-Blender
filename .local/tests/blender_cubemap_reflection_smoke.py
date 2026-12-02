"""Render Source cubemap orientation, contrast, saturation and transparency."""
import importlib.util
import os
from pathlib import Path
import sys
import tempfile

import bpy


ROOT = Path(__file__).resolve().parents[2] / 'addon'
if os.environ.get('SBSP_TEST_TMP'):
    tempfile.tempdir = os.environ['SBSP_TEST_TMP']
spec = importlib.util.spec_from_file_location('sbsp_cubemap_test', ROOT / '__init__.py',
                                             submodule_search_locations=[str(ROOT)])
addon = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = addon
spec.loader.exec_module(addon)
bpy.ops.wm.read_factory_settings(use_empty=True)
scene = bpy.context.scene
scene.render.engine = os.environ.get('SBSP_TEST_ENGINE', 'CYCLES')
scene.cycles.device = 'CPU'
scene.cycles.samples = 256
scene.cycles.use_denoising = False
scene.cycles.use_adaptive_sampling = False
if scene.render.engine == 'BLENDER_EEVEE':
    scene.eevee.taa_render_samples = 256
scene.render.resolution_x = scene.render.resolution_y = 8
scene.render.resolution_percentage = 100
scene.render.image_settings.file_format = 'OPEN_EXR'
scene.render.image_settings.color_mode = 'RGBA'
scene.world = bpy.data.worlds.new('Black world')
scene.world.node_tree.nodes['Background'].inputs['Strength'].default_value = 0


def face(index):
    image = bpy.data.images.new(f'Cube face {index}', width=4, height=4, alpha=True, float_buffer=True)
    image.colorspace_settings.name = 'Linear Rec.709'
    image.pixels[:] = [value for y in range(4) for x in range(4)
                       for value in ((index + 1) / 10, 0.25 + (x + 0.5) / 8,
                                     0.125 + (y + 0.5) / 16, 1)]
    image.update()
    return image


faces = [face(i) for i in range(6)]
# A group saved by the old generator must not be mistaken for the compact one.
legacy = bpy.data.node_groups.new('Legacy cubemap', 'ShaderNodeTree')
legacy['sbsp_cubemap_schema'] = 1
for i, image in enumerate(faces):
    legacy[f'sbsp_cubemap_face{i}'] = image
cube = addon.lighting.cubemap_nodes.cubemap_group(faces)
assert cube != legacy and legacy['sbsp_cubemap_schema'] == 1
assert addon.lighting.cubemap_nodes.cubemap_group(faces) == cube
assert len(cube.nodes) <= 28
assert sum(node.bl_idname == 'ShaderNodeMapRange' for node in cube.nodes) == 1
assert sum(node.bl_idname == 'ShaderNodeTexImage' for node in cube.nodes) == 6
for link in cube.links:
    assert link.from_node.location.x + link.from_node.width + 50 <= link.to_node.location.x, (
        link.from_node.name, link.to_node.name)
mesh = bpy.data.meshes.new('Quad')
mesh.from_pydata([(-1, -1, 0), (1, -1, 0), (1, 1, 0), (-1, 1, 0)], [], [(0, 1, 2, 3)])
obj = bpy.data.objects.new('Quad', mesh)
scene.collection.objects.link(obj)
camera_data = bpy.data.cameras.new('Camera')
camera_data.type = 'ORTHO'
camera_data.ortho_scale = 2
camera = bpy.data.objects.new('Camera', camera_data)
camera.location = (0, 0, 3)
scene.collection.objects.link(camera)
scene.camera = camera

sample_material = bpy.data.materials.new('Sample cubemap')
nodes = sample_material.node_tree.nodes
nodes.clear()
sample = nodes.new('ShaderNodeGroup')
sample.node_tree = cube
emission = nodes.new('ShaderNodeEmission')
output = nodes.new('ShaderNodeOutputMaterial')
sample_material.node_tree.links.new(sample.outputs['Color'], emission.inputs['Color'])
sample_material.node_tree.links.new(emission.outputs[0], output.inputs['Surface'])
mesh.materials.append(sample_material)


with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as directory:
    scene.render.filepath = str(Path(directory) / 'cubemap.exr')

    def render():
        bpy.ops.render.render(write_still=True)
        image = bpy.data.images.load(scene.render.filepath, check_existing=False)
        pixels = image.pixels[:]
        result = tuple(sum(pixels[(y * 8 + x) * 4 + channel]
                           for y in range(3, 5) for x in range(3, 5)) / 4
                       for channel in range(3))
        bpy.data.images.remove(image)
        return result

    def close(actual, expected, tolerance=0.01):
        assert max(abs(a-b) for a, b in zip(actual, expected)) < tolerance, (actual, expected)

    def expected_cube(direction):
        x, y, z = direction
        ax, ay, az = abs(x), abs(y), abs(z)
        major = max(ax, ay, az, 1e-8)
        # The original shader favors Y over X on ties, and either over Z.
        if az > max(ax, ay):
            index = 4 if z > 0 else 5
            s, t = (x if z > 0 else -x), y
        elif ax > ay:
            index = 0 if x > 0 else 1
            s, t = (-z if x > 0 else z), y
        else:
            index = 2 if y > 0 else 3
            s, t = x, (-z if y > 0 else z)
        # The fixtures are 4x4 gradients sampled with EXTEND. At the edges,
        # interpolation is bounded by the centers of the outermost texels.
        u = min(.875, max(.125, .5 + .5 * s / major))
        v = min(.875, max(.125, .5 + .5 * t / major))
        return ((index + 1) / 10, .25 + u / 2, .125 + v / 4)

    directions = (
        (1, .25, -.25), (-1, .25, .25), (.25, 1, -.25),
        (.25, -1, .25), (.25, .25, 1), (-.25, .25, -1),
        (2, -1, .3), (-2, -1, -.3), (.7, 3, .9),
        (-.7, -3, -.9), (-.9, .7, 2), (.9, -.7, -2),
        (1, 1, .5), (-1, -1, .5), (1, 0, 1), (0, 1, 1),
        (1, 1, 1), (-1, -1, -1), (0, 0, 0),
        (1e-10, -2e-10, 3e-10), (5e-9, -7e-9, 9e-9),
        (9e-9, 2e-9, -4e-9), (1e-8, 0, 0), (1e-9, -1e-9, 1e-9),
    )
    for direction in directions:
        sample.inputs['Direction'].default_value = direction
        close(render(), expected_cube(direction))

    base = bpy.data.images.new('Half-alpha black base', width=1, height=1, alpha=True, float_buffer=True)
    base.pixels[:] = (0, 0, 0, 0.5)
    base.update()
    lightmap = bpy.data.images.new('Black lightmap', width=1, height=1, alpha=True, float_buffer=True)
    lightmap.pixels[:] = (0, 0, 0, 1)
    lightmap.update()
    parameters = {'$envmap': 'fixture/cube', '$envmaptint': '[0.8 0.8 0.8]',
                  '$envmapcontrast': '1', '$envmapsaturation': '0.5', '$translucent': '1'}
    textures = {f'$envmap_face{i}': image for i, image in enumerate(faces)}
    material = bpy.data.materials.new('Source window')
    addon.lightmaps.lightmap_preview.build_material(material, base, lightmap=lightmap, parameters=parameters, textures=textures)
    mesh.materials[0] = material
    assert material.node_tree.nodes['$envmap'].type == 'EMISSION'
    assert material.use_backface_culling
    assert material.node_tree.nodes['Source cubemap'].node_tree == cube
    # +Z at the camera gives (.5, .5, .25); the Source shader tints,
    # squares, desaturates and then blends the result with 50% alpha.
    expected = (.07658, .07658, .04658)
    close(render(), expected, 0.025)
    addon.lightmaps.lightmap_preview.set_material_lighting(material, True)
    close(render(), expected, 0.025)
    addon.lightmaps.lightmap_preview.build_material(material, base, lightmap=lightmap, mode='ORIGINAL')
    assert material.node_tree.nodes['Source cubemap'].node_tree == cube
    close(render(), expected, 0.025)

    mask = bpy.data.images.new('Half-strength mask', width=1, height=1, alpha=True, float_buffer=True, is_data=True)
    mask.pixels[:] = (0.5, 0.5, 0.5, 1)
    mask.update()
    masked = bpy.data.materials.new('Masked Source window')
    addon.lightmaps.lightmap_preview.build_material(masked, base, lightmap=lightmap, parameters=parameters,
                                          textures={**textures, '$envmapmask': mask})
    mesh.materials[0] = masked
    # The mask is applied before contrast, so a 50% mask yields 25% of the
    # reflected color when contrast is 1, not 50%.
    close(render(), tuple(value * 0.25 for value in expected), 0.008)

    fallback = bpy.data.materials.new('Unresolved cubemap')
    addon.lightmaps.lightmap_preview.build_material(fallback, base, parameters={'$envmap': 'env_cubemap'}, textures={})
    assert fallback.node_tree.nodes['$envmap'].type == 'BSDF_GLOSSY'

    hdr = bpy.data.images.new('HDR cubemap face', width=1, height=1, alpha=True, float_buffer=True)
    hdr.colorspace_settings.name = 'Linear Rec.709'
    hdr.pixels[:] = (1.5, 2.5, 4.0, 1)
    hdr.update()
    sample.node_tree = addon.lighting.cubemap_nodes.cubemap_group([hdr] * 6)
    sample.inputs['Direction'].default_value = (1, .25, -.25)
    mesh.materials[0] = sample_material
    close(render(), (1.5, 2.5, 4.0))

print('SOURCE_BSP_CUBEMAP_REFLECTION_OK', flush=True)
