"""Prop node layout, legacy repair, and preservation of customized graphs."""
import importlib
from pathlib import Path
import sys
import tempfile
import types

import bpy

ROOT = Path(__file__).resolve().parents[2] / 'addon'
package = types.ModuleType('source_bsp_prop_layout_test')
package.__path__ = [str(ROOT)]
sys.modules[package.__name__] = package
vertex = importlib.import_module(package.__name__ + '.materials.vertexlit_material')

bpy.ops.wm.read_factory_settings(use_empty=True)
image = bpy.data.images.new('layout fixture image', width=4, height=4)


def build(name, complex_graph=False):
    material = bpy.data.materials.new(name)
    if complex_graph:
        vertex.build_vertex_material(
            material, image, image,
            parameters={'$color': '[0.5 1 1]', '$phong': '1', '$selfillum': '1',
                        '$envmap': 'env_cubemap', '$detailblendmode': '0', '$translucent': '1'},
            textures={'$detail': image, '$envmapmask': image, '$selfillummask': image,
                      '$phongexponenttexture': image})
    else:
        vertex.build_vertex_material(material)
    return material


def assert_arranged(material):
    nodes = list(material.node_tree.nodes)
    assert material[vertex.LAYOUT_PROPERTY] == vertex.LAYOUT_VERSION
    assert nodes and all(node.parent is None for node in nodes)
    for link in material.node_tree.links:
        assert link.from_node.location.x + link.from_node.width + 50 <= link.to_node.location.x, (
            link.from_node.name, link.to_node.name)
    # Each node needs at least the space for its header and body; image nodes
    # have a much taller interface even when running Blender without a UI.
    for i, node in enumerate(nodes):
        for other in nodes[i + 1:]:
            horizontal_overlap = (node.location.x < other.location.x + other.width and
                                  other.location.x < node.location.x + node.width)
            if horizontal_overlap:
                top, bottom = sorted((node, other), key=lambda item: item.location.y, reverse=True)
                minimum = 300 if top.type == 'TEX_IMAGE' else 100
                assert top.location.y - bottom.location.y >= minimum, (top.name, bottom.name)
    for name in ('Use lightmap preview', 'Use baked vertex preview'):
        assert material.node_tree.nodes[name].width >= 240


def original_stack(material):
    for node in material.node_tree.nodes:
        if node.type == 'OUTPUT_MATERIAL':
            location = (800, 100)
        elif node.type == 'UVMAP' and node.uv_map == 'material':
            location = (-1000, 100)
        else:
            location = {'Source basic diffuse': (200, 250),
                        'Source tangent normal': (-100, 50)}.get(node.name, (0, 0))
        node.location = location
    del material[vertex.LAYOUT_PROPERTY]


simple = build('simple prop')
complex_material = build('complex prop', True)
assert_arranged(simple)
assert_arranged(complex_material)

old = build('old stacked prop', True)
original_stack(old)
links_before = {(link.from_node.name, link.from_socket.name, link.to_node.name, link.to_socket.name)
                for link in old.node_tree.links}
old['sbsp_use_game_lightmaps'] = True
old[vertex.BAKED_PROPERTY] = False

custom = build('hand arranged prop')
original_stack(custom)
custom.node_tree.nodes['Source prop vertex lighting'].location = (-50, 25)
custom_locations = {node.name: tuple(node.location) for node in custom.node_tree.nodes}

framed = build('framed prop')
original_stack(framed)
frame = framed.node_tree.nodes.new('NodeFrame')
framed.node_tree.nodes['Source prop vertex lighting'].parent = frame
framed_locations = {node.name: tuple(node.location) for node in framed.node_tree.nodes}

vertex.register()
assert_arranged(old)
assert links_before == {(link.from_node.name, link.from_socket.name, link.to_node.name, link.to_socket.name)
                        for link in old.node_tree.links}
assert old['sbsp_use_game_lightmaps'] is True and old[vertex.BAKED_PROPERTY] is False
mesh = bpy.data.meshes.new('layout fixture mesh')
mesh.materials.append(old)
obj = bpy.data.objects.new('layout fixture object', mesh)
bpy.context.scene.collection.objects.link(obj)
old.update_tag()
bpy.context.view_layer.update()
assert old.node_tree.nodes['Use lightmap preview'].outputs[0].default_value == 1
assert old.node_tree.nodes['Use baked vertex preview'].outputs[0].default_value == 0
assert custom_locations == {node.name: tuple(node.location) for node in custom.node_tree.nodes}
assert framed_locations == {node.name: tuple(node.location) for node in framed.node_tree.nodes}
assert vertex.upgrade_vertex_material_layouts() == 0

# Registering repeatedly must not duplicate the persistent load handler.
vertex.register()
assert sum(getattr(handler, 'sbsp_vertex_layout_handler', False) for handler in bpy.app.handlers.load_post) == 1
saved = build('stacked saved prop')
original_stack(saved)
saved.use_fake_user = True
custom.use_fake_user = True
with tempfile.TemporaryDirectory(dir=ROOT) as directory:
    path = str(Path(directory) / 'prop_layout.blend')
    bpy.ops.wm.save_as_mainfile(filepath=path)
    bpy.ops.wm.open_mainfile(filepath=path)
    assert_arranged(bpy.data.materials['stacked saved prop'])
    restored_custom = bpy.data.materials['hand arranged prop']
    assert custom_locations == {node.name: tuple(node.location) for node in restored_custom.node_tree.nodes}
vertex.unregister()
assert not any(getattr(handler, 'sbsp_vertex_layout_handler', False) for handler in bpy.app.handlers.load_post)
print('SOURCE_BSP_PROP_NODE_LAYOUT_OK')
