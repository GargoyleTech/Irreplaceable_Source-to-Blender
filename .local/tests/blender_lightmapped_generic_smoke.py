"""Exercise the LightmappedGeneric material graph in a real Blender runtime.

Run with --background --factory-startup --python-exit-code 1 --python this_file.py.
"""
import importlib.util
from pathlib import Path
import sys
import tempfile

import bpy


root = Path(__file__).resolve().parents[2] / 'addon'
spec = importlib.util.spec_from_file_location(
    'sbsp_lmg_test', root / '__init__.py', submodule_search_locations=[str(root)])
addon = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = addon
spec.loader.exec_module(addon)
from sbsp_lmg_test.lightmaps.lightmap_preview import build_material

bpy.ops.wm.read_factory_settings(use_empty=True)


def make_image(name, color, data=False):
    image = bpy.data.images.new(name, 2, 2, alpha=True)
    image.pixels[:] = list(color) * 4
    if data:
        image.colorspace_settings.name = 'Non-Color'
    image.pack()
    return image


base = make_image('base', (0.8, 0.4, 0.2, 0.4))
normal = make_image('normal', (0.5, 0.5, 1.0, 1.0), True)
detail = make_image('detail', (0.5, 0.3, 0.1, 0.8), True)
envmask = make_image('envmask', (0.2, 0.4, 0.6, 1.0), True)
lightmap = make_image('lightmap', (0.7, 0.7, 0.7, 1.0))
material = bpy.data.materials.new('LightmappedGeneric fixture')
material.use_fake_user = True
parameters = {
    '$color': '[0.5 0.75 1]', '$alpha': '0.65',
    '$detail': 'fixture/detail', '$detailscale': '2', '$detailblendfactor': '0.7',
    '$detailblendmode': '0', '$bumpmap': 'fixture/normal',
    '$envmap': 'env_cubemap', '$envmapmask': 'fixture/envmask',
    '$envmaptint': '[0.2 0.4 0.6]', '$selfillum': '1',
    '$selfillumtint': '[1 0.5 0.25]', '$translucent': '1',
}
textures = {'$detail': detail, '$envmapmask': envmask}


def reachable(node_tree, start):
    """All upstream nodes actually contributing to the selected socket."""
    result = set()
    pending = [start]
    while pending:
        socket = pending.pop()
        for link in socket.links:
            node = link.from_node
            if node not in result:
                result.add(node)
                pending.extend(node.inputs)
    return result


def assert_graph(mat):
    nodes = mat.node_tree.nodes
    output = next(node for node in nodes if node.type == 'OUTPUT_MATERIAL' and node.is_active_output)
    contributing = reachable(mat.node_tree, output.inputs['Surface'])
    for image in (base, normal, detail, envmask, lightmap):
        assert any(node.type == 'TEX_IMAGE' and node.image == image and node in contributing
                   for node in nodes), image.name
    assert any(node.type == 'NORMAL_MAP' and node in contributing for node in nodes)
    assert nodes['$selfillum'] in contributing
    # Translucency uses uniform alpha while base alpha is reserved for self-illumination.
    assert any(node.type == 'BSDF_TRANSPARENT' and node in contributing for node in nodes)
    opacity = nodes['Source opacity'].inputs[0].links[0].from_node
    assert opacity.operation == 'MULTIPLY' and not opacity.inputs[0].is_linked
    assert abs(opacity.inputs[0].default_value - 1.0) < 1e-5
    assert detail.colorspace_settings.name == 'Non-Color'
    assert normal.colorspace_settings.name == 'Non-Color'
    assert envmask.colorspace_settings.name == 'Non-Color'
    assert nodes.get('$basetexture') and nodes.get('$bumpmap') and nodes.get('$detail')
    tint = nodes['$color']
    assert tint in contributing and all(abs(a-b) < 1e-5 for a, b in
                                        zip(tint.inputs[2].default_value, (0.5, 0.75, 1.0, 1.0)))
    detail_blend = nodes['$detailblendmode 0']
    assert detail_blend in contributing and abs(detail_blend.inputs[0].default_value - 0.7) < 1e-5
    detail_vector = nodes['$detail'].inputs['Vector'].links[0].from_node
    assert detail_vector.operation == 'ADD' and abs(detail_vector.inputs[1].default_value[1] + 1) < 1e-5
    detail_scale = detail_vector.inputs[0].links[0].from_node
    assert detail_scale.operation == 'SCALE' and abs(detail_scale.inputs['Scale'].default_value - 2) < 1e-5


build_material(material, base, normal, lightmap, parameters=parameters, textures=textures)
assert_graph(material)

# Alpha testing and ordinary translucency use separate fixtures, since Source
# reserves base alpha for self-illumination when that feature is enabled.
for name, params in (
    ('translucent', {'$translucent': '1', '$alpha': '0.65'}),
    ('alpha test', {'$alphatest': '1', '$alphatestreference': '0.37'}),
):
    transparent = bpy.data.materials.new(name)
    build_material(transparent, base, parameters=params, textures={})
    output = next(node for node in transparent.node_tree.nodes if node.type == 'OUTPUT_MATERIAL')
    contributing = reachable(transparent.node_tree, output.inputs['Surface'])
    assert any(node.type == 'BSDF_TRANSPARENT' and node in contributing for node in contributing)
    if name == 'alpha test':
        assert any(node.type == 'MATH' and node.operation == 'GREATER_THAN' and
                   abs(node.inputs[1].default_value - 0.37) < 1e-5 and node in contributing
                   for node in contributing)

# Exercise secondary normals, reflection Fresnel and less common detail modes.
for detail_mode in (3, 4, 5, 6, 7, 8, 9):
    extra = bpy.data.materials.new('detail mode ' + str(detail_mode))
    build_material(extra, base, normal, parameters={
        '$detailblendmode': str(detail_mode), '$envmap': 'env_cubemap',
        '$fresnelreflection': '0.2', '$normalmapalphaenvmapmask': '1',
        '$basetexture2noenvmap': '1'}, textures={
            '$detail': detail, '$basetexture2': base, '$bumpmap2': normal,
            '$bumpmask': normal})
    assert extra.node_tree.nodes.get('$bumpmask')
    assert extra.node_tree.nodes.get('$envmap')

# Rebuilding happens when a user switches preview modes or changes lightmaps.
build_material(material, base, normal, lightmap, mode='ORIGINAL')
assert_graph(material)

# Ensure serialized parameters and image references also survive a saved scene.
with tempfile.TemporaryDirectory() as directory:
    path = str(Path(directory) / 'lightmapped_generic.blend')
    bpy.ops.wm.save_as_mainfile(filepath=path)
    bpy.ops.wm.open_mainfile(filepath=path)
    material = bpy.data.materials['LightmappedGeneric fixture']
    base, normal = bpy.data.images['base'], bpy.data.images['normal']
    detail, envmask, lightmap = (bpy.data.images[name] for name in ('detail', 'envmask', 'lightmap'))
    build_material(material, base, normal, lightmap)
    assert_graph(material)

print('LightmappedGeneric material smoke test passed')
