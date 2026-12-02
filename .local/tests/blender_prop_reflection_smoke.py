"""Check unlit prop cubemaps and Refract masks in Blender's generated graphs.

Run with Blender: --background --factory-startup --python-exit-code 1 --python this_file.py
"""
import importlib
from pathlib import Path
import sys
import types

import bpy

ROOT = Path(__file__).resolve().parents[2] / 'addon'
package = types.ModuleType('source_bsp_prop_reflection_test')
package.__path__ = [str(ROOT)]
sys.modules[package.__name__] = package
build = importlib.import_module(package.__name__ + '.materials.prop_material').build_prop_material


def material(name):
    result = bpy.data.materials.new(name)
    result.use_nodes = True
    return result


base = bpy.data.images.new('base', width=2, height=2, alpha=True)
normal = bpy.data.images.new('normal', width=2, height=2, alpha=True)
faces = {f'$envmap_face{i}': bpy.data.images.new(f'face{i}', width=2, height=2)
         for i in range(6)}
unlit = material('unlit cubemap')
build(unlit, base, shader='unlitgeneric', parameters={
    '$envmap': 'fixture/cubemap', '$envmaptint': '[.1 .2 .3]',
    '$basealphaenvmapmask': '1', '$translucent': '1', '$alpha': '.5',
    '$alphatest': '1', '$envmapcontrast': '.5', '$envmapsaturation': '.4',
}, textures=faces)
nodes = unlit.node_tree.nodes
assert nodes['$envmap'].type == 'EMISSION'
assert nodes.get('Source cubemap') and nodes.get('$basealphaenvmapmask')
assert any(node.label == '$envmapcontrast' for node in nodes)
assert any(node.label == '$envmapsaturation' for node in nodes)
# The reserved base alpha feeds the reflection mask but must not drive opacity.
opacity = nodes['Source effect opacity'].inputs[0].links[0].from_node
clamp = opacity.inputs[0].links[0].from_node
mult = clamp.inputs[0].links[0].from_node
assert mult.operation == 'MULTIPLY' and not mult.inputs[0].is_linked
assert mult.inputs[0].default_value == 1 and mult.inputs[1].default_value == .5
assert not any(node.type == 'MATH' and node.operation == 'GREATER_THAN' for node in nodes)

fallback = material('unlit live reflection')
build(fallback, base, shader='unlitgeneric', parameters={'$envmap': 'env_cubemap'})
assert fallback.node_tree.nodes['$envmap'].type == 'BSDF_GLOSSY'

refract = material('refract')
build(refract, normal=normal, shader='refract', parameters={
    '$fadeoutonsilhouette': '1', '$refracttint': '[.2 .4 .8]'
})
nodes = refract.node_tree.nodes
assert nodes.get('$fadeoutonsilhouette') and nodes.get('Source effect opacity')
opacity_input = nodes['Source effect opacity'].inputs[0]
assert opacity_input.links[0].from_node == nodes['$normalmap']
assert opacity_input.links[0].from_socket.name == 'Alpha'
# With envmap, alpha is reserved for reflection rather than opacity.
build(refract, normal=normal, shader='refract', parameters={'$envmap': 'env_cubemap'})
nodes = refract.node_tree.nodes
assert not nodes.get('Source effect opacity')
assert nodes.get('Source refract reflection mask')
print('SOURCE_BSP_PROP_REFLECTION_OK')
