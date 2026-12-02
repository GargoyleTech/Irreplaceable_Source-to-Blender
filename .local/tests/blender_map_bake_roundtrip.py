"""Bake every supported brush in a real map and verify the exported BSP copy.

Run background Blender with -- <source.bsp> <output directory> [game folder].
Uses one CPU sample to validate the pipeline, not a final-quality lighting bake.
Game files are read only. Outputs and a JSON report go to the chosen directory.
"""
import hashlib
import importlib.util
import json
from pathlib import Path
import sys
import time

import bpy

ROOT = Path(__file__).resolve().parents[2] / 'addon'
arguments = sys.argv[sys.argv.index('--') + 1:]
source, directory = Path(arguments[0]).resolve(), Path(arguments[1]).resolve()
directory.mkdir(parents=True, exist_ok=True)
game = arguments[2] if len(arguments) > 2 else None
spec = importlib.util.spec_from_file_location('sbsp_map_roundtrip', ROOT / '__init__.py',
                                             submodule_search_locations=[str(ROOT)])
addon = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = addon
spec.loader.exec_module(addon)
addon.register()
from sbsp_map_roundtrip.baking import lightmap_bake as bake
from sbsp_map_roundtrip.lightmaps import lightmap_export as export
from sbsp_map_roundtrip.bsp import bsp_lightmap_io as storage
from sbsp_map_roundtrip.lightmaps import lightmap_data as data

bpy.ops.wm.read_factory_settings(use_empty=True)
before = hashlib.sha256(source.read_bytes()).hexdigest()
started = time.perf_counter()
assert bpy.ops.import_scene.tf2_bsp_faces_lightmaps(
    filepath=str(source), auto_load_textures=bool(game), load_static_props=bool(game),
    tf_materials_dir=game or '', import_2d_skybox=bool(game)) == {'FINISHED'}
scene = bpy.context.scene
scene.sbsp_bake_samples = 1
scene.sbsp_bake_bounces = 2
import_id = scene['sbsp_import_id']
doc = storage.read_document(source, scene['sbsp_lighting_mode'])
targets, skipped = bake.map_brush_receivers(bpy.context)
print('MAP_BAKE_PLAN', len(targets), skipped, flush=True)
import_seconds = time.perf_counter() - started
job = bake.BakeJob(bpy.context, directional=True, scope='IMPORT')
try:
    while job.step():
        print('MAP_BAKE_PROGRESS', job.index, len(job.steps),
              'queues', job.batch_index, len(job.batches), 'native_calls', job.bake_calls, flush=True)
    images = job.finish()
except Exception:
    obj, original, role = job.steps[job.index]
    print('MAP_BAKE_FAILED_RECEIVER', obj.name, list(original.size), role,
          [tuple(v.co) for v in obj.data.vertices],
          [tuple(v.uv) for v in obj.data.uv_layers['lightmap_atlas'].data], flush=True)
    raise
finally:
    job.close()
bake_seconds = time.perf_counter() - started - import_seconds
assert len(images) == sum(4 if obj.get('sbsp_bump_lit') else 1 for obj in targets)
assert all(alpha == 1 for image in images for alpha in image.pixels[3::4])
assert export.collect_replacements(doc, import_id, 'ORIGINAL')[0] == {}
replacements, count = export.collect_replacements(doc, import_id, 'BAKED', 'RAW_RNM', scene['sbsp_job_id'])
expected = data.patch_lightmap_blocks(doc.lighting, doc.layout, replacements)
output = directory / f'{source.stem}_cycles.bsp'
result = export.write_lightmaps_to_bsp_copy(source, import_id=import_id,
    lighting_mode=doc.mode, image_source='BAKED', replacement_mode='RAW_RNM',
    job_id=scene['sbsp_job_id'], output_path=output)
checked = storage.read_document(output, doc.mode)
assert checked.lighting == expected
for index in range(64):
    if index != doc.lighting_lump_index:
        assert checked.lump_bytes(index) == doc.lump_bytes(index)
assert hashlib.sha256(source.read_bytes()).hexdigest() == before
blend = directory / f'{source.stem}_cycles.blend'
bpy.ops.wm.save_as_mainfile(filepath=str(blend))
bpy.ops.wm.open_mainfile(filepath=str(blend))
scene = bpy.context.scene
assert export.collect_replacements(doc, import_id, 'BAKED', 'RAW_RNM', bpy.context.scene['sbsp_job_id'])[0] == replacements
report = dict(blender=bpy.app.version_string, blender_hash=bpy.app.build_hash.decode(),
              source=str(source), source_sha256=before, lighting_mode=doc.mode,
              brushes=len(targets), bumped_brushes=sum(bool(o.get('sbsp_bump_lit')) for o in bake.map_brush_receivers(bpy.context)[0]),
              images=count, changed_blocks=result[1], preserved=skipped,
              filled_luxels=sum(i.get('sbsp_filled_luxels', 0) for i in images),
              batches=scene.get('sbsp_bake_batches'), native_bake_calls=scene.get('sbsp_bake_calls'),
              transport=scene.sbsp_bake_transport,
              samples=1, bounces=2, import_seconds=import_seconds, bake_seconds=bake_seconds,
              bsp=str(output), blend=str(blend))
(directory / f'{source.stem}_report.json').write_text(json.dumps(report, indent=2), encoding='utf-8')
print('SOURCE_BSP_MAP_BAKE_ROUNDTRIP_OK', json.dumps(report), flush=True)
addon.unregister()
