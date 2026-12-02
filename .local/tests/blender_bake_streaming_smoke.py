"""Bound image lifetimes across multiple atlas pages, retries and aborted jobs."""
import importlib.util
import json
from pathlib import Path
import sys
from unittest.mock import patch

import bpy

ROOT = Path(__file__).resolve().parents[2] / 'addon'
spec = importlib.util.spec_from_file_location('sbsp_streaming', ROOT / '__init__.py',
                                             submodule_search_locations=[str(ROOT)])
addon = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = addon
spec.loader.exec_module(addon)
addon.register()
from sbsp_streaming.lightmaps import lightmap_atlas as atlas
from sbsp_streaming.baking import lightmap_bake as bake
from sbsp_streaming.lightmaps.lightmap_data import LightmapGroup

bpy.ops.wm.read_factory_settings(use_empty=True)
scene = bpy.context.scene
scene.sbsp_bake_denoise = False
scene.sbsp_bake_samples = 1
scene.sbsp_bake_bounces = 1
scene.sbsp_bake_transport = 'NEUTRAL'
scene['sbsp_import_id'] = 'streaming-fixture'
context = dict(import_id='streaming-fixture', source_sha256='streaming-fixture',
               source_path='streaming-fixture.bsp', lighting_mode='LDR')
objects, entries = [], []
lighting = bytearray(4)
for index in range(6):
    bumped = index % 2 == 0
    group = LightmapGroup(len(lighting), 8, 8, (0,), 4 if bumped else 1, (index,))
    lighting.extend(bytes((64, 32, 16, 0)) * 64 * group.block_count)
    metadata = dict(context, schema=1, face_index=index, lightofs=group.lightofs,
                    width=8, height=8, style_slot=0, style_id=0, style_count=1,
                    role='base', kind='original', units='rgbexp32_normalized_255',
                    flip_v=False, bump_lit=bumped, normal=(0, 0, 1),
                    tex_u=(1, 0, 0), tex_v=(0, 1, 0))
    entries.append((group, metadata))
    mesh = bpy.data.meshes.new(f'Stream receiver {index}')
    mesh.from_pydata([(index*3, 0, 0), (index*3+1, 0, 0),
                      (index*3+1, 1, 0), (index*3, 1, 0)], [], [(0, 1, 2, 3)])
    mesh.uv_layers.new(name='material')
    uv = mesh.uv_layers.new(name='lightmap_atlas')
    # The final face misses pixel centers and needs individual higher-resolution
    # scratch images after the shared native bake.
    extent = .01 if index == 5 else 1
    uv.data.foreach_set('uv', [0, 0, extent, 0, extent, extent, 0, extent])
    obj = bpy.data.objects.new(mesh.name, mesh)
    for key, value in metadata.items():
        obj['sbsp_' + key] = value
    scene.collection.objects.link(obj)
    obj.select_set(True)
    objects.append(obj)
atlas.create_atlases(entries, lighting, {}, context, page_size=32)
# A non-default visibility mask must stay on its original receiver in a
# mixed pass while neighboring compatible brushes use the merged mesh.
objects[1].visible_camera = False
bpy.context.view_layer.objects.active = objects[0]
light = bpy.data.lights.new('Streaming sun', 'SUN')
scene.collection.objects.link(bpy.data.objects.new(light.name, light))


def assert_clean(job=None):
    cached = list(job.atlas_cache.values()) if job else []
    images = {entry['image'] for entry in cached}
    materials = {mat for entry in cached for mat in entry['materials'].values()}
    if job:
        for pool in job.receiver_pool.entries.values():
            for mat, target, _ in pool:
                assert target.image is None
                materials.add(mat)
    meshes = {mesh for entry in cached for mesh in entry['meshes'].values()}
    assert all(i in images for i in bpy.data.images if i.name.startswith('Source LM temporary'))
    assert all(m in materials for m in bpy.data.materials if m.name.startswith('Source LM temporary receiver'))
    assert not any(o.name.startswith('Source LM temporary') for o in bpy.data.objects)
    assert all(m in meshes for m in bpy.data.meshes if m.name.startswith('Source LM temporary'))
    assert all(not obj.hide_render for obj in objects)
    assert not any(layer.name.startswith('SourceBakeUV_') for obj in objects for layer in obj.data.uv_layers)
    assert not any(attr.name.startswith('SourceBakeNormal_') for obj in objects for attr in obj.data.attributes)


planner = bake.plan_bake_batches


def new_job():
    # Small fixture pages exercise streaming without a map-sized native bake.
    def small_plan(entries, directional, page_size, **kwargs):
        return planner(entries, directional, page_size=32, **kwargs)
    with patch.object(bake, 'plan_bake_batches', small_plan):
        return bake.BakeJob(bpy.context, directional=True)


image_count = len(bpy.data.images)
job = new_job()
assert len(bpy.data.images) == image_count and not job.images and not job.page_images
assert len(job.batches) == 8
native = job._native_bake
observations = []


def observed_native(records, uv_layer='lightmap_atlas'):
    current_page = job.batches[job.batch_index][0]
    # Finalized earlier pages can remain, but all active targets belong to the
    # current queue and no per-face persistent result image is ever allocated.
    assert all(r['properties']['sbsp_bake_page'] == current_page for r in records)
    assert not any(i.get('sbsp_job_id') == job.job_id and i.get('sbsp_kind') == 'baked'
                   for i in bpy.data.images)
    if job.batch_index == 0:
        assert len(bpy.data.images) == image_count + 2  # One result page, one shared scratch atlas.
        assert len(records) == 2 and records[1]['obj'] == objects[1]
        assert len(records[0]['obj'].data.polygons) == len(job.batches[0][1]) - 1
    observations.append((current_page, records[0]['role'], len(records)))
    return native(records, uv_layer)


try:
    with patch.object(job, '_native_bake', observed_native):
        while job.step():
            assert_clean(job)
            assert len(bpy.data.images) == image_count + job.batch_index + len(job.atlas_cache)
            assert len(job.page_images) == job.batch_index
            assert all(i.packed_file and i.get('sbsp_job_state') == 'pending' for i in job.page_images)
            assert all(i.get('sbsp_job_state') == 'pending' for i in job.images)
            if job.batch_index <= 4:
                assert all(i['sbsp_bake_page'] == 'packed:0' for i in job.page_images)
        results = job.finish()
finally:
    job.close()
assert len(results) == 15 and len(job.page_images) == 8
assert len(bpy.data.images) == image_count + 8
assert all(i['sbsp_job_state'] == 'complete' and i['sbsp_bake_calls'] == job.bake_calls for i in results)
assert all(tuple(i.size) == (8, 8) and all(a == 1 for a in i.pixels[3::4]) for i in results)
assert next(i for i in results if i['sbsp_face_index'] == 5)['sbsp_bake_raster_scale'] >= 16
assert len(list(atlas.baked_images(job_id=job.job_id))) == 15
assert set(bpy.context.selected_objects) == set(objects)

# Cancelling after an entire earlier page is finalized must discard that page,
# its remaining pending results, and every scratch resource.
last_job, last_manifest = scene['sbsp_job_id'], scene['sbsp_job_manifest']
completed_count = len(bpy.data.images)
for failure in ('cancel', 'native', 'finalize'):
    pending = new_job()
    try:
        for _ in range(4):
            assert pending.step()
        assert len(pending.page_images) == 4
        if failure != 'cancel':
            method = '_native_bake' if failure == 'native' else '_finish_page_outputs'
            with patch.object(pending, method, side_effect=RuntimeError('injected streaming failure')):
                try:
                    pending.step()
                except RuntimeError as error:
                    assert 'injected streaming failure' in str(error)
                else:
                    raise AssertionError('Expected injected failure')
            assert_clean()
    finally:
        pending.close()
    assert_clean()
    assert len(bpy.data.images) == completed_count
    assert scene['sbsp_job_id'] == last_job and scene['sbsp_job_manifest'] == last_manifest
    assert not bake.is_bake_active(scene)
    assert not any(m.name.startswith('Source LM temporary') for m in bpy.data.materials)
    assert set(bpy.context.selected_objects) == set(objects)

print('SOURCE_BSP_BAKE_STREAMING_OK', json.dumps(dict(blender=bpy.app.version_string,
    tiles=len(results), pages=len(job.page_images), native_calls=job.bake_calls, queues=observations)))
addon.unregister()
