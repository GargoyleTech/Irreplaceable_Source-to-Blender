"""Compare primitive and compact Source light graphs in real Cycles renders.

Run with --background --factory-startup --python-exit-code 1 --python this_file.py.
"""
import importlib
import math
from pathlib import Path
import sys
import tempfile
import types
from unittest.mock import patch

import bpy
import numpy as np


ROOT = Path(__file__).resolve().parents[2] / 'addon'
package = types.ModuleType('sbsp_compact_test')
package.__path__ = [str(ROOT)]
sys.modules[package.__name__] = package
data = importlib.import_module(package.__name__ + '.lighting.light_data')
imp = importlib.import_module(package.__name__ + '.lighting.light_import')
nodes = importlib.import_module(package.__name__ + '.lighting.light_nodes')
bpy.ops.wm.read_factory_settings(use_empty=True)

# Construct the original primitive expressions before the compaction pass.
with patch.object(nodes, '_compact_light_math', return_value=0):
    group = nodes.source_light_group()
    normalized = nodes.source_light_group(normalize_direction=True)
baseline = group.copy()
baseline['sbsp_light_group_version'] = 0
original_count = len(group.nodes)
# Recreate the previous compact graph, including its guarded fade division.
v4 = baseline.copy()
with patch.object(nodes, '_compact_distance_fade'), patch.object(nodes, '_compact_light_operations'):
    nodes._compact_light_math(v4)
assert len(v4.nodes) == 83
v4['sbsp_light_group_version'] = 4
v4_pointer = v4.as_pointer()
v5 = baseline.copy()
with patch.object(nodes, '_compact_light_operations'):
    nodes._compact_light_math(v5)
assert len(v5.nodes) == 80
v5['sbsp_light_group_version'] = 5
v5_pointer = v5.as_pointer()
lamp = imp.create_source_light(data.SourceLight('POINT', origin=(0, 0, 20)),
                               bpy.context.scene.collection, {'import_id': 'compact'})
# Keep near-distance comparisons within the emitter's point-light model.
lamp.data.shadow_soft_size = 0.0
control = lamp.data.node_tree.nodes['Source Light']
assert control.node_tree == group
group['sbsp_light_group_version'] = normalized['sbsp_light_group_version'] = 3
pointer = group.as_pointer()
values = {s.name: tuple(s.default_value) if s.type == 'RGBA' else s.default_value
          for s in control.inputs}

# Custom branches keep the intermediate output they depend on.
branched = baseline.copy()
branched['sbsp_light_group_version'] = 0
product = next(n for n in branched.nodes if n.label == 'Quadratic times distance')
custom = branched.nodes.new('ShaderNodeMath')
custom.operation = 'ADD'
branched.links.new(product.outputs[0], custom.inputs[0])
product_name = product.name
nodes._compact_light_math(branched)
assert branched.nodes.get(product_name) is not None
assert custom.inputs[0].links[0].from_node == product

# A custom consumer of the guarded fade position keeps the old fade branch.
fade_branched = v4.copy()
fade_branched['sbsp_light_group_version'] = 0
position = fade_branched.nodes['Source quintic fade'].inputs['Value'].links[0].from_node
custom_position = fade_branched.nodes.new('ShaderNodeMath')
fade_branched.links.new(position.outputs[0], custom_position.inputs[0])
position_name = position.name
nodes._compact_light_math(fade_branched)
assert fade_branched.nodes.get(position_name) is not None
assert custom_position.inputs[0].links[0].from_node == position
assert len(fade_branched.nodes) == 75

# Each higher-level replacement also retains shared intermediates.
square_branched = v5.copy()
square_branched['sbsp_light_group_version'] = 0
compensation = square_branched.nodes['Replace Cycles inverse-square falloff']
square = compensation.inputs[1].links[0].from_node
custom_square = square_branched.nodes.new('ShaderNodeMath')
square_branched.links.new(square.outputs[0], custom_square.inputs[0])
nodes._compact_light_math(square_branched)
assert compensation.bl_idname == 'ShaderNodeMath'
assert custom_square.inputs[0].links[0].from_node == square

direction_branched = v5.copy()
direction_branched['sbsp_light_group_version'] = 0
separate = direction_branched.nodes['Local ray direction']
custom_direction = direction_branched.nodes.new('ShaderNodeMath')
direction_branched.links.new(separate.outputs['X'], custom_direction.inputs[0])
nodes._compact_light_math(direction_branched)
assert direction_branched.nodes.get('Local ray direction') == separate
assert custom_direction.inputs[0].links[0].from_socket == separate.outputs['X']

mix_branched = v5.copy()
mix_branched['sbsp_light_group_version'] = 0
blend = next(n for n in mix_branched.nodes
             if n.bl_idname == 'ShaderNodeMath' and n.operation == 'MULTIPLY_ADD'
             and n.inputs[2].is_linked
             and n.inputs[2].links[0].from_node.bl_idname == 'ShaderNodeMath'
             and n.inputs[2].links[0].from_node.operation == 'SUBTRACT')
complement = blend.inputs[2].links[0].from_node
custom_mix = mix_branched.nodes.new('ShaderNodeMath')
mix_branched.links.new(complement.outputs[0], custom_mix.inputs[0])
nodes._compact_light_math(mix_branched)
assert blend.bl_idname == 'ShaderNodeMath' and blend.operation == 'MULTIPLY_ADD'
assert custom_mix.inputs[0].links[0].from_node == complement

# Muted and animated math must retain their bypass/socket-path semantics.
animated = baseline.copy()
animated['sbsp_light_group_version'] = 3
animated.nodes['Source controls'].outputs['Constant'].default_value = 1
animated.animation_data_create()
assert nodes._compact_light_math(animated) == 0
assert len(animated.nodes) == original_count
muted = baseline.copy()
muted['sbsp_light_group_version'] = 0
muted.nodes['Quadratic times distance'].mute = True
nodes._compact_light_math(muted)
assert muted.nodes.get('Quadratic times distance') is not None

assert imp.upgrade_light_sampling() == 4
assert group.as_pointer() == pointer
assert v4.as_pointer() == v4_pointer and len(v4.nodes) == 71
assert v4['sbsp_light_group_version'] == imp.GROUP_VERSION
assert v5.as_pointer() == v5_pointer and len(v5.nodes) == 71
assert v5['sbsp_light_group_version'] == imp.GROUP_VERSION
assert group['sbsp_light_group_version'] == imp.GROUP_VERSION
assert animated['sbsp_light_group_version'] == 3
assert values == {s.name: tuple(s.default_value) if s.type == 'RGBA' else s.default_value
                  for s in control.inputs}
assert imp.upgrade_light_sampling() == 0
assert nodes._compact_light_math(group) == 0
assert original_count - len(group.nodes) == 31
assert len(normalized.nodes) == len(group.nodes) + 1
assert sum(n.bl_idname == 'ShaderNodeMapRange' for n in group.nodes) == 1
mixes = [n for n in group.nodes if n.bl_idname == 'ShaderNodeMix']
assert len(mixes) == 5 and all(n.data_type == 'FLOAT' and not n.clamp_factor for n in mixes)
falloff = group.nodes['Replace Cycles inverse-square falloff']
assert falloff.bl_idname == 'ShaderNodeLightFalloff'
assert falloff.inputs['Smooth'].default_value == 0
assert (group.nodes['Varying Source response in color'].inputs[0].links[0].from_socket
        == falloff.outputs['Constant'])
assert sum(n.bl_idname == 'ShaderNodeVectorMath' and n.operation == 'DOT_PRODUCT'
           for n in group.nodes) == 1
fade = group.nodes['Source quintic fade']
assert fade.inputs['Value'].links[0].from_node.name == 'VRAD one-unit near clamp'
assert fade.inputs['From Min'].links[0].from_socket.name == 'Fade Start'
assert fade.inputs['From Max'].links[0].from_socket.name == 'Fade End'
assert fade.inputs['To Min'].default_value == 1 and fade.inputs['To Max'].default_value == 0
print('SOURCE_LIGHT_NODE_COUNTS', original_count, len(group.nodes), flush=True)

scene = bpy.context.scene
scene.render.engine = 'CYCLES'
scene.cycles.device = 'CPU'
scene.cycles.samples = 32
scene.cycles.use_denoising = False
scene.cycles.use_adaptive_sampling = False
scene.cycles.max_bounces = 0
scene.render.resolution_x = scene.render.resolution_y = 8
scene.render.resolution_percentage = 100
world = bpy.data.worlds.new('Compaction ambient')
world.node_tree.nodes['Background'].inputs['Strength'].default_value = 2
scene.world = world
bpy.ops.mesh.primitive_plane_add(size=1)
receiver = bpy.context.object
material = bpy.data.materials.new('White diffuse receiver')
material.node_tree.nodes.clear()
diffuse = material.node_tree.nodes.new('ShaderNodeBsdfDiffuse')
diffuse.inputs['Color'].default_value = (1, 1, 1, 1)
output = material.node_tree.nodes.new('ShaderNodeOutputMaterial')
material.node_tree.links.new(diffuse.outputs[0], output.inputs['Surface'])
receiver.data.materials.append(material)
camera_data = bpy.data.cameras.new('Compaction camera')
camera_data.type = 'ORTHO'
camera_data.ortho_scale = 0.0001
camera = bpy.data.objects.new(camera_data.name, camera_data)
scene.collection.objects.link(camera)
camera.location = (0, 0, 1)
scene.camera = camera

defaults = {s.name: tuple(s.default_value) if s.type == 'RGBA' else s.default_value
            for s in control.inputs}
cases = [
    ('constant', 20, 0, {}),
    ('linear', 20, 0, {'Constant': 0, 'Linear': 0.01}),
    ('negative', 20, 0, {'Constant': 0, 'Linear': -2}),
    ('zero-denominator', 20, 0, {'Constant': 0}),
    ('quadratic', 20, 0, {'Constant': 0, 'Quadratic': 0.01}),
    ('cap', 20, 0, {'Constant': 10, 'Linear': 0.2, 'Quadratic': -0.01,
                   'Falloff Cap Distance': 10}),
    ('near-clamp', 0.25, 0, {'Constant': 0, 'Linear': 1}),
    ('scaled', 2, 0, {'Constant': 0, 'Linear': 0.01, 'Source Units per Blender Unit': 10}),
    ('spot', 20, 25, {'Spot': 1, 'Inner Cone (degrees)': 10, 'Outer Cone (degrees)': 40}),
    ('spot-zero-exponent', 20, 25, {'Spot': 1, 'Inner Cone (degrees)': 10,
                                 'Outer Cone (degrees)': 40, 'Exponent': 0}),
    ('spot-fractional-exponent', 20, 25, {'Spot': 1, 'Inner Cone (degrees)': 10,
                                       'Outer Cone (degrees)': 40, 'Exponent': 0.25}),
    ('spot-hard-cone', 20, 25, {'Spot': 1, 'Inner Cone (degrees)': 25,
                             'Outer Cone (degrees)': 25}),
    ('surface', 20, 60, {'Surface Emitter': 1, 'Source Intensity': 400}),
    ('fractional-controls', 20, 25, {'Spot': 0.3, 'Surface Emitter': 0.4,
                                   'Inner Cone (degrees)': 10, 'Outer Cone (degrees)': 40}),
    ('extrapolated-controls-low', 20, 25, {'Spot': -0.25, 'Surface Emitter': -0.25,
                                         'Inner Cone (degrees)': 10, 'Outer Cone (degrees)': 40}),
    ('extrapolated-controls-high', 20, 25, {'Spot': 1.25, 'Surface Emitter': 1.25,
                                          'Inner Cone (degrees)': 10, 'Outer Cone (degrees)': 40}),
    ('cutoff', 20, 0, {'Cutoff Distance': 10}),
    ('disabled', 20, 0, {'Enabled': 0}),
]
for distance in (9, 10, 10.01, 15, 20, 25, 29.99, 30, 31):
    cases.append((f'fade-{distance}', distance, 0, {'Fade Start': 10, 'Fade End': 30}))
for start, end in ((20, 20), (30, 10), (0, 1e-21)):
    cases.append((f'degenerate-fade-{start}-{end}', 20, 0,
                  {'Fade Start': start, 'Fade End': end}))
for distance in (10, 10.000002, 10.000005, 10.000008, 10.00001):
    cases.append((f'narrow-fade-{distance}', distance, 0,
                  {'Fade Start': 10, 'Fade End': 10.00001}))

with tempfile.TemporaryDirectory() as temporary:
    scene.render.filepath = str(Path(temporary) / 'comparison.exr')
    scene.render.image_settings.file_format = 'OPEN_EXR'
    scene.render.image_settings.color_depth = '32'
    for name, distance, angle, settings in cases:
        lamp.location.z = distance
        lamp.rotation_euler.y = math.radians(angle)
        images = []
        for tree in (baseline, group):
            control.node_tree = tree
            for key, setting in (defaults | settings).items():
                control.inputs[key].default_value = setting
            bpy.ops.render.render(write_still=True)
            rendered = bpy.data.images.load(scene.render.filepath, check_existing=False)
            images.append(np.asarray(rendered.pixels[:]).reshape(-1, 4)[:, :3])
            bpy.data.images.remove(rendered)
        np.testing.assert_allclose(images[1], images[0], rtol=2e-5, atol=2e-6, err_msg=name)
        print('SOURCE_LIGHT_COMPACTION_CASE_OK', name, flush=True)

print('SOURCE_LIGHT_COMPACTION_OK', bpy.app.version_string, flush=True)
