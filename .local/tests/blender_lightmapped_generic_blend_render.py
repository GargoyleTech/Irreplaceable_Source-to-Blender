"""Render imported displacement blend and detail mode 0 using Cycles.

Run with Blender --background --factory-startup --python-exit-code 1 --python this_file.py.
"""
import importlib
import os
from pathlib import Path
import sys
import tempfile
import types

import bpy
from bpy_extras.object_utils import world_to_camera_view
from mathutils import Vector

ROOT = Path(os.environ.get('SBSP_ADDON_ROOT', Path(__file__).resolve().parents[2] / 'addon'))
package = types.ModuleType('source_bsp_lmg_render_test'); package.__path__ = [str(ROOT)]
sys.modules[package.__name__] = package
data = importlib.import_module(package.__name__ + '.lightmaps.lightmap_data')
meshes = importlib.import_module(package.__name__ + '.lightmaps.lightmap_import')
preview = importlib.import_module(package.__name__ + '.lightmaps.lightmap_preview')

bpy.ops.wm.read_factory_settings(use_empty=True)
texinfo = {'texU': Vector((1, 0, 0, 0)), 'texV': Vector((0, 1, 0, 0)),
           'flags': 0, 'width': 1, 'height': 1}
faces, disps, vertices = [], [], []
source_alphas = (0, 1, 127.5, 255)
for index, alpha in enumerate(source_alphas):
    x = 1.2 * index
    corners = [Vector((x, 0, 0)), Vector((x, 1, 0)),
               Vector((x+1, 1, 0)), Vector((x+1, 0, 0))]
    faces.append(dict(index=index, verts=corners, texinfo=0, lightofs=4+index*68,
                      lm_mins=(0, 0), lm_size=(3, 3), styles=(0, 255, 255, 255),
                      normal=(0, 0, 1), dispinfo=index, tex_name='synthetic'))
    disps.append(dict(index=index, power=2, map_face=index, start_pos=corners[0],
                      disp_vert_start=len(vertices), edge_neighbors=((None, None),) * 4,
                      corner_neighbors=((),) * 4))
    vertices.extend(dict(vec=Vector((0, 0, 1)), dist=0, alpha=alpha) for _ in range(25))
lighting = (bytes((100, 100, 100, 0)) * 17) * len(source_alphas)
layout = data.build_lightmap_layout(faces, [texinfo], len(lighting))
for face in faces:
    face['lm_group'] = layout[face['lightofs']]
meshes.create_displacement_objects(bpy.context, faces, disps, vertices, [texinfo], lighting,
                                   lm_cache={}, import_context=dict(import_id='blend_fixture'))
objects = {obj['sbsp_displacement_index']: obj for obj in bpy.context.scene.objects}
assert len(objects) == len(source_alphas)
# The stored scalar must drive shading even on older meshes without the
# redundant color attribute, or after editing disp_blend independently.
for obj in objects.values():
    obj.data.color_attributes.remove(obj.data.color_attributes['Source blend'])


def image(name, rgba):
    result = bpy.data.images.new(name, width=2, height=2, alpha=True, float_buffer=True, is_data=True)
    result.pixels[:] = list(rgba) * 4
    result.update()
    return result


base_color = (0.2, 0.4, 0.6)
second_color = (0.8, 0.3, 0.1)
detail_color = (0.25, 0.5, 0.75)
factor = 0.5
base = image('base', (*base_color, 1))
second = image('base2', (*second_color, 1))
detail = image('detail', (*detail_color, 1))
lightmap = image('lightmap', (1, 1, 1, 1))
material = bpy.data.materials.new('rendered blend')
preview.build_material(material, base, lightmap=lightmap, mode='ORIGINAL',
                       parameters={'$basetexture2': 'fixture/second', '$detail': 'fixture/detail',
                                   '$detailblendmode': '0', '$detailblendfactor': str(factor)},
                       textures={'$basetexture2': second, '$detail': detail})
for obj in objects.values():
    obj.data.materials.clear()
    obj.data.materials.append(material)

scene = bpy.context.scene
scene.render.engine = 'CYCLES'; scene.cycles.device = 'CPU'; scene.cycles.samples = 1
scene.cycles.use_denoising = False; scene.cycles.use_adaptive_sampling = False
scene.render.resolution_x = 480; scene.render.resolution_y = 100; scene.render.resolution_percentage = 100
scene.render.image_settings.file_format = 'OPEN_EXR'; scene.render.image_settings.color_depth = '32'
bpy.ops.object.camera_add(location=(2.3, 0.5, 5))
camera = bpy.context.object; camera.data.type = 'ORTHO'; camera.data.ortho_scale = 4.8
scene.camera = camera
bpy.context.view_layer.update()
with tempfile.TemporaryDirectory(dir=ROOT) as directory:
    scene.render.filepath = str(Path(directory) / 'blend.exr')
    bpy.ops.render.render(write_still=True)
    rendered = bpy.data.images.load(scene.render.filepath, check_existing=False)
    pixels = rendered.pixels[:]; width, height = rendered.size
    for index, alpha in enumerate(source_alphas):
        point = Vector((1.2*index+0.5, 0.5, 0))
        uv = world_to_camera_view(scene, camera, point)
        offset = (min(height-1, int(uv.y*height))*width + min(width-1, int(uv.x*width)))*4
        actual = tuple(pixels[offset:offset+3])
        blend = alpha / 255
        expected = tuple((a*(1-blend)+b*blend)*(1-factor+factor*2*d)
                         for a, b, d in zip(base_color, second_color, detail_color))
        assert max(abs(a-b) for a, b in zip(actual, expected)) < 1e-4, (alpha, actual, expected)
    bpy.data.images.remove(rendered)
print('SOURCE_BSP_LIGHTMAPPED_GENERIC_BLEND_RENDER_OK')
