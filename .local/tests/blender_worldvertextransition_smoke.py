"""Import and render WorldVertexTransition textures and scalar displacement alpha.

Run with --background --factory-startup --python-exit-code 1 --python this_file.py.
Optional -- <game directory> also checks nature/blendrockground004 from that game.
"""
import importlib
import json
import os
from pathlib import Path
import struct
import sys
import tempfile
import types

import bpy
from bpy_extras.object_utils import world_to_camera_view
from mathutils import Vector

ROOT = Path(os.environ.get('SBSP_ADDON_ROOT', Path(__file__).resolve().parents[2] / 'addon'))
sys.path.insert(0, str(ROOT.parent))
package = types.ModuleType('source_bsp_transition_test'); package.__path__ = [str(ROOT)]
sys.modules[package.__name__] = package
textures = importlib.import_module(package.__name__ + '.assets.texture_import')
preview = importlib.import_module(package.__name__ + '.lightmaps.lightmap_preview')


def vtf(rgba):
    header = bytearray(80)
    header[:4] = b'VTF\0'
    struct.pack_into('<3I', header, 4, 7, 2, len(header))
    struct.pack_into('<HHIH', header, 16, 4, 4, 0, 1)
    struct.pack_into('<I', header, 52, 12)  # Source SDK IMAGE_FORMAT_BGRA8888
    header[56] = 1
    struct.pack_into('<i', header, 57, -1)
    struct.pack_into('<H', header, 63, 1)
    r, g, b, a = rgba
    return bytes(header) + bytes((b, g, r, a)) * 16


def surface(name, alpha, column, row, lightmap):
    bpy.ops.mesh.primitive_plane_add(size=1, location=(column * 1.2, row * 1.2, 0))
    obj = bpy.context.object
    obj.name = name + ' ' + str(alpha)
    obj['vmt_name'] = 'fixture/' + name
    obj.data.uv_layers.active.name = 'material'
    obj.data.uv_layers.new(name='lightmap_atlas', do_init=True)
    if alpha is not None:
        attr = obj.data.attributes.new('disp_blend', 'FLOAT', 'CORNER')
        attr.data.foreach_set('value', [alpha] * len(obj.data.loops))
    # Deliberately disagree with the scalar: shading must read disp_blend.
    color = obj.data.color_attributes.new('Source blend', 'FLOAT_COLOR', 'CORNER')
    color.data.foreach_set('color', [1.0] * (4 * len(obj.data.loops)))
    material = bpy.data.materials.new(obj.name)
    material['sbsp_schema'] = 1
    textures.wire_basic_material(material, None, lightmap=lightmap)
    obj.data.materials.append(material)
    return obj


def upstream(socket):
    found, pending = set(), [socket]
    while pending:
        for link in pending.pop().links:
            if link.from_node not in found:
                found.add(link.from_node)
                pending.extend(link.from_node.inputs)
    return found


def assert_graph(material, masked, ssbump=True):
    nodes = material.node_tree.nodes
    attr = nodes['Source displacement blend']
    assert attr.type == 'ATTRIBUTE' and attr.attribute_name == 'disp_blend'
    assert material['sbsp_vmt_shader'] == 'worldvertextransition'
    assert material['sbsp_vmt_texture_basetexture2']['sbsp_texture_role'] == 'base'
    assert material['sbsp_vmt_texture_bumpmap2']['sbsp_texture_role'] == ('ssbump' if ssbump else 'normal')
    if masked:
        mask = material['sbsp_vmt_texture_blendmodulatetexture']
        assert mask.colorspace_settings.name == 'Non-Color'
    for socket in (nodes['Source basic diffuse'].inputs['Color'],
                   nodes['Source basic diffuse'].inputs['Normal']):
        contributing = upstream(socket)
        assert nodes['$basetexture2' if socket.name == 'Color' else '$bumpmap2'] in contributing
        if not json.loads(material['sbsp_vmt_parameters']).get('$maskedblending'):
            assert attr in contributing
        if masked:
            assert nodes['$blendmodulatetexture'] in contributing
    assert nodes['$basetexture2 blend'].inputs[0].links[0].from_socket == nodes['$bumpmap2 blend'].inputs[0].links[0].from_socket


bpy.ops.wm.read_factory_settings(use_empty=True)
scene = bpy.context.scene
lightmap = bpy.data.images.new('white lightmap', width=2, height=2, float_buffer=True, is_data=True)
lightmap.pixels[:] = [1.0] * 16
lightmap['sbsp_role'] = 'base'; lightmap['sbsp_style_slot'] = 0
lightmap.pack()
alphas = (0, 1 / 255, 0.25, 0.5, 0.75, 1, None)
cases = [('plain', '', True), ('modulated', '"$blendmodulatetexture" "fixture/mask"', True),
         ('masked', '"$blendmodulatetexture" "fixture/mask" "$maskedblending" "1"', True),
         ('normal', '', False)]
objects = []
with tempfile.TemporaryDirectory(dir=ROOT) as directory:
    root = Path(directory)
    fixture = root / 'materials' / 'fixture'; fixture.mkdir(parents=True)
    for name, rgba in {'red': (255, 0, 0, 255), 'blue': (0, 0, 255, 255),
                       'bump': (51, 153, 77, 255), 'bump2': (179, 38, 102, 255),
                       'mask': (64, 153, 0, 255)}.items():
        (fixture / (name + '.vtf')).write_bytes(vtf(rgba))
    for row, (name, extra, ssbump) in enumerate(cases):
        (fixture / (name + '.vmt')).write_text(
            '"WorldVertexTransition" { "$basetexture" "fixture/red" '
            '"$basetexture2" "fixture/blue" "$bumpmap" "fixture/bump" '
            '"$bumpmap2" "fixture/bump2" "$ssbump" "' + str(int(ssbump)) + '" ' + extra + ' }')
        objects.extend(surface(name, alpha, column, row, lightmap) for column, alpha in enumerate(alphas))
    summary = textures.assign_vmt_textures_to_objects(root, objects)
    assert summary['objects'] == len(objects) and not summary['warnings'], summary
    for obj in objects:
        row = round(obj.location.y / 1.2)
        material = obj.data.materials[0]
        assert_graph(material, bool(cases[row][1]), cases[row][2])
        # Rebuild using persisted parameters/images, as preview/bake changes do.
        preview.build_material(material, material['sbsp_base_image'], material.get('sbsp_normal_image'), lightmap,
                               mode='ORIGINAL', ssbump=material.get('sbsp_ssbump_image'))
        assert_graph(material, bool(cases[row][1]), cases[row][2])

    scene.render.engine = 'CYCLES'; scene.cycles.device = 'CPU'; scene.cycles.samples = 1
    scene.cycles.use_denoising = False; scene.cycles.use_adaptive_sampling = False
    scene.render.resolution_x = 560; scene.render.resolution_y = 320; scene.render.resolution_percentage = 100
    scene.render.image_settings.file_format = 'OPEN_EXR'; scene.render.image_settings.color_depth = '32'
    bpy.ops.object.camera_add(location=(3.6, 1.8, 10))
    camera = bpy.context.object; camera.data.type = 'ORTHO'; camera.data.ortho_scale = 8.4
    scene.camera = camera
    bpy.context.view_layer.update()

    def render_and_check(bumps=False):
        scene.render.filepath = str(root / ('bumps.exr' if bumps else 'albedo.exr'))
        bpy.ops.render.render(write_still=True)
        rendered = bpy.data.images.load(scene.render.filepath, check_existing=False)
        pixels = rendered.pixels[:]; width, height = rendered.size
        for obj in objects:
            column, row = round(obj.location.x / 1.2), round(obj.location.y / 1.2)
            blend = alphas[column] or 0
            if row == 1:
                low, high = (153 - 64) / 255, (153 + 64) / 255
                t = max(0, min(1, (blend - low) / (high - low)))
                blend = t * t * (3 - 2 * t)
            elif row == 2:
                blend = 153 / 255
            expected = (1 - blend, 0, blend)
            if bumps:
                expected = tuple((a * (1 - blend) + b * blend) / 255
                                 for a, b in zip((51, 153, 77), (179, 38, 102)))
            uv = world_to_camera_view(scene, camera, obj.location)
            offset = (int(uv.y * height) * width + int(uv.x * width)) * 4
            actual = pixels[offset:offset + 3]
            assert len(actual) == 3 and max(abs(a - b) for a, b in zip(actual, expected)) < 2e-4, (obj.name, bumps, actual, expected)
        bpy.data.images.remove(rendered)

    render_and_check()
    blend_path = str(root / 'transition.blend')
    bpy.ops.wm.save_as_mainfile(filepath=blend_path)
    bpy.ops.wm.open_mainfile(filepath=blend_path)
    scene = bpy.context.scene; camera = scene.camera
    objects = [obj for obj in scene.objects if obj.type == 'MESH']
    for obj in objects:
        material = obj.data.materials[0]
        row = round(obj.location.y / 1.2)
        assert_graph(material, bool(cases[row][1]), cases[row][2])
        # Inspect the encoded blended vectors numerically, before SSBump/normal decoding.
        nodes, links = material.node_tree.nodes, material.node_tree.links
        emission = nodes.new('ShaderNodeEmission')
        links.new(nodes['$bumpmap2 blend'].outputs[0], emission.inputs['Color'])
        output = next(node for node in nodes if node.type == 'OUTPUT_MATERIAL' and node.is_active_output)
        links.new(emission.outputs[0], output.inputs['Surface'])
    render_and_check(bumps=True)

    arguments = sys.argv[sys.argv.index('--') + 1:] if '--' in sys.argv else []
    if arguments:
        real = surface('real', 0.5, 0, 0, bpy.data.images['white lightmap'])
        real['vmt_name'] = 'nature/blendrockground004'
        summary = textures.assign_vmt_textures_to_objects(arguments[0], [real])
        assert summary['objects'] == 1 and not summary['warnings'], summary
        assert_graph(real.data.materials[0], True)

print('SOURCE_BSP_WORLDVERTEXTRANSITION_OK', bpy.app.version_string)
