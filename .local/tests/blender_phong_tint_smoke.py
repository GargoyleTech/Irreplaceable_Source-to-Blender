"""Check exponent-map Phong tint routing and authored tint precedence."""
import importlib
from pathlib import Path
import sys
import types
import bpy

root = Path(__file__).resolve().parents[2] / 'addon'
package = types.ModuleType('sbsp_phong_tint_test'); package.__path__ = [str(root)]
sys.modules[package.__name__] = package
vertex = importlib.import_module(package.__name__ + '.materials.vertexlit_material')

base = bpy.data.images.new('base', width=1, height=1)
exponent = bpy.data.images.new('exponent', width=1, height=1, is_data=True)

def make(name, extra):
    mat = bpy.data.materials.new(name)
    vertex.build_vertex_material(mat, base, parameters={'$phong': '1', '$phongalbedotint': '1',
        '$phongexponent': '21', '$rimlight': '1', **extra}, textures={'$phongexponenttexture': exponent})
    return mat.node_tree.nodes

nodes = make('albedo tint', {})
response = nodes['Source Phong response']
tint = nodes['Source Phong albedo tint']
assert response.inputs['Tint'].links[0].from_node == tint
assert tint.inputs[0].links[0].from_node == nodes['Source Phong tint mask']
assert tint.inputs[0].links[0].from_socket.name == 'Green'
assert tint.inputs[2].links[0].from_node == nodes['$basetexture']
assert nodes['$rimlight'].inputs['Color'].links[0].from_node == nodes['Source rim tint']
assert nodes['$phongexponenttexture']  # needed even when a constant exponent is set

nodes = make('constant tint', {'$phongtint': '[0.4 0.5 0.6]'})
assert not nodes['Source Phong response'].inputs['Tint'].is_linked
assert nodes.get('Source Phong albedo tint') is None
print('PHONG_ALBEDO_TINT_OK')
