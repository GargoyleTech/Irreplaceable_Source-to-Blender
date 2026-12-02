"""Cycles regression: Source lights must not depend on a nonzero World."""
import importlib
import json
import math
from pathlib import Path
import sys
import tempfile
import types

import bpy

ROOT = Path(__file__).resolve().parents[2] / 'addon'
package = types.ModuleType('source_sampling_test')
package.__path__ = [str(ROOT)]
sys.modules[package.__name__] = package
data = importlib.import_module(package.__name__ + '.lighting.light_data')
imp = importlib.import_module(package.__name__ + '.lighting.light_import')

bpy.ops.wm.read_factory_settings(use_empty=True)
scene = bpy.context.scene
scene.render.engine = 'CYCLES'
scene.cycles.device = 'CPU'
scene.cycles.samples = 256
scene.cycles.use_denoising = False
scene.cycles.use_adaptive_sampling = False
scene.cycles.max_bounces = 0
scene.render.resolution_x = scene.render.resolution_y = 16
scene.render.resolution_percentage = 100
scene.world = bpy.data.worlds.new('World strength test')
background = scene.world.node_tree.nodes.get('Background')
background.inputs['Color'].default_value = (1, 1, 1, 1)
env = scene.world.node_tree.nodes.new('ShaderNodeTexEnvironment')
env.image = bpy.data.images.load(str(Path(bpy.utils.system_resource('DATAFILES')) / 'studiolights' / 'world' / 'interior.exr'))
scene.world.node_tree.links.new(env.outputs['Color'], background.inputs['Color'])

material = bpy.data.materials.new('White receiver')
tree = material.node_tree
tree.nodes.clear()
diffuse = tree.nodes.new('ShaderNodeBsdfDiffuse')
diffuse.inputs['Color'].default_value = (1, 1, 1, 1)
out = tree.nodes.new('ShaderNodeOutputMaterial')
tree.links.new(diffuse.outputs[0], out.inputs[0])
bpy.ops.mesh.primitive_plane_add(size=4)
receiver = bpy.context.object
receiver.data.materials.append(material)

# A roof blocks environment light at the measured floor, while local lights
# remain below it. Changing World strength should not brighten this receiver.
bpy.ops.mesh.primitive_cube_add(size=2, location=(0, 0, 11))
roof = bpy.context.object
roof.scale = (10000, 10000, 0.1)
roof.data.materials.append(material)
camera_data = bpy.data.cameras.new('Camera')
camera = bpy.data.objects.new('Camera', camera_data)
scene.collection.objects.link(camera)
camera.location = (0, 0, 1)
camera_data.type = 'ORTHO'
camera_data.ortho_scale = 0.001
scene.camera = camera

lamps = []
for index in range(8):
    source = data.SourceLight('SPOT', origin=(0, 0, 10), intensity=(0.125,) * 3,
                              inner_cos=math.cos(math.radians(10)),
                              outer_cos=math.cos(math.radians(40)), exponent=2)
    lamps.append(imp.create_source_light(source, scene.collection, {'import_id': 'sampling'}))
    # Expected sampling values below use ideal point emitters.
    lamps[-1].data.shadow_soft_size = 0.0

sun_data = bpy.data.lights.new('Unrelated Sun above roof', 'SUN')
sun_data.energy = 1
sun = bpy.data.objects.new(sun_data.name, sun_data)
scene.collection.objects.link(sun)
for index, lamp in enumerate(lamps):
    lamp.rotation_euler.y = math.radians(index * 25)

if '--gpu' in sys.argv:
    prefs = bpy.context.preferences.addons['cycles'].preferences
    prefs.compute_device_type = 'OPTIX'
    prefs.get_devices()
    for device in prefs.devices:
        device.use = device.type == 'OPTIX'
    scene.cycles.device = 'GPU'


def make_legacy(group):
    """Reconstruct v1's emission wiring while retaining the same interface."""
    emission = group.nodes['Source light emission']
    sample_strength = emission.inputs['Strength'].links[0].from_node
    strength = sample_strength.inputs[0].links[0].from_socket
    scaled_color = emission.inputs['Color'].links[0].from_node
    color_gain = scaled_color.inputs['Scale'].links[0].from_node
    response = color_gain.inputs[0].links[0].from_socket
    final = group.nodes.new('ShaderNodeMath')
    final.name, final.operation = 'Final light strength', 'MULTIPLY'
    group.links.new(strength, final.inputs[0])
    group.links.new(response, final.inputs[1])
    group.links.new(final.outputs[0], emission.inputs['Strength'])
    group.links.new(group.nodes['Source controls'].outputs['Color'], emission.inputs['Color'])
    group['sbsp_light_group_version'] = 1


def measure():
    global last_deviation
    with tempfile.TemporaryDirectory() as temporary:
        scene.render.filepath = str(Path(temporary) / 'test.exr')
        scene.render.image_settings.file_format = 'OPEN_EXR'
        scene.render.image_settings.color_depth = '32'
        bpy.ops.render.render(write_still=True)
        image = bpy.data.images.load(scene.render.filepath, check_existing=False)
        pixels = list(image.pixels[:])
        value = sum(pixels[0::4]) / (16 * 16)
        last_deviation = math.sqrt(sum((v - value) ** 2 for v in pixels[0::4]) / (16 * 16))
        bpy.data.images.remove(image)
        return value


group = lamps[0].data.node_tree.nodes['Source Light'].node_tree
name = group.name
group_pointer = group.as_pointer()
control = lamps[0].data.node_tree.nodes['Source Light']
values_before = {s.name: tuple(s.default_value) if s.type == 'RGBA' else s.default_value
                 for s in control.inputs}
make_legacy(group)
scene.cycles.use_light_tree = True
background.inputs['Strength'].default_value = 0
for index, lamp in enumerate(lamps):
    lamp.hide_render = index != 0
control.inputs['Source Intensity'].default_value = 1
legacy = measure()
legacy_deviation = last_deviation
control.inputs['Source Intensity'].default_value = values_before['Source Intensity']
assert imp.upgrade_light_sampling() == 1
assert group.as_pointer() == group_pointer
assert values_before == {s.name: tuple(s.default_value) if s.type == 'RGBA' else s.default_value
                         for s in control.inputs}
assert imp.upgrade_light_sampling() == 0
print('SOURCE_LEGACY_SAMPLING', legacy, 'pixel deviation', legacy_deviation)

results = []
for tree_enabled in (True, False):
    scene.cycles.use_light_tree = tree_enabled
    for count in (1, 8):
        for i, lamp in enumerate(lamps):
            lamp.hide_render = i >= count
            lamp.data.node_tree.nodes['Source Light'].inputs['Source Intensity'].default_value = 1 / count
        for strength in (0, 0.0001, 1):
            background.inputs['Strength'].default_value = strength
            result = measure()
            results.append(dict(light_tree=tree_enabled, count=count, world=strength,
                                value=result, deviation=last_deviation))
            print('SOURCE_SAMPLING', json.dumps(results[-1]))
            expected = sum(data.angular_response(data.SourceLight(
                'SPOT', inner_cos=math.cos(math.radians(10)),
                outer_cos=math.cos(math.radians(40)), exponent=2),
                math.cos(math.radians(i * 25))) for i in range(count)) / count
            assert abs(result - expected) < 0.025 * max(1, expected), (results[-1], expected)
            if count == 1:
                assert last_deviation < 0.02, results[-1]

# Opening an old scene repairs the same group automatically. Keep the light
# values and shared datablock instead of requiring a destructive reimport.
imp.register()
imp.register()
assert sum(getattr(h, 'sbsp_light_sampling_handler', False) for h in bpy.app.handlers.load_post) == 1
with tempfile.TemporaryDirectory() as temporary:
    make_legacy(group)
    path = str(Path(temporary) / 'legacy_sampling.blend')
    bpy.ops.wm.save_as_mainfile(filepath=path)
    bpy.ops.wm.open_mainfile(filepath=path)
    assert bpy.data.node_groups[name]['sbsp_light_group_version'] == imp.GROUP_VERSION
imp.unregister()
assert not any(getattr(h, 'sbsp_light_sampling_handler', False) for h in bpy.app.handlers.load_post)

print('SOURCE_BSP_LIGHT_SAMPLING_OK', bpy.context.scene.cycles.device, bpy.app.version_string)
