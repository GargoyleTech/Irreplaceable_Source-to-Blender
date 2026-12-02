"""Render prop shader blending, UV proxies and preview isolation numerically."""
import importlib
import json
import math
from pathlib import Path
import sys
import tempfile
import types

import bpy
from bpy_extras.object_utils import world_to_camera_view

ROOT = Path(__file__).resolve().parents[2] / 'addon'
package = types.ModuleType('source_bsp_effects_test'); package.__path__ = [str(ROOT)]
sys.modules[package.__name__] = package
materials = importlib.import_module(package.__name__ + '.materials.prop_material')
props = importlib.import_module(package.__name__ + '.models.prop_import')
proxies = importlib.import_module(package.__name__ + '.materials.texture_proxies')
vertex = importlib.import_module(package.__name__ + '.materials.vertexlit_material')
bpy.ops.wm.read_factory_settings(use_empty=True)
scene = bpy.context.scene
scene.render.engine = 'CYCLES'; scene.cycles.device = 'CPU'
scene.cycles.samples = 1; scene.cycles.use_denoising = False
scene.cycles.use_adaptive_sampling = False
scene.render.resolution_x = 720; scene.render.resolution_y = 120
scene.render.resolution_percentage = 100
scene.render.image_settings.file_format = 'OPEN_EXR'; scene.render.image_settings.color_depth = '32'
scene.render.fps = 20; scene.render.fps_base = 1


def image(name, rgba):
    result = bpy.data.images.new(name, width=4, height=4, alpha=True, float_buffer=True)
    result.colorspace_settings.name = 'Non-Color'; result.alpha_mode = 'CHANNEL_PACKED'
    result.pixels[:] = list(rgba) * 16
    result.pack()
    return result


base_color = (0.6, 0.4, 0.2)
base = image('base with independent alpha', (*base_color, 0.25))
second = image('second', (0.5, 0.25, 0.75, 0.5))
background = (0.4, 0.3, 0.2)
back = bpy.data.materials.new('background')
nodes = back.node_tree.nodes; nodes.clear()
emission = nodes.new('ShaderNodeEmission'); emission.inputs['Color'].default_value = (*background, 1)
output = nodes.new('ShaderNodeOutputMaterial'); back.node_tree.links.new(emission.outputs[0], output.inputs['Surface'])
bpy.ops.mesh.primitive_plane_add(size=20)
bpy.context.object.data.materials.append(back)

cases = [
    ('unlit', 'unlitgeneric', {}, base_color),
    ('two textures', 'unlittwotexture', {}, (0.3, 0.1, 0.15)),
    ('additive product', 'unlittwotexture', {'$additive': '1'}, (0.7, 0.4, 0.35)),
    ('translucent', 'unlitgeneric', {'$translucent': '1'}, (0.45, 0.325, 0.2)),
    ('modulate', 'modulate', {}, (0.36, 0.255, 0.16)),
    ('mod2x', 'modulate', {'$mod2x': '1'}, (0.42, 0.285, 0.17)),
]
objects = []
for index, (name, shader, parameters, expected) in enumerate(cases):
    material = bpy.data.materials.new(name)
    materials.build_prop_material(material, base, shader=shader, parameters=parameters, textures={'$texture2': second})
    bpy.ops.mesh.primitive_plane_add(size=0.9, location=(index - 2.5, 0, 0.1))
    obj = bpy.context.object; obj.data.uv_layers[0].name = 'material'
    obj.data.materials.append(material)
    obj['sbsp_schema'] = 1; obj['sbsp_prop_index'] = index
    # Both stored lighting modes are black, which must not darken unlit slots.
    for attribute in ('SourcePropLighting', 'SourcePropBakedLighting'):
        attr = obj.data.color_attributes.new(name=attribute, type='FLOAT_COLOR', domain='POINT')
        attr.data.foreach_set('color', [0, 0, 0, 1] * len(obj.data.vertices))
    props.set_prop_preview(obj, 'BAKED')
    assert not material.get('sbsp_use_baked_vertex_lighting')
    objects.append((obj, expected))

bpy.ops.object.camera_add(location=(0, 0, 5))
camera = bpy.context.object; camera.data.type = 'ORTHO'; camera.data.ortho_scale = 6
scene.camera = camera
bpy.context.view_layer.update()
with tempfile.TemporaryDirectory(dir=ROOT) as directory:
    scene.render.filepath = str(Path(directory) / 'effects.exr')
    bpy.ops.render.render(write_still=True)
    rendered = bpy.data.images.load(scene.render.filepath, check_existing=False)
    pixels = rendered.pixels[:]; width, height = rendered.size
    for obj, expected in objects:
        uv = world_to_camera_view(scene, camera, obj.location)
        offset = (int(uv.y * height) * width + int(uv.x * width)) * 4
        actual = pixels[offset:offset + 3]
        assert max(abs(a - b) for a, b in zip(actual, expected)) < 2e-5, (obj.active_material.name, actual, expected)
    bpy.data.images.remove(rendered)

    # Direct VertexLitGeneric callers also get alpha-weighted additive blending
    # and post-lighting detail emission in the original and baked previews.
    probe = objects[0][0]
    material = bpy.data.materials.new('VertexLitGeneric effect probe')
    probe.data.materials[0] = material
    for parameters, textures, mode, expected in (
            ({'$additive': '1', '$translucent': '1', '$alpha': '0.5'}, {}, 'GAME', (0.475, 0.35, 0.225)),
            ({'$detailblendmode': '5', '$detailblendfactor': '0.5'}, {'$detail': second}, 'BAKED', (0.25, 0.125, 0.375)),
            ({'$detailblendmode': '6', '$detailblendfactor': '0.25'}, {'$detail': second}, 'GAME', (0, 0, 0.25))):
        vertex.build_vertex_material(material, base, parameters=parameters, textures=textures)
        attr = probe.data.color_attributes['SourcePropLighting']
        value = 1 if '$additive' in parameters else 0
        attr.data.foreach_set('color', [value, value, value, 1] * len(attr.data))
        props.set_prop_preview(probe, mode)
        scene.frame_set(scene.frame_current)
        scene.render.filepath = str(Path(directory) / 'vertex_effects.exr')
        bpy.ops.render.render(write_still=True)
        rendered = bpy.data.images.load(scene.render.filepath, check_existing=False)
        uv = world_to_camera_view(scene, camera, probe.location)
        width, height = rendered.size
        offset = (int(uv.y * height) * width + int(uv.x * width)) * 4
        actual = rendered.pixels[offset:offset + 3]
        assert max(abs(a - b) for a, b in zip(actual, expected)) < 2e-5, (parameters, actual, expected)
        bpy.data.images.remove(rendered)

    # Probe the actual UV outputs, without relying on texture filtering/wrapping.
    scrolls = [('texturescroll', {'texturescrollvar': '$basetexturetransform',
                                'texturescrollrate': '2', 'texturescrollangle': '5'}),
               ('texturescroll', {'texturescrollvar': '$texture2transform',
                                 'texturescrollrate': '1.8', 'texturescrollangle': '0'})]
    material = bpy.data.materials.new('scroll probe')
    parameters = {'$nocull': '1', 'proxies': scrolls}
    materials.build_prop_material(material, base, shader='unlittwotexture', parameters=parameters, textures={'$texture2': second})
    assert not materials.material_warnings('unlittwotexture', parameters)
    for _ in range(2):  # Rebuilds must not accumulate stale animation curves.
        materials.build_prop_material(material, base, shader='unlittwotexture', parameters=parameters, textures={'$texture2': second})
    assert len(material.node_tree.animation_data.drivers) == 1
    nodes, links = material.node_tree.nodes, material.node_tree.links
    output = next(node for node in nodes if node.type == 'OUTPUT_MATERIAL')
    emission = nodes['Source unlit surface']
    first_uv = nodes['$basetexture'].inputs['Vector'].links[0].from_socket
    second_uv = nodes['$texture2'].inputs['Vector'].links[0].from_socket
    difference = nodes.new('ShaderNodeVectorMath'); difference.operation = 'SUBTRACT'
    links.new(first_uv, difference.inputs[0]); links.new(second_uv, difference.inputs[1])
    combine = nodes.new('ShaderNodeVectorMath'); combine.operation = 'ADD'
    links.new(difference.outputs[0], combine.inputs[0]); combine.inputs[1].default_value = (1, 1, 1)
    links.new(combine.outputs[0], emission.inputs['Color'])
    links.new(emission.outputs[0], output.inputs['Surface'])
    probe = objects[0][0]
    probe.data.materials[0] = material
    for frame, fps, fps_base in ((4, 20, 1), (4, 40, 1), (4, 40, 1.001), (-4, 20, 1)):
        scene.render.fps = fps; scene.render.fps_base = fps_base
        scene.frame_set(frame)
        seconds = (frame - 1) * fps_base / fps
        expected = (1 + (seconds * 2 * math.cos(math.radians(5))) % 1 - (seconds * 1.8) % 1,
                    1 - (seconds * 2 * math.sin(math.radians(5))) % 1, 1)
        scene.render.filepath = str(Path(directory) / 'scroll.exr')
        bpy.ops.render.render(write_still=True)
        rendered = bpy.data.images.load(scene.render.filepath, check_existing=False)
        uv = world_to_camera_view(scene, camera, probe.location)
        width, height = rendered.size
        offset = (int(uv.y * height) * width + int(uv.x * width)) * 4
        actual = rendered.pixels[offset:offset + 3]
        assert max(abs(a - b) for a, b in zip(actual, expected)) < 2e-5, (frame, actual, expected)
        bpy.data.images.remove(rendered)
    name = material.name
    scene.render.fps = 20; scene.render.fps_base = 1
    bpy.ops.wm.save_as_mainfile(filepath=str(Path(directory) / 'effects.blend'))
    bpy.ops.wm.open_mainfile(filepath=str(Path(directory) / 'effects.blend'))
    scene = bpy.context.scene; scene.frame_set(6)
    material = bpy.data.materials[name]
    assert abs(material.node_tree.nodes[proxies.TIME_NODE].outputs[0].default_value - 0.25) < 1e-6
    assert len(list(proxies.proxy_entries(json.loads(material['sbsp_vmt_parameters'])))) == 2
assert materials.material_warnings('unlitgeneric', {'proxies': [('sine', {})]})
assert materials.material_warnings('water', {})
print('SOURCE_BSP_PROP_EFFECTS_OK')
