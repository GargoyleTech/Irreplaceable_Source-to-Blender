"""Check imported color sockets in all three Blender working spaces.

Run with --background --factory-startup --python-exit-code 1 --python this_file.py.
"""
import importlib
from pathlib import Path
import sys
import tempfile
import types

import bpy
from mathutils import Color


ROOT = Path(__file__).resolve().parents[2] / 'addon'
package = types.ModuleType('source_bsp_color_test')
package.__path__ = [str(ROOT)]
sys.modules[package.__name__] = package
colors = importlib.import_module(package.__name__ + '.lightmaps.color_management')
lighting = importlib.import_module(package.__name__ + '.lighting.light_import')
materials = importlib.import_module(package.__name__ + '.lightmaps.lightmap_preview')
props = importlib.import_module(package.__name__ + '.materials.prop_material')
skybox = importlib.import_module(package.__name__ + '.lighting.skybox_nodes')
SourceLight = importlib.import_module(package.__name__ + '.lighting.light_data').SourceLight

bpy.ops.wm.read_factory_settings(use_empty=True)

# Independent reference values for linear Rec.709 (1, .5, .25), with chromatic
# adaptation for ACEScg. The unequal channels detect an extra gamma conversion.
REFERENCE = {
    'Linear Rec.709': (1.0, 0.5, 0.25),
    'Linear Rec.2020': (0.8028732, 0.5317076, 0.2842969),
    'ACEScg': (0.7947034, 0.5317336, 0.2928542),
}


def close(actual, expected):
    actual, expected = tuple(actual), tuple(expected)
    assert len(actual) == len(expected), (actual, expected)
    assert all(abs(a - b) < 2e-5 * max(1, abs(b))
               for a, b in zip(actual, expected)), (actual, expected)


def image(name, rgba, data=False):
    result = bpy.data.images.new(name, width=2, height=2, float_buffer=True,
                                 is_data=data)
    result.colorspace_settings.name = 'Non-Color' if data else 'Linear Rec.709'
    result.pixels[:] = list(rgba) * 4
    result.pack()
    return result


base = image('Linear Source base', (1, 0.5, 0.25, 0.4))
normal = image('Source normal data', (0.5, 0.5, 1, 0.6), True)
detail = image('Source detail data', (0.5, 0.3, 0.1, 0.8), True)
mask = image('Source reflection mask', (0.2, 0.4, 0.6, 1), True)
parameters = {
    '$color': '[1 .5 .25]', '$color2': '{255 127.5 63.75}',
    '$detailtint': '[4 2 1]', '$detailblendmode': '5',
    '$envmap': 'env_cubemap', '$envmaptint': '[1 .5 .25]',
    '$selfillum': '1', '$selfillumtint': '[2 1 .5]',
    '$phong': '1', '$phongtint': '[1 .5 .25]',
    '$phongfresnelranges': '[.2 .4 1.2]',
    '$basetexturetransform': 'center .5 .5 scale 2 3 rotate 0 translate .1 .2',
}
textures = {'$detail': detail, '$bumpmap2': normal, '$bumpmask': normal}
rebuild = bpy.data.materials.new('Rebuilt across working spaces')
rebuild.use_fake_user = True


def tint_sockets(material, expected):
    nodes = material.node_tree.nodes
    for name, scale in (('$color', 1), ('$color2', 1), ('$detailtint', 4),
                        ('$selfillumtint', 2), ('$detailtint post lighting', 4)):
        close(nodes[name].inputs[2].default_value,
              (*[v * scale for v in expected], 1))
    # With no reflection mask the authored tint goes straight to a color socket.
    close(nodes['$envmap'].inputs['Color'].default_value, (*expected, 1))
    assert nodes['$basetexture'].image == base
    assert nodes['$bumpmap'].image == normal
    # Normal blending and UV scale are numeric vectors, even with RGB sockets.
    assert any(node.type == 'MIX_RGB' and node.blend_type == 'SUBTRACT'
               and tuple(node.inputs[2].default_value) == (0.5, 0.5, 0.5, 1)
               for node in nodes)
    assert any(node.type == 'VECT_MATH' and node.operation == 'MULTIPLY'
               and tuple(node.inputs[1].default_value) == (2, 3, 1)
               for node in nodes)


class ImageLoader:
    def load_bytes(self, data, source, role):
        return data


for space, expected in REFERENCE.items():
    bpy.ops.wm.set_working_color_space(working_space=space, convert_colors=False)
    assert bpy.data.colorspace.working_space == space
    pixels_before = tuple(base.pixels[:4])
    close(colors.source_color((1, 0.5, 0.25, 0.37)), (*expected, 0.37))
    close(colors.source_color((8, 4, 2)), [v * 8 for v in expected])
    close(colors.source_color((-1, 0.5, 2, 0.2)),
          (*Color((-1, 0.5, 2)).from_rec709_linear_to_scene_linear(), 0.2))
    for neutral in (0, 0.5, 1, 4):
        assert colors.source_color((neutral,) * 3) == (neutral,) * 3

    meta = dict(import_id=space, source_path='fixture.bsp')
    lights = [SourceLight(kind, intensity=(8, 4, 2))
              for kind in ('POINT', 'SPOT', 'SURFACE', 'SUN', 'AMBIENT')]
    summary = lighting.import_source_lights(
        bpy.context, types.SimpleNamespace(path='fixture.bsp'), meta, parsed=(lights, []))
    assert len(summary['objects']) == 4 and summary['ambient'] == 1
    for obj in summary['objects']:
        controls = obj.data.node_tree.nodes['Source Light'].inputs
        close(controls['Color'].default_value, (*expected, 1))
        assert controls['Source Intensity'].default_value == 8
    ambient = [node for node in summary['world'].node_tree.nodes
               if node.get('sbsp_import_id') == space]
    assert len(ambient) == 1
    close(ambient[0].inputs['Color'].default_value, (*expected, 1))
    assert ambient[0].inputs['Source Intensity'].default_value == 8

    materials.build_material(rebuild, base, normal, parameters=parameters, textures=textures)
    tint_sockets(rebuild, expected)
    # Rebuild from stored Source parameters, rather than converting old sockets.
    materials.build_material(rebuild, base, normal)
    tint_sockets(rebuild, expected)
    masked = bpy.data.materials.new('Masked reflections ' + space)
    materials.build_material(masked, base, normal, parameters=parameters,
                             textures={**textures, '$envmapmask': mask})
    close(masked.node_tree.nodes['$envmapmask tint'].inputs[1].default_value,
          (*expected, 1))
    for flag in ('$basealphaenvmapmask', '$normalmapalphaenvmapmask'):
        vector_tint = bpy.data.materials.new(flag + space)
        materials.build_material(vector_tint, base, normal,
                                 parameters={**parameters, flag: '1'}, textures=textures)
        scale = vector_tint.node_tree.nodes['$envmap'].inputs['Color'].links[0].from_node
        close(scale.inputs[0].default_value, expected)

    for shader in ('vertexlitgeneric', 'unlitgeneric', 'unlittwotexture', 'modulate'):
        material = bpy.data.materials.new(shader + space)
        props.build_prop_material(material, base, normal, shader=shader,
                                  parameters=parameters, textures=textures)
        close(material.node_tree.nodes['$color'].inputs[2].default_value, (*expected, 1))
        if shader == 'vertexlitgeneric':
            response = material.node_tree.nodes['Source Phong response']
            close(response.inputs['Tint'].default_value, (*expected, 1))
            close([response.inputs[name].default_value for name in
                   ('Fresnel minimum', 'Fresnel middle', 'Fresnel maximum')], (0.2, 0.4, 1.2))

    record = dict(texture=types.SimpleNamespace(data=base, source='fixture'),
                  parameter='$basetexture', values={'$color': '[1 .5 .25]'})
    group, warnings = skybox.create_sky_group(
        dict(name='working space fixture', faces={'rt': record}), space, ImageLoader())
    assert group is not None and not warnings, warnings
    sky_tint = group.nodes['Sky RT'].outputs['Color'].links[0].to_node
    close(sky_tint.inputs[1].default_value, expected)
    close(group.nodes['Missing sky face LF'].outputs[0].default_value,
          (*Color((1, 0, 1)).from_rec709_linear_to_scene_linear(), 1))
    assert base.colorspace_settings.name == 'Linear Rec.709'
    assert all(img.colorspace_settings.name == 'Non-Color' for img in (normal, detail, mask))
    close(base.pixels[:4], pixels_before)
    print('SOURCE_BSP_WORKING_SPACE_OK', space)

# Saved sockets and raw VMT parameters survive reopening and rebuilding.
with tempfile.TemporaryDirectory() as directory:
    saved = Path(directory) / 'working-space.blend'
    bpy.ops.wm.save_as_mainfile(filepath=str(saved))
    bpy.ops.wm.open_mainfile(filepath=str(saved))
    assert bpy.data.colorspace.working_space == 'ACEScg'
    base = bpy.data.images['Linear Source base']
    normal = bpy.data.images['Source normal data']
    rebuild = bpy.data.materials['Rebuilt across working spaces']
    tint_sockets(rebuild, REFERENCE['ACEScg'])
    materials.build_material(rebuild, rebuild['sbsp_base_image'], rebuild['sbsp_normal_image'])
    tint_sockets(rebuild, REFERENCE['ACEScg'])
print('SOURCE_BSP_WORKING_SPACES_OK', bpy.app.version_string)
