"""Real Blender custom-normal integration with generated unequal-power patches.

Optional -- <artifact directory> writes before/after renders and a saved blend.
"""
import importlib
import math
import os
from pathlib import Path
import sys
import types

import bpy
from mathutils import Vector

ROOT = Path(os.environ.get('SBSP_ADDON_ROOT', Path(__file__).resolve().parents[2] / 'addon'))
package = types.ModuleType('source_bsp_displacement_test'); package.__path__ = [str(ROOT)]
sys.modules[package.__name__] = package
data = importlib.import_module(package.__name__ + '.lightmaps.lightmap_data')
normals = importlib.import_module(package.__name__ + '.bsp.displacement_normals')
meshes = importlib.import_module(package.__name__ + '.lightmaps.lightmap_import')

bpy.ops.wm.read_factory_settings(use_empty=True)
texinfo = {'texU': Vector((1, 0, 0, 0)), 'texV': Vector((0, 1, 0, 0)),
           'flags': 0, 'width': 1, 'height': 1}
faces, disps, vertices = [], [], []
for index, power in ((0, 2), (1, 3)):
    side = (1 << power) + 1
    corners = [Vector((index, 0, 0)), Vector((index, 1, 0)),
               Vector((index+1, 1, 0)), Vector((index+1, 0, 0))]
    faces.append(dict(index=index, verts=corners, texinfo=0, lightofs=4+index*68,
                      lm_mins=(0, 0), lm_size=(3, 3), styles=(0, 255, 255, 255),
                      normal=(0, 0, 1), dispinfo=index, tex_name='synthetic'))
    edges = [[None, None] for _ in range(4)]
    edges[2 if index == 0 else 0][0] = dict(index=1-index, orientation=0, span=0, neighbor_span=0)
    disps.append(dict(index=index, power=power, map_face=index, start_pos=corners[0],
                      disp_vert_start=len(vertices), edge_neighbors=edges,
                      corner_neighbors=((),) * 4))
    for y in range(side):
        for x in range(side):
            wx = index+x/(side-1)
            vertices.append(dict(vec=Vector((0, 0, 1)), dist=0.8*(wx-1)**2,
                                 alpha=(0.0, 1.0, 127.5, 255.0)[(y * side + x) % 4]))
lighting = (bytes((100, 100, 100, 0)) * 17) * 2
layout = data.build_lightmap_layout(faces, [texinfo], len(lighting))
for face in faces:
    face['lm_group'] = layout[face['lightofs']]
meshes.create_displacement_objects(bpy.context, faces, disps, vertices, [texinfo], lighting,
                                   lm_cache={}, import_context=dict(import_id='normals_fixture'))
objects = {obj['sbsp_displacement_index']: obj for obj in bpy.context.scene.objects}
assert len(objects) == 2
assert {i: len(o.data.vertices) for i, o in objects.items()} == {0: 25, 1: 81}
patches = {i: dict(power=disps[i]['power'], positions=[tuple(v.co) for v in obj.data.vertices],
                   edge_neighbors=disps[i]['edge_neighbors'], corner_neighbors=((),) * 4)
           for i, obj in objects.items()}
result = normals.stitch_displacement_normals(patches)
actual = {}
for index, obj in objects.items():
    mesh = obj.data
    assert mesh.has_custom_normals
    assert all(p.use_smooth for p in mesh.polygons)
    assert mesh.uv_layers.get('material') and mesh.uv_layers.get('lightmap_atlas')
    assert mesh.attributes.get('disp_blend')
    blend = mesh.color_attributes['Source blend']
    for loop in mesh.loops:
        source_alpha = vertices[disps[index]['disp_vert_start'] + loop.vertex_index]['alpha']
        expected_alpha = source_alpha / 255.0
        assert abs(mesh.attributes['disp_blend'].data[loop.index].value - expected_alpha) < 1e-6
        assert all(abs(channel - expected_alpha) < 1e-6 for channel in blend.data[loop.index].color)
    assert obj['sbsp_normal_source'] == 'source_grid_and_bsp_neighbors'
    values = {}
    for loop, normal in zip(mesh.loops, mesh.corner_normals):
        expected = Vector(result.normals[index][loop.vertex_index])
        assert (normal.vector - expected).length < 2e-4, (index, loop.vertex_index, normal.vector, expected)
        values[loop.vertex_index] = normal.vector.copy()
    actual[index] = values
pairs = normals.shared_edge_vertices(2, 2, 3, disps[0]['edge_neighbors'][2][0])
before = {i: normals.grid_normals(patch['positions'], patch['power']) for i, patch in patches.items()}
max_before = max(Vector(before[0][a]).angle(Vector(before[1][b])) for a, b in pairs)
max_after = max(actual[0][a].angle(actual[1][b]) for a, b in pairs)
assert max_before > math.radians(10)
assert max_after < math.radians(0.05), math.degrees(max_after)

arguments = sys.argv[sys.argv.index('--')+1:] if '--' in sys.argv else []
if arguments:
    directory = Path(arguments[0]); directory.mkdir(parents=True, exist_ok=True)
    material = bpy.data.materials.new('Neutral normal comparison')
    material.node_tree.nodes.clear()
    diffuse = material.node_tree.nodes.new('ShaderNodeBsdfDiffuse')
    diffuse.inputs['Color'].default_value = (0.55, 0.55, 0.55, 1)
    output = material.node_tree.nodes.new('ShaderNodeOutputMaterial')
    material.node_tree.links.new(diffuse.outputs[0], output.inputs['Surface'])
    for obj in objects.values():
        obj.data.materials.clear(); obj.data.materials.append(material)
    bpy.ops.object.camera_add(location=(1, -1.8, 4.8))
    camera = bpy.context.object
    camera.rotation_euler = (Vector((1, 0.5, 0.3))-camera.location).to_track_quat('-Z', 'Y').to_euler()
    camera.data.type = 'ORTHO'; camera.data.ortho_scale = 2.6
    scene = bpy.context.scene; scene.camera = camera
    scene.world = bpy.data.worlds.new('Comparison world'); scene.world.color = (0.025,) * 3
    bpy.ops.object.light_add(type='SUN')
    sun = bpy.context.object; sun.rotation_euler = (0, math.radians(-35), 0); sun.data.energy = 2.5
    scene.render.engine = 'CYCLES'; scene.cycles.device = 'CPU'; scene.cycles.samples = 32
    scene.render.resolution_x = 640; scene.render.resolution_y = 360; scene.render.resolution_percentage = 100
    for mode in ('before', 'after'):
        for i, obj in objects.items():
            obj.data.normals_split_custom_set_from_vertices(before[i] if mode == 'before' else result.normals[i])
            obj.data.update()
        bpy.context.view_layer.update()
        scene.render.filepath = str(directory / ('displacement-normals-' + mode + '.png'))
        bpy.ops.render.render(write_still=True)
    blend = directory / 'displacement-normals-validation.blend'
    bpy.ops.wm.save_as_mainfile(filepath=str(blend))
    bpy.ops.wm.open_mainfile(filepath=str(blend))
    assert all(obj.data.has_custom_normals for obj in bpy.context.scene.objects if obj.type == 'MESH')
print('SOURCE_BSP_DISPLACEMENT_NORMALS_OK', bpy.app.version_string,
      {'before_degrees': math.degrees(max_before), 'after_degrees': math.degrees(max_after), **result.stats})
