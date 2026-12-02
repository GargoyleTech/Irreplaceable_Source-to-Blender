"""Native MDL + real BSP VHV integration, exact color bytes and scene switching.

Blender --background --factory-startup --python-exit-code 1 --python this_file.py
  -- <optional game/tf directory> <optional artifact directory>
"""
import hashlib
from collections import Counter
import importlib.util
import io
import json
import os
from pathlib import Path
import sys
import zipfile

import bpy

from sys import path as _sys_path
from pathlib import Path as _Path
_sys_path.insert(0, str(_Path(__file__).resolve().parent))
from _support import game_path
import numpy as np

ROOT = Path(os.environ.get('SBSP_ADDON_ROOT', Path(__file__).resolve().parents[2] / 'addon'))
sys.path.insert(0, str(ROOT.parent))
arguments = sys.argv[sys.argv.index('--') + 1:] if '--' in sys.argv else []
game = Path(arguments[0] if arguments else game_path('SFM_TF'))
artifacts = Path(arguments[1]) if len(arguments) > 1 else None
spec = importlib.util.spec_from_file_location('source_bsp_props_test', ROOT / '__init__.py', submodule_search_locations=[str(ROOT)])
addon = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = addon
spec.loader.exec_module(addon)
addon.register()
from source_bsp_props_test.models import prop_import
from source_bsp_props_test.models import prop_data
from source_bsp_props_test.bsp import bsp_lightmap_io
from source_bsp_props_test.lightmaps import lightmap_preview
from source_bsp_props_test.baking import lightmap_bake

bpy.ops.wm.read_factory_settings(use_empty=True)
context = bpy.context
map_path = game / 'maps' / 'arena_watchtower.bsp'
digest = hashlib.sha256(map_path.read_bytes()).hexdigest()
assert bpy.ops.import_scene.tf2_bsp_faces_lightmaps(
    filepath=str(map_path), tf_materials_dir=str(game), load_lightmap_images=False,
    import_lights=False, load_static_props=True, load_prop_vertex_lighting=True) == {'FINISHED'}
props = [obj for obj in context.scene.objects if 'sbsp_prop_index' in obj]
assert len(props) == 107, len(props)
assert all(obj['sbsp_prop_lighting_status'] == 'MATCHED' for obj in props)
assert all(obj.data.color_attributes[obj[prop_import.LIGHTING_KEY]].domain == 'POINT' for obj in props)

doc = bsp_lightmap_io.read_document(map_path)
records = prop_data.static_props(doc)
with zipfile.ZipFile(io.BytesIO(doc.lump_bytes(40))) as archive:
    for obj in props:
        raw = archive.read(obj['sbsp_prop_lighting'])
        light = prop_data.parse_vhv(raw)
        # Watchtower's fixture models have one active model per bodypart;
        # all meshes are checked independently in the adapter. The first one
        # can also be independently compared to its first LOD0 hardware chunk.
        if len([mesh for mesh in light.meshes if mesh.lod == 0]) == 1:
            expected = np.frombuffer(next(mesh.bgra for mesh in light.meshes if mesh.lod == 0), np.uint8).reshape(-1, 4)[:, [2, 1, 0, 3]]
            raw_attr = obj.data.color_attributes[obj[prop_import.RAW_KEY]]
            values = np.empty(len(raw_attr.data) * 4, np.float32)
            raw_attr.data.foreach_get('color_srgb', values)
            assert np.array_equal(np.rint(values.reshape(-1, 4) * 255).astype(np.uint8), expected), obj.name
            display = np.empty(len(raw_attr.data) * 4, np.float32)
            obj.data.color_attributes[obj[prop_import.LIGHTING_KEY]].data.foreach_get('color', display)
            expected_linear = expected.astype(np.float32) / 255.0
            expected_linear[:, :3] = (2 * expected_linear[:, :3]) ** 2.2
            np.testing.assert_allclose(display.reshape(-1, 4), expected_linear, rtol=2e-6, err_msg=obj.name)
        record = records[obj['sbsp_prop_index']]
        assert all(abs(a-b) < 1e-4 for a, b in zip(obj.matrix_world.translation, record.origin))

# Repeated models share geometry while each instance binds its own VHV colors.
assert len({obj.data for obj in props}) < len(props)
assert max(Counter(obj.data for obj in props).values()) * 2 <= prop_import.PREVIEW_LAYER_BUDGET
assert len({(obj.data, obj[prop_import.LIGHTING_KEY]) for obj in props}) == len(props)
assert all(slot.link == 'OBJECT' for obj in props for slot in obj.material_slots)
materials = {slot.material for obj in props for slot in obj.material_slots}
for mode in ('GAME', 'BLENDER', 'GAME'):
    context.scene.sbsp_lighting_preview = mode
    for obj in props:
        for slot in obj.material_slots:
            material = slot.material
            assert material[lightmap_preview.LIGHTING_PROPERTY] == (mode == 'GAME')
            assert material.node_tree.nodes['Source prop vertex lighting'].attribute_name == obj[prop_import.LIGHTING_KEY]
        assert obj.data.color_attributes.get(obj[prop_import.RAW_KEY])
assert any(material.get('sbsp_base_image') for material in materials)
assert all(image.packed_file for image in bpy.data.images if image.get('sbsp_texture_role'))

for obj in context.selected_objects:
    obj.select_set(False)
props[0].select_set(True)
context.view_layer.objects.active = props[0]
try:
    lightmap_bake.eligible_receivers(context)
except ValueError as error:
    assert 'occluder' in str(error).lower(), error
else:
    raise AssertionError('A prop cannot be exported as a brush lightmap receiver')
assert hashlib.sha256(map_path.read_bytes()).hexdigest() == digest
report = dict(map='arena_watchtower.bsp', props=len(props), vertex_lit=len(props),
              vertices=sum(len(obj.data.vertices) for obj in props), blender=bpy.app.version_string)
if artifacts:
    artifacts.mkdir(parents=True, exist_ok=True)
    name = props[0].name
    before = list(props[0].data.color_attributes[props[0][prop_import.LIGHTING_KEY]].data[0].color)
    blend = artifacts / 'source-props-validation.blend'
    bpy.ops.wm.save_as_mainfile(filepath=str(blend))
    bpy.ops.wm.open_mainfile(filepath=str(blend))
    reloaded = bpy.data.objects[name]
    assert list(reloaded.data.color_attributes[reloaded[prop_import.LIGHTING_KEY]].data[0].color) == before
    assert reloaded['sbsp_prop_lighting_status'] == 'MATCHED'
    (artifacts / 'source-props-report.json').write_text(json.dumps(report, indent=2))

# Itemtest has installed MDL revisions different from its baked VHV checksums.
# Matching group sizes cannot establish vertex identities. Disable saved
# colors until SFM's runtime-lighting fallback is implemented.
bpy.ops.wm.read_factory_settings(use_empty=True)
doc = bsp_lightmap_io.read_document(game / 'maps' / 'itemtest.bsp')
summary = prop_import.import_static_props(
    context, doc, dict(import_id='mismatch-test', source_sha256=doc.source_sha256,
                       source_path=doc.path, lighting_mode=doc.mode), str(game), load_textures=False)
assert summary['imported'] == 140
assert summary['vertex_lit'] == 0
props = [obj for obj in context.scene.objects if 'sbsp_prop_index' in obj]
mismatched = [obj for obj in props if not obj['sbsp_prop_flags'] & 0x40]
disabled = [obj for obj in props if obj['sbsp_prop_flags'] & 0x40]
assert len(mismatched) == 138 and len(disabled) == 2
assert all(obj['sbsp_prop_lighting_status'] == 'CHECKSUM_MISMATCH' for obj in mismatched)
assert all(obj['sbsp_prop_lighting_status'] == 'FLAG_DISABLED' for obj in disabled)
assert all(not obj.data.color_attributes.get(prop_import.LIGHTING_ATTRIBUTE) for obj in props)
assert all(not obj.data.color_attributes.get(prop_import.RAW_ATTRIBUTE) for obj in props)
assert all(not obj['sbsp_prop_lighting'] and not obj['sbsp_prop_lighting_attribute'] for obj in props)
with prop_data.pak_lighting(doc) as archive:
    prefix = 'sp_hdr_' if doc.mode == 'HDR' else 'sp_'
    assert all(prop_data.parse_vhv(archive.read(f"{prefix}{obj['sbsp_prop_index']}.vhv")).checksum !=
               int(obj['sbsp_prop_model_checksum'], 16) for obj in mismatched)
assert len([warning for warning in summary['warnings'] if 'VHV checksum' in warning]) == 138
for mode in ('GAME', 'BLENDER', 'GAME'):
    context.scene.sbsp_lighting_preview = mode
    assert all(not slot.material.get('sbsp_use_game_lightmaps')
               for obj in props for slot in obj.material_slots)
print('SOURCE_BSP_PROPS_OK', json.dumps(report))
addon.unregister()
