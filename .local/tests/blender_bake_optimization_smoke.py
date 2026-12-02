"""Small real bakes for merged groups, thin charts and RNM resource reuse."""
import importlib
import json
import math
from pathlib import Path
import sys
import types
from unittest.mock import patch

import bpy
from mathutils import Vector
import numpy as np

ROOT = Path(__file__).resolve().parents[2] / 'addon'
package = types.ModuleType('sbsp_optimization'); package.__path__ = [str(ROOT)]
sys.modules[package.__name__] = package
bake = importlib.import_module(package.__name__ + '.baking.lightmap_bake')
atlas = importlib.import_module(package.__name__ + '.lightmaps.lightmap_atlas')
data = importlib.import_module(package.__name__ + '.lightmaps.lightmap_data')
bpy.ops.wm.read_factory_settings(use_empty=True)
bake_panels = importlib.import_module(package.__name__ + '.ui.bake_panels')
bake_panels.register()
scene = bpy.context.scene
assert scene.sbsp_bake_denoise
scene.sbsp_bake_denoise = False  # Compare raw samples to the analytic cosine response.
scene.sbsp_bake_samples = 1
scene.sbsp_bake_bounces = 1
scene.sbsp_bake_transport = 'NEUTRAL'
context = dict(import_id='optimization', source_sha256='optimization',
               source_path='optimization.bsp', lighting_mode='LDR')
objects, entries, lighting = [], [], bytearray(4)
for index in range(8):
    group = data.LightmapGroup(len(lighting), 8, 8, (0,), 4, (index,))
    lighting.extend(bytes((64, 32, 16, 0)) * 64 * 4)
    metadata = dict(context, schema=1, face_index=index, lightofs=group.lightofs,
                    width=8, height=8, style_slot=0, style_id=0, style_count=1,
                    role='base', kind='original', units='rgbexp32_normalized_255',
                    flip_v=False, bump_lit=True, normal=(0, 0, 1),
                    tex_u=(1, 0, 0), tex_v=(0, 1, 0))
    entries.append((group, metadata))
    mesh = bpy.data.meshes.new(f'Receiver {index}')
    x = index * 3
    mesh.from_pydata([(x, 0, 0), (x+1, 0, 0), (x+1, 1, 0), (x, 1, 0)], [], [(0, 1, 2, 3)])
    mesh.uv_layers.new(name='material')
    uv = mesh.uv_layers.new(name='lightmap_atlas')
    extent = .01 if index in (2, 6) else 1
    uv.data.foreach_set('uv', [0, 0, extent, 0, extent, extent, 0, extent])
    obj = bpy.data.objects.new(mesh.name, mesh)
    obj.location.y = 8 if index >= 4 else 0
    for key, value in metadata.items():
        obj['sbsp_' + key] = value
    scene.collection.objects.link(obj)
    obj.select_set(True)
    objects.append(obj)
objects[-1].visible_camera = False
atlas.create_atlases(entries, lighting, {}, context, page_size=32)
bpy.context.view_layer.objects.active = objects[0]
sun = bpy.data.lights.new('Sun', 'SUN'); sun.angle = 0; sun.energy = 1
light = bpy.data.objects.new('Sun', sun)
scene.collection.objects.link(light)
direction = Vector((.8, 0, .6))
light.rotation_euler = direction.to_track_quat('Z', 'Y').to_euler()

job = bake.BakeJob(bpy.context, directional=True)
assert len(job.batches) == 4  # Two original atlas pages share one bake batch.
native = job._native_bake
observations, reused = [], []


def observed(records, uv_layer='lightmap_atlas'):
    assert len(records) == 3, [(r['obj'].name, len(r['obj'].data.polygons)) for r in records]
    assert sorted(len(r['obj'].data.polygons) for r in records) == [1, 3, 4]
    observations.append((records[0]['role'], len(records)))
    if records[0]['role'] != 'base':
        reused.append(tuple((r['obj'].data.as_pointer(), r['image'].as_pointer(),
                             r['obj'].active_material.as_pointer()) for r in records))
    return native(records, uv_layer)


try:
    with patch.object(job, '_native_bake', observed):
        while job.step():
            assert all(not obj.hide_render for obj in objects)
        results = job.finish()
finally:
    job.close()
assert reused[0] == reused[1] == reused[2], reused
assert job.bake_calls == 4 and job.receiver_bakes == 12
normals = {'base': Vector((0, 0, 1))}
normals.update(zip(bake.ROLES[1:], (Vector(value) for value in data.RNM_BASIS)))
for result in results:
    expected = max(0, normals[result['sbsp_role']].dot(direction)) / math.pi
    pixels = np.asarray(result.pixels).reshape(-1, 4)
    assert np.max(np.abs(pixels[:, :3] - expected)) < 1e-5, (result.name, expected, pixels[:, :3].mean())
    assert np.all(pixels[:, 3] == 1)
    if result['sbsp_face_index'] in (2, 6):
        assert result['sbsp_bake_raster_scale'] == 16

# A missed coverage hint must still recover using native coverage alpha.
with patch.object(bake, 'suggested_raster_scale', return_value=1):
    fallback = bake.run_bake(bpy.context)
assert scene['sbsp_bake_calls'] == 3  # 1x, 4x, 16x, with both thin faces batched.
assert all(i['sbsp_bake_raster_scale'] == 16 for i in fallback if i['sbsp_face_index'] in (2, 6))

# Cancel while the RNM resources are deliberately retained between steps.
count = len(bpy.data.images)
pending = bake.BakeJob(bpy.context, directional=True)
try:
    pending.step()
    pending.step()
    assert pending.atlas_cache
finally:
    pending.close()
assert len(bpy.data.images) == count
assert set(bpy.context.selected_objects) == set(objects)
assert all(not obj.hide_render for obj in objects)
for collection in (bpy.data.images, bpy.data.materials, bpy.data.meshes, bpy.data.objects):
    assert not any(item.name.startswith('Source LM temporary') for item in collection)
assert all(not any(layer.name.startswith('SourceBake') for layer in obj.data.uv_layers) for obj in objects)

# Exercise the denoised individual path and verify that every RNM pass
# rebinds the same graph to a different output image.
scene.property_unset('sbsp_bake_denoise')
scene.sbsp_bake_samples = 32
scene.cycles.use_denoising = False
bpy.context.view_layer.cycles.use_denoising = False
for obj in objects[1:]:
    obj.select_set(False)
individual = bake.BakeJob(bpy.context, directional=True, batch=False)
native = individual._native_bake
rnms = []


def observed_individual(records, uv_layer='lightmap_atlas'):
    record = records[0]
    material = record['obj'].active_material
    assert material.node_tree.nodes.active.image == record['image']
    if record['role'] != 'base':
        normal = next(node for node in material.node_tree.nodes if node.bl_idname == 'ShaderNodeCombineXYZ')
        np.testing.assert_allclose([socket.default_value for socket in normal.inputs],
                                   normals[record['role']], atol=1e-6)
        rnms.append((material.as_pointer(), record['image'].name))
    return native(records, uv_layer)


try:
    assert scene.cycles.use_denoising and bpy.context.view_layer.cycles.use_denoising
    with patch.object(individual, '_native_bake', observed_individual):
        while individual.step():
            pass
    denoised = individual.finish()
finally:
    individual.close()
assert len(rnms) == 3 and len({material for material, _ in rnms}) == 1
assert len({image for _, image in rnms}) == 3
assert not scene.cycles.use_denoising and not bpy.context.view_layer.cycles.use_denoising
assert all(image['sbsp_bake_denoised'] and tuple(image.size) == (8, 8) for image in denoised)
assert all(all(alpha == 1 for alpha in image.pixels[:][3::4]) for image in denoised)
assert not any(mat.name.startswith('Source LM temporary') for mat in bpy.data.materials)

print('SOURCE_BSP_BAKE_OPTIMIZATION_OK', json.dumps(dict(
    calls=observations, receiver_bakes=job.receiver_bakes, timings=dict(job.timings))))
bake_panels.unregister()
