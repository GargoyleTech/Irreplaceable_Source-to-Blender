"""Real DeGroot Keep materials and rejection of incompatible saved colors.

Blender --background --factory-startup --python-exit-code 1 --python this_file.py
  -- <optional game/tf directory>
"""
import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile

import bpy

from sys import path as _sys_path
from pathlib import Path as _Path
_sys_path.insert(0, str(_Path(__file__).resolve().parent))
from _support import game_path


ROOT = Path(__file__).resolve().parents[2] / 'addon'
if os.environ.get('SBSP_TEST_TMP'):
    tempfile.tempdir = os.environ['SBSP_TEST_TMP']
sys.path.insert(0, str(ROOT.parent))
args = sys.argv[sys.argv.index('--') + 1:] if '--' in sys.argv else []
game = Path(args[0] if args else game_path('SFM_TF'))
spec = importlib.util.spec_from_file_location('sbsp_degrootkeep_props', ROOT / '__init__.py',
                                             submodule_search_locations=[str(ROOT)])
addon = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = addon
spec.loader.exec_module(addon)
addon.register()
bpy.ops.wm.read_factory_settings(use_empty=True)

document = addon.bsp.bsp_lightmap_io.read_document(game / 'maps' / 'cp_degrootkeep.bsp')
context = dict(import_id='degrootkeep-props', source_sha256=document.source_sha256,
               source_path=document.path, lighting_mode=document.mode)
summary = addon.models.prop_import.import_static_props(bpy.context, document, context, str(game))
# Three candle instances use an installed MDL that is not compiled as static.
assert (summary['imported'], summary['total']) == (491, 494), summary
assert summary['vertex_lit'] == 12, summary
lighting_warnings = [warning for warning in summary['warnings'] if ' lighting:' in warning]
assert len(lighting_warnings) == 479, lighting_warnings
assert all('VHV checksum does not match the installed MDL' in warning for warning in lighting_warnings)
geometry_warnings = [warning for warning in summary['warnings']
                     if warning.startswith('Prop ') and ' lighting:' not in warning]
assert len(geometry_warnings) == 3, geometry_warnings
assert all('Model is not compiled as a static prop' in warning for warning in geometry_warnings), geometry_warnings
material_warnings = [warning for warning in summary['warnings'] if not warning.startswith('Prop ')]
assert all('unsupported VertexLitGeneric parameters:' in warning for warning in material_warnings), material_warnings
props = [obj for obj in bpy.context.scene.objects if 'sbsp_prop_index' in obj]
matched = [obj for obj in props if obj['sbsp_prop_lighting_status'] == 'MATCHED']
mismatched = [obj for obj in props if obj['sbsp_prop_lighting_status'] == 'CHECKSUM_MISMATCH']
assert len(matched) == 12 and len(mismatched) == 479
for obj in matched:
    assert obj.data.color_attributes.get(obj[addon.models.prop_import.LIGHTING_KEY]), obj.name
    assert obj.data.color_attributes.get(obj[addon.models.prop_import.RAW_KEY]), obj.name
for obj in mismatched:
    assert not obj[addon.models.prop_import.LIGHTING_KEY] and not obj[addon.models.prop_import.RAW_KEY], obj.name
    assert not obj['sbsp_prop_lighting'] and not obj['sbsp_prop_lighting_attribute'], obj.name
materials = {slot.material for obj in props for slot in obj.material_slots}
for material in materials:
    assert material['sbsp_vmt_shader'], material.name
    parameters = json.loads(material['sbsp_vmt_parameters'])
    if parameters.get('$basetexture'):
        assert material.get('sbsp_base_image'), material.name
        assert material['sbsp_base_image'].packed_file, material.name
walls = [obj for obj in props if Path(obj['sbsp_prop_model']).stem in ('fort_wall', 'fort_wall_short')]
assert len(walls) == 11, len(walls)
for obj in walls:
    material = obj.material_slots[0].material
    assert material['sbsp_vmt_shader'] == 'vertexlitgeneric', material.name
    assert material['sbsp_vmt_name'].lstrip('/') == 'models/props_medieval/fort_wall'
    image = material['sbsp_base_image']
    assert image.packed_file
    assert Path(image['sbsp_texture_path']).resolve() == (game / 'materials/models/props_medieval/fort_wall.vtf').resolve()
    assert material.node_tree.nodes['$basetexture'].image == image

with addon.models.prop_import.pak_lighting(document) as archive:
    for obj in walls:
        prefix = 'sp_hdr_' if document.mode == 'HDR' else 'sp_'
        lighting = addon.models.prop_import.parse_vhv(archive.read(f"{prefix}{obj['sbsp_prop_index']}.vhv"))
        assert lighting.checksum != int(obj['sbsp_prop_model_checksum'], 16), obj.name
        assert obj['sbsp_prop_lighting_status'] == 'CHECKSUM_MISMATCH', obj.name
        assert not obj.material_slots[0].material['sbsp_prop_original_available'], obj.name

for mode in ('GAME', 'BLENDER', 'GAME'):
    bpy.context.scene.sbsp_lighting_preview = mode
    for obj in matched:
        for slot in obj.material_slots:
            if not slot.material.get('sbsp_prop_unlit'):
                assert slot.material['sbsp_use_game_lightmaps'] == (mode == 'GAME')
    for obj in mismatched:
        assert all(not slot.material.get('sbsp_use_game_lightmaps') for slot in obj.material_slots)

print('SOURCE_BSP_DEGROOTKEEP_PROPS_OK', summary['imported'], 'props;', len(materials),
      'materials;', summary['vertex_lit'], 'vertex-lit props;', len(walls),
      'textured walls with incompatible vertex colors disabled', flush=True)
addon.unregister()
