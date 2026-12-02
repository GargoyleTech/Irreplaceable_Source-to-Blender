"""Signed falloff, Lakeside's compiled lights, and in-place v1/v2 repair.

Blender --background --factory-startup --python-exit-code 1 --python this_file.py
  -- <optional koth_lakeside_event.bsp>
"""
import importlib
import os
from pathlib import Path
import sys
import tempfile
import types

import bpy
import numpy as np


ROOT = Path(__file__).resolve().parents[2] / 'addon'
if os.environ.get('SBSP_TEST_TMP'):
    tempfile.tempdir = os.environ['SBSP_TEST_TMP']
package = types.ModuleType('sbsp_negative_test')
package.__path__ = [str(ROOT)]
sys.modules[package.__name__] = package
data = importlib.import_module(package.__name__ + '.lighting.light_data')
imp = importlib.import_module(package.__name__ + '.lighting.light_import')
storage = importlib.import_module(package.__name__ + '.bsp.bsp_lightmap_io')

bpy.ops.wm.read_factory_settings(use_empty=True)
scene = bpy.context.scene
scene.render.engine = 'CYCLES'
scene.cycles.device = 'CPU'
scene.cycles.samples = 64
scene.cycles.use_denoising = False
scene.cycles.use_adaptive_sampling = False
scene.cycles.max_bounces = 0
scene.render.resolution_x = scene.render.resolution_y = 16
scene.render.resolution_percentage = 100
world = bpy.data.worlds.new('Controlled ambient')
world.node_tree.nodes['Background'].inputs['Color'].default_value = (1, 1, 1, 1)
world.node_tree.nodes['Background'].inputs['Strength'].default_value = 4
scene.world = world
bpy.ops.mesh.primitive_plane_add(size=0.001)
receiver = bpy.context.object
material = bpy.data.materials.new('White diffuse receiver')
material.node_tree.nodes.clear()
diffuse = material.node_tree.nodes.new('ShaderNodeBsdfDiffuse')
diffuse.inputs['Color'].default_value = (1, 1, 1, 1)
output = material.node_tree.nodes.new('ShaderNodeOutputMaterial')
material.node_tree.links.new(diffuse.outputs[0], output.inputs['Surface'])
receiver.data.materials.append(material)
camera_data = bpy.data.cameras.new('Measurement camera')
camera_data.type = 'ORTHO'
camera_data.ortho_scale = 0.0001
camera_data.clip_start = 0.0001
camera = bpy.data.objects.new(camera_data.name, camera_data)
scene.collection.objects.link(camera)
camera.location = (0, 0, 0.01)
scene.camera = camera
lamp = imp.create_source_light(data.SourceLight('POINT', origin=(0, 0, 20),
    intensity=(1, 1, 1), constant=0, linear=-2), scene.collection, {'import_id': 'negative-test'})
# Exact distance-response checks assume a point emitter.
lamp.data.shadow_soft_size = 0.0
control = lamp.data.node_tree.nodes['Source Light']
group = control.node_tree


def measure(expected):
    scene.render.filepath = str(Path(temporary) / 'negative-light.exr')
    scene.render.image_settings.file_format = 'OPEN_EXR'
    scene.render.image_settings.color_mode = 'RGBA'
    scene.render.image_settings.color_depth = '32'
    bpy.ops.render.render(write_still=True)
    image = bpy.data.images.load(scene.render.filepath, check_existing=False)
    actual = np.asarray(image.pixels[(8 * 16 + 8) * 4:(8 * 16 + 8) * 4 + 3])
    bpy.data.images.remove(image)
    np.testing.assert_allclose(actual, expected, atol=0.0002, rtol=0.0002)
    return actual.tolist()


def controls(node):
    return {socket.name: tuple(socket.default_value) if socket.type == 'RGBA' else socket.default_value
            for socket in node.inputs}


def make_old_reciprocal(node):
    guard = node.inputs[1].links[0].from_node
    magnitude = guard.inputs[0].links[0].from_node
    group.links.new(magnitude.inputs[0].links[0].from_socket, guard.inputs[0])
    group.links.remove(node.inputs[0].links[0])
    node.inputs[0].default_value = 1


with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as temporary:
    for tree in (False, True):
        scene.cycles.use_light_tree = tree
        for distance in (20, 100, 0.25):
            lamp.location.z = distance
            actual = measure((4 - 1 / (2 * max(1, distance)),) * 3)
            print('NEGATIVE_FALLOFF_OK', tree, distance, actual, flush=True)
        # Check both signs and the zero crossing using one unchanged light.
        control.inputs['Constant'].default_value = 2
        control.inputs['Linear'].default_value = -1
        for distance, contribution in ((1, 1), (2, 0), (4, -0.5)):
            lamp.location.z = distance
            measure((4 + contribution,) * 3)
        control.inputs['Constant'].default_value = 0
        control.inputs['Linear'].default_value = -2

    # Reconstruct v2's old guard and unsigned importance estimate.
    make_old_reciprocal(group.nodes['Source distance attenuation'])
    make_old_reciprocal(group.nodes['Sampling reference attenuation'])
    gain = group.nodes['Constant sampling normalization']
    magnitude = gain.inputs[0].links[0].from_node.inputs[0].links[0].from_node
    raw_gain = magnitude.inputs[0].links[0].from_socket
    for socket in gain.inputs[:2]:
        for link in list(socket.links):
            group.links.remove(link)
    gain.operation = 'MAXIMUM'
    group.links.new(raw_gain, gain.inputs[0])
    gain.inputs[1].default_value = 1.0e-20
    group['sbsp_light_group_version'] = 2
    pointer, values = group.as_pointer(), controls(control)
    custom = group.nodes.new('ShaderNodeValue')
    custom.name = 'Preserved user node'
    custom.outputs[0].default_value = 0.75
    imp.register()
    assert group.as_pointer() == pointer and group['sbsp_light_group_version'] == imp.GROUP_VERSION
    assert controls(control) == values
    assert group.nodes[custom.name] == custom
    assert imp.upgrade_light_sampling() == 0
    lamp.location.z = 20
    measure((3.975,) * 3)

    # A manually replaced emission output is left intact.
    edited = group.copy()
    edited['sbsp_light_group_version'] = 2
    emission = edited.nodes['Source light emission']
    edited.links.remove(emission.inputs['Strength'].links[0])
    emission.inputs['Strength'].default_value = 7
    assert imp.upgrade_light_sampling() == 0
    assert edited['sbsp_light_group_version'] == 2 and emission.inputs['Strength'].default_value == 7

    # Opening v1 wiring also repairs the shared group without losing controls.
    emission = group.nodes['Source light emission']
    final = emission.inputs['Strength'].links[0].from_node
    scaled_color = emission.inputs['Color'].links[0].from_node
    color_gain = scaled_color.inputs['Scale'].links[0].from_node
    multiply = group.nodes.new('ShaderNodeMath')
    multiply.operation = 'MULTIPLY'
    group.links.new(final.inputs[0].links[0].from_socket, multiply.inputs[0])
    group.links.new(color_gain.inputs[0].links[0].from_socket, multiply.inputs[1])
    group.links.new(multiply.outputs[0], emission.inputs['Strength'])
    group.links.new(group.nodes['Source controls'].outputs['Color'], emission.inputs['Color'])
    group['sbsp_light_group_version'] = 1
    name = group.name
    lamp_name = lamp.name
    path = Path(temporary) / 'legacy-negative-light.blend'
    bpy.ops.wm.save_as_mainfile(filepath=str(path))
    bpy.ops.wm.open_mainfile(filepath=str(path))
    scene = bpy.context.scene
    lamp = bpy.data.objects[lamp_name]
    control = lamp.data.node_tree.nodes['Source Light']
    assert bpy.data.node_groups[name]['sbsp_light_group_version'] == imp.GROUP_VERSION
    assert controls(control) == values
    measure((3.975,) * 3)

    args = sys.argv[sys.argv.index('--') + 1:] if '--' in sys.argv else []
    if args:
        lamp.hide_render = True
        for mode in ('HDR', 'LDR'):
            document = storage.read_document(args[0], mode)
            lights, warnings = data.lights_from_document(document)
            assert not warnings, warnings
            negative = [light for light in lights if light.linear == -2 and light.constant == light.quadratic == 0]
            assert {light.index for light in negative} == {143, 292, 314, 316, 331, 333}
            summary = imp.import_source_lights(bpy.context, document, {'import_id': 'lakeside-test'}, parsed=(negative, []))
            for obj in summary['objects']:
                obj.hide_render = True
            for index in (314, 316):
                obj = next(obj for obj in summary['objects'] if obj['sbsp_worldlight_index'] == index)
                assert obj.name.startswith(f'Source Point {index}')
                node = obj.data.node_tree.nodes['Source Light']
                assert node.inputs['Linear'].default_value == -2
                obj.location = (0, 0, 20)
                obj.hide_render = False
                node.inputs['Brightness Scale'].default_value = 1000
                light = next(light for light in negative if light.index == index)
                expected = 4 - np.asarray(light.intensity) * 25
                actual = measure(expected)
                print('LAKESIDE_SIGNED_LIGHT_OK', mode, index, actual, flush=True)
                obj.hide_render = True

imp.unregister()
print('SOURCE_BSP_NEGATIVE_LIGHT_OK', bpy.app.version_string, flush=True)
