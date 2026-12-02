"""Render every sky edge/corner with deliberately contaminated border texels.

Blender --background --factory-startup --python-exit-code 1 --python this_file.py.
"""
import importlib.util
import itertools
import math
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace

import bpy
import numpy as np


ROOT = Path(__file__).resolve().parents[2] / 'addon'
spec = importlib.util.spec_from_file_location('sbsp_sky_seams', ROOT / '__init__.py',
                                             submodule_search_locations=[str(ROOT)])
addon = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = addon
spec.loader.exec_module(addon)
bpy.ops.wm.read_factory_settings(use_empty=True)

# Exact ties plus rays on either side of all twelve edges and eight corners.
directions = []
for axes in itertools.combinations(range(3), 2):
    for signs in itertools.product((-1, 1), repeat=2):
        direction = np.zeros(3)
        direction[list(axes)] = signs
        directions.append(direction.copy())
        for axis in axes:
            near = direction.copy()
            near[axis] *= 1.00001
            directions.append(near)
for signs in itertools.product((-1, 1), repeat=3):
    direction = np.array(signs, dtype=float)
    directions.append(direction.copy())
    for axis in range(3):
        near = direction.copy()
        near[axis] *= 1.00001
        directions.append(near)
assert len(directions) == 68
directions.extend(np.array(direction, dtype=float) for direction in (
    (1, 0, 0), (-1, 0, 0), (0, 1, 0), (0, -1, 0), (0, 0, 1), (0, 0, -1),
    (1, .25, -.5), (-1, -.25, .5), (.25, 1, -.5), (-.25, -1, .5),
    (.25, -.5, 1), (-.25, .5, -1), (2, -1, .3), (-2, -1, -.3),
    (.7, 3, .9), (-.7, -3, -.9), (-.9, .7, 2), (.9, -.7, -2),
    (0, 0, 0), (1e-10, -2e-10, 3e-10), (5e-9, -7e-9, 9e-9),
    (9e-9, 2e-9, -4e-9), (1e-8, 0, 0), (1e-9, -1e-9, 1e-9)))

columns = math.ceil(math.sqrt(len(directions)))
vertices, polygons = [], []
for index in range(len(directions)):
    x, y = index % columns - columns / 2, index // columns - columns / 2
    start = len(vertices)
    vertices.extend(((x, y, 0), (x + 1, y, 0), (x + 1, y + 1, 0), (x, y + 1, 0)))
    polygons.append(tuple(range(start, start + 4)))
mesh = bpy.data.meshes.new('Sky edge samples')
mesh.from_pydata(vertices, [], polygons)
attribute = mesh.attributes.new(name='sky_test_direction', type='FLOAT_VECTOR', domain='FACE')
attribute.data.foreach_set('vector', np.asarray(directions, dtype=np.float32).ravel())
obj = bpy.data.objects.new('Sky edge samples', mesh)
bpy.context.scene.collection.objects.link(obj)
material = bpy.data.materials.new('Sample sky colors')
material.node_tree.nodes.clear()
nodes, links = material.node_tree.nodes, material.node_tree.links
direction = nodes.new('ShaderNodeAttribute')
direction.attribute_name = attribute.name
sky_node = nodes.new('ShaderNodeGroup')
emission = nodes.new('ShaderNodeEmission')
output = nodes.new('ShaderNodeOutputMaterial')
links.new(emission.outputs[0], output.inputs['Surface'])
mesh.materials.append(material)

scene = bpy.context.scene
scene.render.engine = os.environ.get('SBSP_TEST_ENGINE', 'CYCLES')
scene.cycles.device = 'CPU'
scene.cycles.samples = 1
scene.cycles.use_denoising = False
scene.cycles.use_adaptive_sampling = False
if scene.render.engine == 'BLENDER_EEVEE':
    scene.eevee.taa_render_samples = 1
scene.render.resolution_x = scene.render.resolution_y = columns * 8
scene.render.resolution_percentage = 100
camera_data = bpy.data.cameras.new('Sky sample camera')
camera_data.type = 'ORTHO'
camera_data.ortho_scale = columns
camera = bpy.data.objects.new('Sky sample camera', camera_data)
scene.collection.objects.link(camera)
camera.location = (0, 0, 10)
scene.camera = camera


class FakeLoader:
    def load_bytes(self, data, source, role):
        return data


sky = {'name': 'contaminated borders', 'faces': {}}
for side in addon.lighting.skybox_assets.FACE_NAMES:
    image = bpy.data.images.new('Border fixture ' + side, width=1024, height=1024,
                                alpha=True, float_buffer=True, is_data=True)
    image.alpha_mode = 'CHANNEL_PACKED'
    pixels = np.empty((1024, 1024, 4), np.float32)
    pixels[:] = (0.25, 0.5, 0.75, 0.5)
    pixels[[0, -1], :, :3] = (1, 0, 1)
    pixels[:, [0, -1], :3] = (0, 1, 0)
    image.pixels.foreach_set(pixels.ravel())
    image.update()
    sky['faces'][side] = {'texture': SimpleNamespace(data=image, source=side),
                          'parameter': '$basetexture', 'values': {}}

with tempfile.TemporaryDirectory(dir=os.environ.get('SBSP_TEST_TMP'), ignore_cleanup_errors=True) as temporary:
    for compressed in (False, True):
        for flags in (0xC, 0x4, 0x8, 0):
            for record in sky['faces'].values():
                record['parameter'] = '$hdrcompressedtexture' if compressed else '$basetexture'
                record['texture'].data['sbsp_vtf_flags'] = flags
            group, warnings = addon.lighting.skybox_nodes.create_sky_group(sky, 'seam-test', FakeLoader())
            assert group and not warnings, warnings
            for link in group.links:
                assert link.from_node.location.x + link.from_node.width + 50 <= link.to_node.location.x, (
                    link.from_node.name, link.to_node.name)
            sky_node.node_tree = group
            links.new(direction.outputs['Vector'], sky_node.inputs['Direction'])
            links.new(sky_node.outputs['Color'], emission.inputs['Color'])
            scene.render.filepath = str(Path(temporary) / 'sky-seams.exr')
            scene.render.image_settings.file_format = 'OPEN_EXR'
            scene.render.image_settings.color_mode = 'RGBA'
            scene.render.image_settings.color_depth = '32'
            bpy.ops.render.render(write_still=True)
            result = bpy.data.images.load(scene.render.filepath, check_existing=False)
            pixels = np.asarray(result.pixels[:]).reshape(columns * 8, columns * 8, 4)
            samples = np.array([pixels[(index // columns) * 8 + 4, (index % columns) * 8 + 4, :3]
                                for index in range(len(directions))])
            bpy.data.images.remove(result)
            expected = (1, 2, 3) if compressed else (0.25, 0.5, 0.75)
            np.testing.assert_allclose(samples, np.broadcast_to(expected, samples.shape), atol=1e-5,
                                       err_msg=f'HDR={compressed}, flags={flags}')
            print('SKY_SEAMS_OK', 'HDR' if compressed else 'LDR', hex(flags), len(directions), flush=True)

    # Distinct UV gradients verify face selection, orientation, border inset and
    # the near-zero denominator without relying on a normalized camera ray.
    gradient = {'name': 'direction gradients', 'faces': {}}
    size = 32
    for index, side in enumerate(addon.lighting.skybox_assets.FACE_NAMES):
        image = bpy.data.images.new('Gradient ' + side, width=size, height=size,
                                    alpha=True, float_buffer=True, is_data=True)
        pixels = [(float(index + 1) / 10, (x + .5) / size, (y + .5) / size, 1)
                  for y in range(size) for x in range(size)]
        image.pixels.foreach_set(np.asarray(pixels, dtype=np.float32).ravel())
        image.update()
        image['sbsp_vtf_flags'] = 0xC
        gradient['faces'][side] = {'texture': SimpleNamespace(data=image, source=side),
                                   'parameter': '$basetexture', 'values': {}}
    group, warnings = addon.lighting.skybox_nodes.create_sky_group(gradient, 'direction-test', FakeLoader())
    assert group and not warnings, warnings
    sky_node.node_tree = group
    links.new(direction.outputs['Vector'], sky_node.inputs['Direction'])
    links.new(sky_node.outputs['Color'], emission.inputs['Color'])
    bpy.ops.render.render(write_still=True)
    result = bpy.data.images.load(scene.render.filepath, check_existing=False)
    pixels = np.asarray(result.pixels[:]).reshape(columns * 8, columns * 8, 4)
    samples = np.array([pixels[(index // columns) * 8 + 4, (index % columns) * 8 + 4, :3]
                        for index in range(len(directions))])
    bpy.data.images.remove(result)

    def expected(direction, transformed=False):
        x, y, z = np.asarray(direction, dtype=np.float32)
        ax, ay, az = abs(x), abs(y), abs(z)
        major = max(ax, ay, az, 1e-8)
        nx, ny, nz = x / major, y / major, z / major
        if az > max(ax, ay):
            side, s, t = (4, -ny, -nx) if z > 0 else (5, -ny, nx)
        elif ax > ay:
            side, s, t = (0, -ny, nz) if x > 0 else (1, ny, nz)
        else:
            side, s, t = (2, nx, nz) if y > 0 else (3, -nx, nz)
        inset = 0.5 - 1 / 512
        u, v = .5 + inset * s, .5 + inset * t
        if transformed:
            x, y = (u - .25) * .6, (v - .3) * 1.3
            angle = -math.radians(37)
            u = .4 + math.cos(angle) * x - math.sin(angle) * y
            v = .5 + math.sin(angle) * x + math.cos(angle) * y
        low, high = .5 / size, 1 - .5 / size
        u, v = min(high, max(low, u)), min(high, max(low, v))
        return (float(side + 1) / 10, u, v)

    # Eevee stores the intermediate color in half precision.
    tolerance = 6e-4 if scene.render.engine == 'BLENDER_EEVEE' else 3e-5
    np.testing.assert_allclose(samples, np.asarray([expected(value) for value in directions]), atol=tolerance)
    print('SKY_DIRECTION_GRADIENTS_OK', len(directions), flush=True)

    for record in gradient['faces'].values():
        record['values']['$basetexturetransform'] = (
            'center 0.25 0.7 scale 0.6 1.3 rotate 37 translate 0.15 -0.2')
    group, warnings = addon.lighting.skybox_nodes.create_sky_group(gradient, 'transform-test', FakeLoader())
    assert group and not warnings, warnings
    sky_node.node_tree = group
    links.new(direction.outputs['Vector'], sky_node.inputs['Direction'])
    links.new(sky_node.outputs['Color'], emission.inputs['Color'])
    bpy.ops.render.render(write_still=True)
    result = bpy.data.images.load(scene.render.filepath, check_existing=False)
    pixels = np.asarray(result.pixels[:]).reshape(columns * 8, columns * 8, 4)
    samples = np.array([pixels[(index // columns) * 8 + 4, (index % columns) * 8 + 4, :3]
                        for index in range(len(directions))])
    bpy.data.images.remove(result)
    np.testing.assert_allclose(samples, np.asarray([expected(value, transformed=True) for value in directions]),
                               atol=tolerance)
    print('SKY_TRANSFORM_GRADIENTS_OK', len(directions), flush=True)

print('SOURCE_BSP_SKY_SEAMS_OK', bpy.app.version_string, flush=True)
