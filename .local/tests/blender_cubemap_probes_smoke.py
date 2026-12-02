"""Check compiled Source cubemaps become usable Eevee reflection probes."""
import importlib.util
from pathlib import Path
import struct
import sys
import tempfile
from types import SimpleNamespace

import bpy

from sys import path as _sys_path
from pathlib import Path as _Path
_sys_path.insert(0, str(_Path(__file__).resolve().parent))
from _support import game_path
from mathutils import Vector

ROOT = Path(__file__).resolve().parents[2] / 'addon'
tempfile.tempdir = str(ROOT)
spec = importlib.util.spec_from_file_location('sbsp_probe_test', ROOT / '__init__.py',
                                             submodule_search_locations=[str(ROOT)])
addon = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = addon
spec.loader.exec_module(addon)
addon.register()
bpy.ops.wm.read_factory_settings(use_empty=True)
scene = bpy.context.scene
scene.render.engine = 'BLENDER_EEVEE'
install = game_path('PORTAL2_INSTALL')
mount = addon.assets.game_mount.GameMount(install)
document = addon.bsp.bsp_lightmap_io.parse_document(
    mount.find('maps/sp_a2_triple_laser.bsp').data, 'sp_a2_triple_laser.bsp')
samples = addon.lighting.light_data.parse_cubemap_samples(document.lump_bytes(42))
assert len(samples) == 5
meta = {'import_id': 'probe-test', 'source_path': 'sp_a2_triple_laser.bsp'}
summary = addon.lighting.light_import.import_source_lights(
    bpy.context, document, meta, parsed=([], []), game_path=install, mount=mount)
probes = summary['reflection_probes']
assert len(probes) == len(samples)
for obj, sample in zip(probes, samples):
    assert obj.type == 'LIGHT_PROBE' and obj.data.type == 'SPHERE'
    assert summary['eevee_collection'] in obj.users_collection
    assert summary['cycles_collection'] not in obj.users_collection
    assert tuple(obj.location) == sample.origin
    assert obj['sbsp_cubemap_index'] == sample.index
    assert obj['sbsp_cubemap_size'] == sample.size
    assert obj.data.influence_distance == 1024
    assert obj.data.clip_start == 1 and obj.data.clip_end == 16384

layer = addon.lighting.light_import._layer_collection(bpy.context.view_layer.layer_collection,
                                             summary['eevee_collection'])
assert not layer.exclude
addon.lighting.light_import.set_light_collection_defaults(scene, summary['cycles_collection'],
                                                 summary['eevee_collection'], 'CYCLES')
assert layer.exclude
addon.lighting.light_import.set_light_collection_defaults(scene, summary['cycles_collection'],
                                                 summary['eevee_collection'], 'BLENDER_EEVEE')
assert not layer.exclude

root = addon.bsp.scene_setup.parent_import_to_meter_root(bpy.context, meta)
bpy.context.view_layer.update()
probe = probes[0]
assert probe.parent == root
assert (probe.matrix_world.translation - Vector(samples[0].origin) * .0254).length < 1e-4
assert abs(probe.data.clip_start - .0254) < 1e-6
assert abs(probe.data.clip_end - 16384 * .0254) < 1e-3
assert abs(probe.data.influence_distance * probe.matrix_world.to_scale().x - 1024 * .0254) < 1e-4
root.scale = (.05,) * 3
bpy.context.view_layer.update()
assert abs(probe.data.clip_start - .05) < 1e-6
assert abs(probe.data.clip_end - 819.2) < 1e-3

# If a BSP has no compiled cubemap table, retained entities still provide
# locations; they must not be added when the compiled table already exists.
entity_blob = b'{"classname" "env_cubemap" "origin" "4 -5 6" "cubemapsize" "6"}'
fallback = SimpleNamespace(path='entity-cube.bsp', lump_bytes=lambda index: entity_blob if index == 0 else b'')
fallback_summary = addon.lighting.light_import.import_source_lights(
    bpy.context, fallback, {'import_id': 'fallback', 'source_path': 'entity-cube.bsp'}, parsed=([], []))
assert len(fallback_summary['reflection_probes']) == 1
fallback_probe = fallback_summary['reflection_probes'][0]
assert tuple(fallback_probe.location) == (4, -5, 6)
assert fallback_probe['sbsp_cubemap_source'] == 'entity'
compiled_blob = struct.pack('<3iB3x', 4, -5, 6, 6)
both = SimpleNamespace(path='compiled-cube.bsp', lump_bytes=lambda index:
                       entity_blob if index == 0 else compiled_blob if index == 42 else b'')
both_summary = addon.lighting.light_import.import_source_lights(
    bpy.context, both, {'import_id': 'both', 'source_path': 'compiled-cube.bsp'}, parsed=([], []))
assert len(both_summary['reflection_probes']) == 1
assert both_summary['reflection_probes'][0]['sbsp_cubemap_source'] == 'compiled'

print('SOURCE_BSP_CUBEMAP_PROBES_OK', len(probes), flush=True)
addon.unregister()
