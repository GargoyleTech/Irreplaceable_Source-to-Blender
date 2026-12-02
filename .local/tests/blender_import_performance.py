"""Measure a real import, including the final scene update.

Run in background Blender with -- <BSP path> <report.json> [game folder].
Optional SBSP_PROFILE=1 writes a cProfile report alongside the JSON report.
Game assets are read only. Geometry/UV/image fingerprints allow before/after
comparison without relying on datablock names or timings alone.
"""
import cProfile
import argparse
import functools
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import pstats
import struct
import sys
import time

import bpy

ROOT = Path(os.environ.get('SBSP_ADDON_ROOT', Path(__file__).resolve().parents[2] / 'addon'))
sys.path.insert(0, str(ROOT.parent))
parser = argparse.ArgumentParser()
parser.add_argument('bsp', type=Path)
parser.add_argument('report', type=Path)
parser.add_argument('game', nargs='?')
parser.add_argument('--no-lightmaps', action='store_true')
parser.add_argument('--individual-lightmaps', action='store_true')
args = parser.parse_args(sys.argv[sys.argv.index('--') + 1:])
path, report_path = args.bsp, args.report
spec = importlib.util.spec_from_file_location('sbsp_performance', ROOT / '__init__.py',
                                             submodule_search_locations=[str(ROOT)])
addon = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = addon
spec.loader.exec_module(addon)
addon.register()
bpy.ops.wm.read_factory_settings(use_empty=True)
timings = {}


def measured(name, function):
    @functools.wraps(function)
    def run(*args, **kwargs):
        start = time.perf_counter()
        result = function(*args, **kwargs)
        timings[name] = time.perf_counter() - start
        print('IMPORT_PHASE', name, round(timings[name], 3), flush=True)
        return result
    return run


for name in ('read_document', 'parse_faces_and_lightmaps',
             'prepare_lightmap_atlases',
             'create_face_objects_with_lightmaps', 'create_displacement_objects',
             'import_source_lights', 'parse_sky_cameras', 'assign_vmt_textures_to_objects'):
    if hasattr(addon, name):
        setattr(addon, name, measured(name, getattr(addon, name)))
options = dict(filepath=str(path), auto_load_textures=args.game is not None)
if args.game:
    options['tf_materials_dir'] = args.game
if args.no_lightmaps:
    options['load_lightmap_images'] = False
if args.individual_lightmaps:
    options['use_lightmap_atlases'] = False
# Measure map lightmap work independently of optional MDL prop loading.
if 'load_static_props' in addon.ui.bsp_operators.IMPORT_OT_tf2_bsp_faces_lightmaps.__annotations__:
    options['load_static_props'] = False
profile = cProfile.Profile() if os.environ.get('SBSP_PROFILE') else None
if profile:
    profile.enable()
start = time.perf_counter()
assert bpy.ops.import_scene.tf2_bsp_faces_lightmaps(**options) == {'FINISHED'}
bpy.context.view_layer.update()
timings['total'] = time.perf_counter() - start
if profile:
    profile.disable()
    with report_path.with_suffix('.profile.txt').open('w') as stream:
        pstats.Stats(profile, stream=stream).strip_dirs().sort_stats('cumulative').print_stats(60)

geometry, core_geometry, images = hashlib.sha256(), hashlib.sha256(), hashlib.sha256()
objects = list(bpy.context.scene.objects)
for obj in sorted(objects, key=lambda item: item.name):
    if obj.type != 'MESH':
        continue
    mesh = obj.data
    geometry.update(obj.name.encode())
    core_geometry.update(obj.name.encode())
    core_geometry.update(obj.get('vmt_name', '').encode())
    for vertex in mesh.vertices:
        geometry.update(struct.pack('<3f', *vertex.co))
        core_geometry.update(struct.pack('<3f', *vertex.co))
    for poly in mesh.polygons:
        geometry.update(struct.pack('<' + 'I' * len(poly.vertices), *poly.vertices))
        core_geometry.update(struct.pack('<' + 'I' * len(poly.vertices), *poly.vertices))
    for uv in mesh.uv_layers:
        for loop in uv.data:
            geometry.update(struct.pack('<2f', *loop.uv))
            if uv.name in ('material', 'lightmap_atlas'):
                core_geometry.update(struct.pack('<2f', *loop.uv))
    for normal in mesh.corner_normals:
        geometry.update(struct.pack('<3f', *normal.vector))
        core_geometry.update(struct.pack('<3f', *normal.vector))
    for attribute in mesh.attributes:
        if attribute.name == 'disp_blend':
            for value in attribute.data:
                geometry.update(struct.pack('<f', value.value))
                core_geometry.update(struct.pack('<f', value.value))
    for slot in obj.material_slots:
        geometry.update(slot.material.name.encode())
try:
    from sbsp_performance.lightmaps.lightmap_atlas import original_images
except ImportError:
    blocks = [image for image in bpy.data.images if image.get('sbsp_kind') == 'original']
else:
    blocks = list(original_images())
for image in sorted(blocks, key=lambda item: (item['sbsp_lightofs'], item['sbsp_style_slot'], item['sbsp_role'])):
    assert image.packed_file
    assert image['sbsp_pixel_digest'] == addon.lightmaps.lightmap_import.pixel_digest(image.pixels[:])
    images.update(str((image['sbsp_lightofs'], image['sbsp_style_slot'], image['sbsp_role'])).encode())
    images.update(image['sbsp_pixel_digest'].encode())
report = dict(map=path.name, blender=bpy.app.version_string, timings=timings,
              lightmaps_enabled=not args.no_lightmaps, textures_enabled=args.game is not None,
              lightmap_blocks=len(blocks),
              objects=len(objects), meshes=len(bpy.data.meshes), materials=len(bpy.data.materials),
              images=len(bpy.data.images), geometry_digest=geometry.hexdigest(),
              bake_geometry_digest=core_geometry.hexdigest(),
              lightmap_digest=images.hexdigest())
if args.no_lightmaps:
    assert not any(image.get('sbsp_kind') == 'original' for image in bpy.data.images)
report_path.write_text(json.dumps(report, indent=2))
print('SOURCE_BSP_PERFORMANCE_OK', json.dumps(report), flush=True)
addon.unregister()
