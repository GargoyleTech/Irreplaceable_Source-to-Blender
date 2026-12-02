"""Real Cycles prop vertex-light bake and transactional state regression.

Run with Blender --background --factory-startup --python-exit-code 1 --python this_file.py.
"""
import importlib
import math
from pathlib import Path
import sys
import types
from unittest.mock import patch

import bpy

ROOT = Path(__file__).resolve().parents[2] / 'addon'
package = types.ModuleType('source_bsp_vertex_bake_test')
package.__path__ = [str(ROOT)]
sys.modules[package.__name__] = package
bake = importlib.import_module(package.__name__ + '.baking.vertex_light_bake')
lightmap_bake = importlib.import_module(package.__name__ + '.baking.lightmap_bake')
vertexlit = importlib.import_module(package.__name__ + '.materials.vertexlit_material')
props = importlib.import_module(package.__name__ + '.models.prop_import')
lighting = importlib.import_module(package.__name__ + '.models.prop_lighting')

bpy.ops.wm.read_factory_settings(use_empty=True)
bake_panels = importlib.import_module(package.__name__ + '.ui.bake_panels')
bake_panels.register()
scene = bpy.context.scene
scene.sbsp_bake_samples = 32
scene.sbsp_bake_bounces = 1
scene.sbsp_bake_device = 'CPU'
scene.render.engine = 'BLENDER_EEVEE'
scene.cycles.samples = 9
scene.world = bpy.data.worlds.new('black world')
scene.world.node_tree.nodes['Background'].inputs['Strength'].default_value = 0


def make_prop(index, angle):
    mesh = bpy.data.meshes.new('fixture mesh ' + str(index))
    mesh.from_pydata([(-1, -1, 0), (1, -1, 0), (1, 1, 0), (-1, 1, 0)], [], [(0, 1, 2, 3)])
    mesh.polygons[0].use_smooth = True
    mesh.normals_split_custom_set_from_vertices([(0, 0, 1)] * 4)
    mesh.update()
    material = bpy.data.materials.new('fixture material ' + str(index))
    vertexlit.build_vertex_material(material)
    mesh.materials.append(material)
    original = mesh.color_attributes.new(name='SourcePropLighting', type='FLOAT_COLOR', domain='POINT')
    original.data.foreach_set('color', [0.11, 0.22, 0.33, 1] * 4)
    obj = bpy.data.objects.new('prop ' + str(index), mesh)
    scene.collection.objects.link(obj)
    obj['sbsp_schema'] = 1
    obj['sbsp_prop_index'] = index
    obj.location.x = 4 * index
    obj.rotation_euler.y = math.radians(angle)
    return obj, material


flat, flat_material = make_prop(0, 0)
tilted, tilted_material = make_prop(1, 60)
tilted.data = flat.data
tilted.material_slots[0].link = 'OBJECT'
tilted.material_slots[0].material = tilted_material
assert flat.data == tilted.data
sun_data = bpy.data.lights.new('fixture sun', 'SUN')
sun_data.energy = 1.0
sun_data.angle = 0
sun = bpy.data.objects.new('fixture sun', sun_data)
scene.collection.objects.link(sun)
for obj in (flat, tilted):
    obj.select_set(True)
bpy.context.view_layer.objects.active = flat
bpy.context.view_layer.update()
originals = {obj.name: tuple(obj.data.color_attributes['SourcePropLighting'].data[0].color)
             for obj in (flat, tilted)}
selected = set(bpy.context.selected_objects)
shared_mesh = flat.data
native = bake.VertexBakeJob._native_bake
targets = []


def observed_native(job, obj):
    for face in obj.data.polygons:
        loops = [obj.data.loops[index] for index in face.loop_indices]
        for loop, following in zip(loops, loops[1:] + loops[:1]):
            assert set(obj.data.edges[loop.edge_index].vertices) == {loop.vertex_index, following.vertex_index}
    targets.append(len(obj.data.vertices))
    return native(job, obj)


with patch.object(bake.VertexBakeJob, '_native_bake', observed_native):
    count = bake.bake_selected_vertex_lighting(bpy.context)
assert count == 2, count
assert targets == [8], targets
assert flat.data == tilted.data == shared_mesh
assert scene.render.engine == 'BLENDER_EEVEE'
assert scene.cycles.samples == 9
assert set(bpy.context.selected_objects) == selected
assert bpy.context.view_layer.objects.active == flat
flat_preview, tilted_preview = flat.active_material, tilted.active_material
assert flat_preview != tilted_preview
assert all(obj.material_slots[0].link == 'OBJECT' for obj in (flat, tilted))
responses = []
for obj in (flat, tilted):
    assert tuple(obj.data.color_attributes['SourcePropLighting'].data[0].color) == originals[obj.name]
    attr = obj.data.color_attributes[obj[lighting.BAKED_KEY]]
    assert attr and attr.domain == 'POINT' and attr.data_type == 'FLOAT_COLOR'
    assert obj.active_material.node_tree.nodes['Source baked vertex lighting'].attribute_name == attr.name
    values = [tuple(value.color) for value in attr.data]
    assert all(all(math.isfinite(c) and c >= 0 for c in color) for color in values)
    responses.append(sum(value[0] for value in values) / len(values))
assert responses[0] > 0.1, responses
assert 0.35 < responses[1] / responses[0] < 0.65, responses
assert flat[lighting.BAKED_KEY] != tilted[lighting.BAKED_KEY]


def baked_colors(obj):
    return tuple(value.color[:] for value in obj.data.color_attributes[obj[lighting.BAKED_KEY]].data)

# Cancelling after a merged batch must discard all staged data.
before_meshes = (flat.data, tilted.data)
before_colors = [baked_colors(obj) for obj in (flat, tilted)]
job = bake.VertexBakeJob(bpy.context)
assert job.step()
assert bake.is_bake_active(scene)
job.close()
assert not bake.is_bake_active(scene)
assert (flat.data, tilted.data) == before_meshes
assert all(baked_colors(obj) == expected
           for obj, expected in zip((flat, tilted), before_colors))
assert scene.render.engine == 'BLENDER_EEVEE'
assert flat.active_material == flat_preview
assert tilted.active_material == tilted_preview

# A modified prop and unrelated selected object are skipped while valid props bake.
prior = {obj.name: baked_colors(obj) for obj in (flat, tilted)}
tilted.modifiers.new('invalid topology change', 'SUBSURF')
irrelevant = bpy.data.objects.new('unrelated selected object', None)
scene.collection.objects.link(irrelevant)
irrelevant.select_set(True)
previous_job = flat['sbsp_prop_bake_job_id']
assert bake.bake_selected_vertex_lighting(bpy.context) == 1
assert flat['sbsp_prop_bake_job_id'] != previous_job
assert baked_colors(tilted) == prior[tilted.name]
assert scene.render.engine == 'BLENDER_EEVEE'
assert set(bpy.context.selected_objects) == selected | {irrelevant}
assert bpy.context.view_layer.objects.active == flat
assert tilted.active_material == tilted_preview
flat_preview = flat.active_material
prior[flat.name] = baked_colors(flat)
assert bpy.ops.sbsp.preview_prop_vertices() == {'FINISHED'}
bpy.data.objects.remove(irrelevant, do_unlink=True)
# The registered sidebar operator uses the same transactional bake path.
tilted.select_set(False)
previous_name = flat[lighting.BAKED_KEY]
duplicate = flat.copy()
duplicate.location.x = -100
scene.collection.objects.link(duplicate)
duplicate.select_set(False)
assert bpy.ops.sbsp.bake_prop_vertices() == {'FINISHED'}
assert flat.data == tilted.data == duplicate.data == shared_mesh
assert flat[lighting.BAKED_KEY] != previous_name == duplicate[lighting.BAKED_KEY]
assert baked_colors(duplicate) == prior[flat.name]
assert baked_colors(tilted) == prior[tilted.name]
props.set_prop_preview(flat, 'BAKED')
assert flat.active_material[vertexlit.BAKED_PROPERTY]

# Legacy imports can already have more linked users than today's draw budget.
# An overflow bake must keep the other users' geometry and bindings intact.
used = sum(attr.name.startswith(bake.BAKED_ATTRIBUTE) for attr in shared_mesh.color_attributes)
for _ in range(lighting.PREVIEW_LAYER_BUDGET - used):
    shared_mesh.color_attributes.new(name=bake.BAKED_ATTRIBUTE + '_legacy', type='FLOAT_COLOR', domain='POINT')
flat_before = baked_colors(flat)
overflow = flat.copy()
overflow.location.x = -200
scene.collection.objects.link(overflow)
flat.select_set(False)
overflow.select_set(True)
bpy.context.view_layer.objects.active = overflow
assert bake.bake_selected_vertex_lighting(bpy.context) == 1
assert overflow.data != shared_mesh and flat.data == tilted.data == shared_mesh
assert baked_colors(flat) == flat_before
assert overflow.active_material.node_tree.nodes['Source baked vertex lighting'].attribute_name == overflow[lighting.BAKED_KEY]
print('SOURCE_BSP_VERTEX_LIGHT_BAKE_OK', responses)
bake_panels.unregister()

