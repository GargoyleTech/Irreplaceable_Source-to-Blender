"""Render displacement additive/alpha blends over a visible background.

Also load Futura's two affected VMTs from the BSP and installed TF2 assets.
"""
import importlib
import math
from pathlib import Path
import sys
import tempfile
import types

import bpy

from sys import path as _sys_path
from pathlib import Path as _Path
_sys_path.insert(0, str(_Path(__file__).resolve().parent))
from _support import game_path
from bpy_extras.object_utils import world_to_camera_view
from mathutils import Vector

ROOT = Path(__file__).resolve().parents[2] / 'addon'
tempfile.tempdir = str(ROOT)
package = types.ModuleType('sbsp_disp_alpha'); package.__path__ = [str(ROOT)]
sys.modules[package.__name__] = package
preview = importlib.import_module(package.__name__ + '.lightmaps.lightmap_preview')
textures = importlib.import_module(package.__name__ + '.assets.texture_import')
io = importlib.import_module(package.__name__ + '.bsp.bsp_lightmap_io')
bpy.ops.wm.read_factory_settings(use_empty=True)
scene = bpy.context.scene


def image(name, rgba):
    result = bpy.data.images.new(name, width=2, height=2, alpha=True, float_buffer=True, is_data=True)
    result.colorspace_settings.name = 'Non-Color'
    result.pixels[:] = list(rgba) * 4
    return result


def plane(name, x, y, material, reverse=False, z=0, size=1):
    mesh = bpy.data.meshes.new(name)
    mesh.from_pydata([(0, 0, 0), (size, 0, 0), (size, size, 0), (0, size, 0)], [],
                     [(3, 2, 1, 0) if reverse else (0, 1, 2, 3)])
    uv = mesh.uv_layers.new(name='material')
    uv.data.foreach_set('uv', [.5, .5] * 4)
    obj = bpy.data.objects.new(name, mesh)
    scene.collection.objects.link(obj)
    obj.location = (x, y, z)
    mesh.materials.append(material)
    return obj


lightmap = image('White lightmap', (1, 1, 1, 1))
lightmap['sbsp_role'] = 'base'; lightmap['sbsp_style_slot'] = 0
second_color = (.4, .2, .1)
second = image('Concrete with different alpha', (*second_color, .1))
modulation = image('Blend modulation', (.25, .5, 0, 1))
background_color = (.125, .25, .375)
background = bpy.data.materials.new('Visible background')
nodes, links = background.node_tree.nodes, background.node_tree.links
nodes.clear()
emission = nodes.new('ShaderNodeEmission'); emission.inputs['Color'].default_value = (*background_color, 1)
output = nodes.new('ShaderNodeOutputMaterial'); links.new(emission.outputs[0], output.inputs['Surface'])
plane('Background', -1, -1, background, z=-1, size=12)

# The second texture's alpha is intentionally different: it controls the
# reflection blend, while framebuffer opacity comes from the first texture.
cases = [
    ('add', {'$additive': '1'}, 1, 1, False),
    ('add constant alpha', {'$additive': '1', '$alpha': '.4'}, 1, .4, False),
    ('add texture alpha', {'$additive': '1', '$translucent': '1'}, .5, .5, False),
    ('translucent', {'$translucent': '1'}, .5, .5, False),
    ('opaque', {}, 1, 1, False),
    ('add backface', {'$additive': '1'}, 1, 0, True),
    ('add nocull', {'$additive': '1', '$nocull': '1'}, 1, 1, True),
]
alphas = (0, .25, .5, .75, 1)
checks = []
for row, (name, parameters, base_alpha, opacity, reverse) in enumerate(cases):
    base = image(name + ' black', (0, 0, 0, base_alpha))
    material = bpy.data.materials.new(name)
    values = dict(parameters, **{'$basetexture2': 'fixture/concrete', '$blendmodulatetexture': 'fixture/mask'})
    preview.build_material(material, base, lightmap=lightmap, mode='ORIGINAL', parameters=values,
                           textures={'$basetexture2': second, '$blendmodulatetexture': modulation})
    # Rebuilding from saved parameters must retain the transparency setup.
    preview.build_material(material, base, lightmap=lightmap, mode='ORIGINAL')
    if parameters.get('$additive'):
        assert material.node_tree.nodes.get('Source additive blending')
        assert material.use_backface_culling == ('$nocull' not in parameters)
    for column, alpha in enumerate(alphas):
        obj = plane(name + str(alpha), column * 1.2, row * 1.2, material, reverse)
        attr = obj.data.attributes.new('disp_blend', 'FLOAT', 'CORNER')
        attr.data.foreach_set('value', [alpha] * 4)
        t = max(0, min(1, (alpha - .25) / .5))
        blend = t*t*(3-2*t)
        surface = tuple(value * blend for value in second_color)
        if reverse and '$nocull' not in parameters:
            expected = background_color
        elif parameters.get('$additive'):
            expected = tuple(a + b * opacity for a, b in zip(background_color, surface))
        elif parameters.get('$translucent'):
            expected = tuple(a * (1-opacity) + b * opacity for a, b in zip(background_color, surface))
        else:
            expected = surface
        checks.append((obj, expected))

scene.render.engine = 'CYCLES'; scene.cycles.device = 'CPU'; scene.cycles.samples = 16
scene.cycles.use_denoising = False; scene.cycles.use_adaptive_sampling = False
scene.cycles.diffuse_bounces = 0
scene.render.resolution_x = 240; scene.render.resolution_y = 336; scene.render.resolution_percentage = 100
scene.render.image_settings.file_format = 'OPEN_EXR'; scene.render.image_settings.color_depth = '32'
sun = bpy.data.lights.new('Sun', 'SUN'); sun.energy = math.pi; sun.angle = 0
scene.collection.objects.link(bpy.data.objects.new('Sun', sun))
bpy.ops.object.camera_add(location=(2.9, 4.1, 10))
camera = bpy.context.object; camera.data.type = 'ORTHO'; camera.data.ortho_scale = 8.4
scene.camera = camera
bpy.context.view_layer.update()
with tempfile.TemporaryDirectory(dir=ROOT) as directory:
    scene.render.filepath = str(Path(directory) / 'alpha.exr')
    for game in (True, False):
        for obj, _ in checks:
            preview.set_material_lighting(obj.active_material, game)
        bpy.ops.render.render(write_still=True)
        rendered = bpy.data.images.load(scene.render.filepath, check_existing=False)
        pixels = rendered.pixels[:]; width, height = rendered.size
        for obj, expected in checks:
            uv = world_to_camera_view(scene, camera, obj.location + Vector((.5, .5, 0)))
            offset = (int(uv.y * height) * width + int(uv.x * width)) * 4
            actual = pixels[offset:offset + 3]
            # Stochastic transparent/diffuse mixing needs some tolerance.
            assert max(abs(a-b) for a, b in zip(actual, expected)) < .08, (obj.name, game, actual, expected)
        bpy.data.images.remove(rendered)

game = Path(game_path('TF2'))
path = game / 'maps/cp_futura_rc1c.bsp'
if path.is_file():
    document = io.read_document(path, 'HDR')
    real = []
    for index, name in enumerate(('futura_blendconcretetoclear', 'futura_blendconcretetoclear2')):
        material = bpy.data.materials.new(name)
        preview.build_material(material, lightmap=lightmap, mode='ORIGINAL')
        obj = plane(name, index, 0, material)
        obj['vmt_name'] = 'futura_town/' + name
        real.append(obj)
    summary = textures.assign_vmt_textures_to_objects(game, real, document=document)
    assert summary['objects'] == 2 and not summary['warnings'], summary
    for obj in real:
        nodes = obj.active_material.node_tree.nodes
        assert nodes.get('Source additive blending') and nodes.get('Source backface culling')
        assert nodes.get('Source displacement blend') and nodes.get('$blendmodulatetexture')
print('SOURCE_BSP_DISPLACEMENT_ALPHA_OK')
