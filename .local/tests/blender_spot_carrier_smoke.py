"""Compare native Source spots with point carriers and exercise Light Tree.

Run with --background --factory-startup --python-exit-code 1 --python this_file.py.
Pass -- --gpu to repeat on OptiX. All files and scene changes are temporary.
"""
from dataclasses import replace
import importlib
import json
import math
from pathlib import Path
import sys
import tempfile
import types

import bpy
import numpy as np


ROOT = Path(__file__).resolve().parents[2] / 'addon'
package = types.ModuleType('source_spot_carrier_test')
package.__path__ = [str(ROOT)]
sys.modules[package.__name__] = package
data = importlib.import_module(package.__name__ + '.lighting.light_data')
imp = importlib.import_module(package.__name__ + '.lighting.light_import')

bpy.ops.wm.read_factory_settings(use_empty=True)
scene = bpy.context.scene
scene.render.engine = 'CYCLES'
scene.cycles.device = 'CPU'
scene.cycles.samples = 64
scene.cycles.use_denoising = False
scene.cycles.use_adaptive_sampling = False
scene.cycles.max_bounces = 0
scene.cycles.use_light_tree = False
scene.render.resolution_x = scene.render.resolution_y = 16
scene.render.resolution_percentage = 100
scene.render.image_settings.file_format = 'OPEN_EXR'
scene.render.image_settings.color_depth = '32'
scene.world = bpy.data.worlds.new('Black measurement world')
scene.world.node_tree.nodes['Background'].inputs['Strength'].default_value = 0

if '--gpu' in sys.argv:
    preferences = bpy.context.preferences.addons['cycles'].preferences
    preferences.compute_device_type = 'OPTIX'
    preferences.get_devices()
    assert any(device.type == 'OPTIX' for device in preferences.devices), 'No OptiX device'
    for device in preferences.devices:
        device.use = device.type == 'OPTIX'
    scene.cycles.device = 'GPU'

material = bpy.data.materials.new('White measurement receiver')
nodes, links = material.node_tree.nodes, material.node_tree.links
nodes.clear()
diffuse = nodes.new('ShaderNodeBsdfDiffuse')
diffuse.inputs['Color'].default_value = (1, 1, 1, 1)
output = nodes.new('ShaderNodeOutputMaterial')
links.new(diffuse.outputs[0], output.inputs['Surface'])
bpy.ops.mesh.primitive_plane_add(size=1)
bpy.context.object.data.materials.append(material)
camera_data = bpy.data.cameras.new('Measurement camera')
camera_data.type = 'ORTHO'
camera_data.ortho_scale = 0.0001
camera = bpy.data.objects.new(camera_data.name, camera_data)
scene.collection.objects.link(camera)
camera.location = (0, 0, 1)
scene.camera = camera

source = data.SourceLight('SPOT', name='Native Source spot', origin=(0, 0, 10),
                          intensity=(1, 0.5, 0.25),
                          inner_cos=math.cos(math.radians(10)),
                          outer_cos=math.cos(math.radians(40)), exponent=2)
native = imp.create_source_light(source, scene.collection, {'import_id': 'spot-test'})
reference = imp.create_source_light(replace(source, kind='POINT', name='Point reference'),
                                    scene.collection, {'import_id': 'spot-test'},
                                    normalize_direction=True)
assert native.data.type == 'SPOT' and reference.data.type == 'POINT'
assert native.data.spot_blend == 0
assert abs(native.data.shadow_soft_size - 0.2 / 0.0254) < 1e-5
assert abs(reference.data.shadow_soft_size - 0.2 / 0.0254) < 1e-5
# Start with point emitters for the exact response and cone-boundary checks.
native.data.shadow_soft_size = reference.data.shadow_soft_size = 0.0
assert native.data.normalize and native.data.energy == 1
assert native.data.node_tree.nodes['Source Light'].node_tree['sbsp_normalize_direction']
control = native.data.node_tree.nodes['Source Light']
reference_control = reference.data.node_tree.nodes['Source Light']
defaults = {socket.name: tuple(socket.default_value) if socket.type == 'RGBA' else socket.default_value
            for socket in control.inputs}
for name, value in defaults.items():
    reference_control.inputs[name].default_value = value


def render():
    bpy.ops.render.render(write_still=True)
    image = bpy.data.images.load(scene.render.filepath, check_existing=False)
    pixels = np.asarray(image.pixels[:]).reshape(-1, 4)[:, :3]
    bpy.data.images.remove(image)
    return pixels


def compare(label):
    reference.hide_render, native.hide_render = False, True
    point_pixels = render()
    reference.hide_render, native.hide_render = True, False
    spot_pixels = render()
    np.testing.assert_allclose(spot_pixels, point_pixels, rtol=2e-5, atol=2e-6, err_msg=label)
    print('SOURCE_SPOT_RESPONSE_OK', label, float(np.max(np.abs(spot_pixels - point_pixels))), flush=True)
    return spot_pixels


with tempfile.TemporaryDirectory(prefix='sbsp-spot-', dir=ROOT) as temporary:
    assert ROOT in Path(temporary).resolve().parents
    scene.render.filepath = str(Path(temporary) / 'measurement.exr')
    cases = [(f'beam-{angle}', angle, {}) for angle in (0, 9.9, 10, 10.1, 25, 39, 39.9, 40, 40.1, 41, 120)]
    cases += [
        ('hard-cone-inside', 19.9, {'Inner Cone (degrees)': 20, 'Outer Cone (degrees)': 20}),
        ('hard-cone-outside', 20.1, {'Inner Cone (degrees)': 20, 'Outer Cone (degrees)': 20}),
        ('zero-exponent', 25, {'Exponent': 0}),
        ('fractional-exponent', 25, {'Exponent': 0.25}),
        ('narrow-cone', 0.05, {'Inner Cone (degrees)': 0.02, 'Outer Cone (degrees)': 0.1}),
        ('narrow-cone-outside', 0.2, {'Inner Cone (degrees)': 0.02, 'Outer Cone (degrees)': 0.1}),
        ('hemisphere', 80, {'Outer Cone (degrees)': 90}),
        ('hemisphere-edge', 89.9, {'Outer Cone (degrees)': 90}),
        ('hemisphere-outside', 95, {'Outer Cone (degrees)': 90}),
        ('wide-compiled-cone', 60, {'Outer Cone (degrees)': 120}),
        ('linear', 25, {'Constant': 0, 'Linear': 0.01}),
        ('quadratic', 25, {'Constant': 0, 'Quadratic': 0.01}),
        ('signed-falloff', 25, {'Constant': 0, 'Linear': -2}),
        ('distance-fade', 25, {'Fade Start': 5, 'Fade End': 15}),
        ('radius-cutoff', 25, {'Cutoff Distance': 5}),
    ]
    for label, angle, settings in cases:
        for lamp in (native, reference):
            lamp.rotation_euler.y = math.radians(angle)
            controls = lamp.data.node_tree.nodes['Source Light']
            for name, value in (defaults | settings).items():
                controls.inputs[name].default_value = value
        bpy.context.view_layer.update()
        compare(label)

    # Native support must follow later socket edits, including values whose
    # cosine describes the same cone as a negative or wrapped angle.
    for outer in (20, 40, 75, 90, 5, -40, 400):
        for lamp in (native, reference):
            lamp.rotation_euler.y = math.radians(25)
            controls = lamp.data.node_tree.nodes['Source Light']
            for name, value in defaults.items():
                controls.inputs[name].default_value = value
            controls.inputs['Outer Cone (degrees)'].default_value = outer
            lamp.data.node_tree.update_tag()
        bpy.context.view_layer.update()
        expected_size = min(math.pi, 2 * (math.acos(math.cos(math.radians(outer))) + math.radians(1)))
        assert abs(native.data.spot_size - expected_size) < 1e-6, (outer, native.data.spot_size)
        compare(f'edited-cone-{outer}')

    for lamp in (native, reference):
        for name, value in defaults.items():
            lamp.data.node_tree.nodes['Source Light'].inputs[name].default_value = value
    for scale in ((0.5, 0.5, 0.5), (0.5, 1.25, 2.0)):
        for angle in (25, 60):
            for lamp in (native, reference):
                lamp.scale = scale
                lamp.rotation_euler.y = math.radians(angle)
            pixels = compare(f'scaled-{scale}-{angle}')
            if scale == (0.5, 0.5, 0.5):
                expected = data.angular_response(source, math.cos(math.radians(angle)))
                assert abs(float(pixels[:, 0].mean()) - expected) < 0.002

    root = bpy.data.objects.new('Scaled map root', None)
    scene.collection.objects.link(root)
    root.scale = (0.0254,) * 3
    root.rotation_euler.z = math.radians(37)
    for lamp in (native, reference):
        lamp.scale = (1, 1, 1)
        lamp.parent = root
        lamp.rotation_euler.y = math.radians(25)
    compare('scaled-rotated-map-root')
    for lamp in (native, reference):
        lamp.parent = None
        lamp.data.shadow_soft_size = 1
    scene.cycles.samples = 1024
    for angle in (25, 39, 41):
        native.rotation_euler.y = reference.rotation_euler.y = math.radians(angle)
        compare(f'finite-radius-{angle}')
    scene.cycles.samples = 64
    native.data.shadow_soft_size = reference.data.shadow_soft_size = 0

    # Animation and saving use native Blender drivers, with no callback or
    # Python namespace needed when the file is opened again.
    for frame, outer in ((1, 15), (3, 70)):
        control.inputs['Outer Cone (degrees)'].default_value = outer
        control.inputs['Outer Cone (degrees)'].keyframe_insert('default_value', frame=frame)
    for frame in (1, 2, 3):
        scene.frame_set(frame)
        evaluated = native.evaluated_get(bpy.context.evaluated_depsgraph_get()).data
        outer = evaluated.node_tree.nodes['Source Light'].inputs['Outer Cone (degrees)'].default_value
        assert abs(evaluated.spot_size - math.radians(min(180, 2 * (outer + 1)))) < 1e-6
        reference_control.inputs['Outer Cone (degrees)'].default_value = outer
        compare(f'animated-cone-{frame}')
    native_name, reference_name = native.name, reference.name
    saved = str(Path(temporary) / 'native-spot.blend')
    bpy.ops.wm.save_as_mainfile(filepath=saved)
    bpy.ops.wm.open_mainfile(filepath=saved)
    scene = bpy.context.scene
    native, reference = bpy.data.objects[native_name], bpy.data.objects[reference_name]
    control = native.data.node_tree.nodes['Source Light']
    reference_control = reference.data.node_tree.nodes['Source Light']
    scene.frame_set(1)
    driver = native.data.animation_data.drivers.find('spot_size').driver
    assert driver.is_valid and driver.is_simple_expression
    assert driver.variables[0].targets[0].id == native.data
    reference_control.inputs['Outer Cone (degrees)'].default_value = 15
    compare('save-reload-cone')

    native.hide_render = reference.hide_render = True
    scene.render.resolution_x = scene.render.resolution_y = 32
    scene.cycles.use_light_tree = True
    spot_collection = bpy.data.collections.new('Directional carriers')
    point_collection = bpy.data.collections.new('Point references')
    scene.collection.children.link(spot_collection)
    scene.collection.children.link(point_collection)
    for index in range(32):
        intensity = 1 if index == 0 else 0.35 + ((index - 1) % 7) * 0.23
        s = replace(source, intensity=(intensity,) * 3)
        spot = imp.create_source_light(s, spot_collection, {'import_id': 'sampling'})
        point = imp.create_source_light(replace(s, kind='POINT'), point_collection,
                                        {'import_id': 'sampling'}, normalize_direction=True)
        spot.data.shadow_soft_size = point.data.shadow_soft_size = 0.0
        for socket in spot.data.node_tree.nodes['Source Light'].inputs:
            point.data.node_tree.nodes['Source Light'].inputs[socket.name].default_value = socket.default_value
        if index:
            for lamp in (spot, point):
                lamp.rotation_euler.y = math.pi
                lamp.location.x = (((index - 1) % 8) - 3.5) * 0.3
                lamp.location.y = (((index - 1) // 8) - 1.5) * 0.3
    point_collection.hide_render, spot_collection.hide_render = False, True
    point_values = render()[:, 0]
    point_collection.hide_render, spot_collection.hide_render = True, False
    spot_values = render()[:, 0]
    assert abs(float(point_values.mean()) - 1) < 0.04
    assert abs(float(spot_values.mean()) - 1) < 0.01
    assert float(point_values.std()) > 0.02
    assert float(spot_values.std()) < 0.2 * float(point_values.std())
    print('SOURCE_SPOT_LIGHT_TREE', json.dumps(dict(
        point_mean=float(point_values.mean()), point_std=float(point_values.std()),
        spot_mean=float(spot_values.mean()), spot_std=float(spot_values.std()),
        samples=scene.cycles.samples, lights=32)), flush=True)

print('SOURCE_NATIVE_SPOT_OK', scene.cycles.device, bpy.app.version_string, flush=True)
