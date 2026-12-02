"""Check Source model-space base/detail projection and brush isolation.

blender --background --factory-startup --python-exit-code 1 --python this_file.py
"""
import importlib
from pathlib import Path
import sys
import types

import bpy

ROOT = Path(__file__).resolve().parents[2] / 'addon'
package = types.ModuleType('source_bsp_seamless_test')
package.__path__ = [str(ROOT)]
sys.modules[package.__name__] = package
prop = importlib.import_module(package.__name__ + '.materials.prop_material')
preview = importlib.import_module(package.__name__ + '.lightmaps.lightmap_preview')

base = bpy.data.images.new('Seamless base', 2, 2)
detail = bpy.data.images.new('Seamless detail', 2, 2)
values = {'$seamless_base': '1', '$seamless_detail': '1', '$seamless_scale': '.001',
          '$detailscale': '8', '$detailtexturetransform': 'scale 2 3 rotate 0'}
material = bpy.data.materials.new('Seamless model')
prop.build_prop_material(material, base, parameters=values, textures={'$detail': detail})
nodes = material.node_tree.nodes
for name in ('$basetexture', '$detail'):
    node = nodes.get(name)
    assert node and node.type == 'GROUP' and node.outputs.get('Color') and node.outputs.get('Alpha')
    assert all(nodes.get(name + ' projection ' + axis) for axis in 'XYZ')
scales = sorted(n.inputs['Scale'].default_value for n in nodes
                if n.type == 'VECT_MATH' and n.operation == 'SCALE')
assert len(scales) == 2 and abs(scales[0] - .001) < 1e-8 and abs(scales[1] - .016) < 1e-8, scales
assert len([n for n in nodes if n.type == 'VECT_TRANSFORM' and n.convert_to == 'OBJECT']) == 2

# VertexLit model projection must not alter brush material interpretation.
brush = bpy.data.materials.new('Seamless brush fixture')
preview.build_material(brush, base, parameters=values, textures={'$detail': detail})
assert brush.node_tree.nodes['$basetexture'].type == 'TEX_IMAGE'
assert brush.node_tree.nodes['$detail'].type == 'TEX_IMAGE'
print('SOURCE_BSP_PROP_SEAMLESS_OK')
