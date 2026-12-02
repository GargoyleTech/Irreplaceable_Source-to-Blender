"""Numerically check Source Phong strength, masks, Fresnel and legacy upgrades."""
import importlib
import math
from pathlib import Path
import sys
import tempfile
import types

import bpy
from bpy_extras.object_utils import world_to_camera_view

ROOT = Path(__file__).resolve().parents[2] / 'addon'
package = types.ModuleType('source_bsp_phong_test'); package.__path__ = [str(ROOT)]
sys.modules[package.__name__] = package
vertex = importlib.import_module(package.__name__ + '.materials.vertexlit_material')
bpy.ops.wm.read_factory_settings(use_empty=True)


def image(name, rgba):
    result = bpy.data.images.new(name, width=2, height=2, float_buffer=True, is_data=True)
    result.pixels[:] = list(rgba) * 4
    result.update()
    return result


normal = image('flat normal with full mask', (0.5, 0.5, 1, 1))
masked_normal = image('flat normal with quarter mask', (0.5, 0.5, 1, 0.25))
fixtures = []
for exponent in (5, 21, 100):
    fixtures.append((f'exponent {exponent}',
                     {'$phongexponent': str(exponent), '$phongfresnelranges': '[1 1 1]'}, normal, 1.0))
fixtures += [
    ('fire bell', {'$phongexponent': '21', '$phongfresnelranges': '[2 1 .8]'}, normal, 2.0),
    ('masked boosted', {'$phongexponent': '21', '$phongboost': '0.5',
                        '$phongfresnelranges': '[1 1 1]'}, masked_normal, 0.125),
    ('default Fresnel', {'$phongexponent': '21'}, normal, 0.0),
]
scene = bpy.context.scene
objects = []
for index, (name, params, bump, expected) in enumerate(fixtures):
    material = bpy.data.materials.new(name)
    vertex.build_vertex_material(material, normal=bump, parameters={'$phong': '1', **params})
    nodes, links = material.node_tree.nodes, material.node_tree.links
    # Isolate the specular closure, leaving the generated normals/masks intact.
    output = next(node for node in nodes if node.type == 'OUTPUT_MATERIAL')
    links.new(nodes['$phong'].outputs[0], output.inputs['Surface'])
    bpy.ops.mesh.primitive_plane_add(size=0.8, location=(index, 0, 0))
    obj = bpy.context.object; obj.data.uv_layers.active.name = 'material'
    obj.data.materials.append(material); objects.append(obj)

sun_data = bpy.data.lights.new('unit Source irradiance', 'SUN')
sun_data.energy = math.pi; sun_data.angle = 0
sun = bpy.data.objects.new('unit Source irradiance', sun_data)
scene.collection.objects.link(sun)
scene.world = bpy.data.worlds.new('black world')
scene.world.node_tree.nodes['Background'].inputs['Strength'].default_value = 0
scene.render.engine = 'CYCLES'; scene.cycles.device = 'CPU'; scene.cycles.samples = 16
scene.cycles.use_denoising = False; scene.cycles.use_adaptive_sampling = False
scene.render.resolution_x = 600; scene.render.resolution_y = 80; scene.render.resolution_percentage = 100
scene.render.image_settings.file_format = 'OPEN_EXR'; scene.render.image_settings.color_depth = '32'
bpy.ops.object.camera_add(location=(2.5, 0, 8))
camera = bpy.context.object; camera.data.type = 'ORTHO'; camera.data.ortho_scale = 6
scene.camera = camera
bpy.context.view_layer.update()
with tempfile.TemporaryDirectory(dir=ROOT) as directory:
    scene.render.filepath = str(Path(directory) / 'phong.exr')
    bpy.ops.render.render(write_still=True)
    rendered = bpy.data.images.load(scene.render.filepath, check_existing=False)
    pixels = rendered.pixels[:]; width, height = rendered.size
    responses = {}
    for obj, (name, _params, _bump, expected) in zip(objects, fixtures):
        uv = world_to_camera_view(scene, camera, obj.location)
        offset = (int(uv.y*height)*width + int(uv.x*width))*4
        actual = pixels[offset]
        responses[name] = actual
        assert abs(actual-expected) < 0.005, (name, actual, expected)
    bpy.data.images.remove(rendered)

# Check both segments of the SDK Fresnel curve at controlled view-normal angles.
cosines = (1.0, 0.7, 0.4, 1-math.sqrt(0.5), 0.15, 0.02)
for obj, cosine in zip(objects, cosines):
    material = obj.data.materials[0]
    nodes, links = material.node_tree.nodes, material.node_tree.links
    response = nodes['Source Phong response']
    for name in ('Normal', 'Mask', 'Exponent'):
        for link in list(response.inputs[name].links):
            links.remove(link)
    response.inputs['Normal'].default_value = (math.sqrt(1-cosine*cosine), 0, cosine)
    response.inputs['Mask'].default_value = 1
    response.inputs['Boost'].default_value = 1
    response.inputs['Exponent'].default_value = 21
    for name, value in zip(('Fresnel minimum', 'Fresnel middle', 'Fresnel maximum'), (0.2, 0.4, 1.0)):
        response.inputs[name].default_value = value
    emission = nodes.new('ShaderNodeEmission')
    links.new(response.outputs['Color'], emission.inputs['Color'])
    links.new(emission.outputs[0], next(node for node in nodes if node.type == 'OUTPUT_MATERIAL').inputs['Surface'])
with tempfile.TemporaryDirectory(dir=ROOT) as directory:
    scene.render.filepath = str(Path(directory) / 'fresnel.exr')
    bpy.ops.render.render(write_still=True)
    rendered = bpy.data.images.load(scene.render.filepath, check_existing=False)
    pixels = rendered.pixels[:]; width, height = rendered.size
    for obj, cosine in zip(objects, cosines):
        uv = world_to_camera_view(scene, camera, obj.location)
        offset = (int(uv.y*height)*width + int(uv.x*width))*4
        edge = (1-cosine)**2
        fresnel = 0.2 + 0.4*edge if edge <= 0.5 else 0.4 + 1.2*(edge-0.5)
        expected = (8/86) * cosine*cosine * fresnel
        assert abs(pixels[offset]-expected) < 1e-5, (cosine, pixels[offset], expected)
    bpy.data.images.remove(rendered)

# Legacy repair changes the existing closure's inputs, retaining live/baked
# driver selections, graph links, custom layout and VMT parameters.
legacy = bpy.data.materials.new('legacy fire bell')
vertex.build_vertex_material(legacy, normal=normal, parameters={
    '$phong': '1', '$phongexponent': '21', '$phongfresnelranges': '[2 1 .8]'})
legacy.use_fake_user = True
nodes = legacy.node_tree.nodes
nodes.remove(nodes['Source Phong response'])
nodes['$phong'].distribution = 'GGX'
nodes['$phong'].inputs['Roughness'].default_value = math.sqrt(2/23)
nodes['$phong'].inputs['Color'].default_value = (1, 1, 1, 1)
old_mask = nodes.new('ShaderNodeVectorMath'); old_mask.operation = 'SCALE'
old_mask.name = 'Old Phong mask'
old_mask.inputs[0].default_value = (1, 1, 1)
legacy.node_tree.links.new(nodes['$bumpmap'].outputs['Alpha'], old_mask.inputs['Scale'])
legacy.node_tree.links.new(old_mask.outputs[0], nodes['$phong'].inputs['Color'])
del legacy[vertex.PHONG_PROPERTY]
legacy['sbsp_use_game_lightmaps'] = True; legacy[vertex.BAKED_PROPERTY] = True
nodes['Source prop vertex lighting'].location = (-800, 777)
old_nodes = {node.name: tuple(node.location) for node in nodes if node != old_mask}
parameters = legacy['sbsp_vmt_parameters']
vertex.register()
assert legacy[vertex.PHONG_PROPERTY] == vertex.PHONG_SCHEMA
assert nodes['$phong'].distribution == 'BECKMANN'
assert nodes.get('Old Phong mask') is None
assert legacy['sbsp_use_game_lightmaps'] and legacy[vertex.BAKED_PROPERTY]
assert legacy['sbsp_vmt_parameters'] == parameters
assert all(tuple(nodes[name].location) == location for name, location in old_nodes.items())
assert vertex.upgrade_phong_materials() == 0
vertex.register()
assert sum(getattr(handler, 'sbsp_phong_handler', False) for handler in bpy.app.handlers.load_post) == 1
with tempfile.TemporaryDirectory(dir=ROOT) as directory:
    del legacy[vertex.PHONG_PROPERTY]
    nodes.remove(nodes['Source Phong response'])
    path = str(Path(directory) / 'legacy_phong.blend')
    bpy.ops.wm.save_as_mainfile(filepath=path)
    bpy.ops.wm.open_mainfile(filepath=path)
    legacy = bpy.data.materials['legacy fire bell']
    assert legacy[vertex.PHONG_PROPERTY] == vertex.PHONG_SCHEMA
    assert legacy['sbsp_use_game_lightmaps'] and legacy[vertex.BAKED_PROPERTY]
vertex.unregister()
print('SOURCE_BSP_PHONG_RESPONSE_OK', responses)
