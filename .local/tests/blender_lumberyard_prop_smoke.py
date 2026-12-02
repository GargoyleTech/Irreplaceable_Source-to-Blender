"""Import Lumberyard's train gate with its cross-directory skin and lighting."""
import importlib.util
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
spec = importlib.util.spec_from_file_location('sbsp_lumberyard_prop', ROOT / '__init__.py',
                                             submodule_search_locations=[str(ROOT)])
addon = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = addon
spec.loader.exec_module(addon)
addon.register()
bpy.ops.wm.read_factory_settings(use_empty=True)
document = addon.bsp.bsp_lightmap_io.read_document(game / 'maps' / 'arena_lumberyard.bsp')
prop_import = addon.models.prop_import
records = prop_import.static_props(document)
selected = [prop for prop in records if prop.index == 328]
assert len(selected) == 1
prop_import.static_props = lambda _document: selected
context = dict(import_id='lumberyard-prop', source_sha256=document.source_sha256,
               source_path=document.path, lighting_mode=document.mode)
summary = prop_import.import_static_props(bpy.context, document, context, str(game))
objects = [obj for obj in bpy.context.scene.objects if obj.get('sbsp_prop_index') == 328]
assert summary['imported'] == summary['vertex_lit'] == 1 and not summary['warnings'], summary
assert len(objects) == 1
obj = objects[0]
assert obj.name == 'prop_00328_train_gate001b_0' and obj['sbsp_prop_skin'] == 1
assert obj['sbsp_prop_lighting_status'] == 'MATCHED'
assert obj.data.has_custom_normals and obj.data.uv_layers.get('material')
assert obj.data.color_attributes.get(obj[prop_import.RAW_KEY])
assert obj.data.color_attributes.get(obj[prop_import.LIGHTING_KEY])
assert len(obj.material_slots) == 1
material = obj.material_slots[0].material
assert material['sbsp_vmt_shader'] == 'vertexlitgeneric'
assert material['sbsp_vmt_name'].casefold().endswith('props_forest/train_gate001_forest')
image = material['sbsp_base_image']
assert image.packed_file
assert Path(image['sbsp_texture_path']).resolve() == (game / 'materials/models/props_forest/train_gate001_forest.vtf').resolve()
assert material.node_tree.nodes['$basetexture'].image == image
print('SOURCE_BSP_LUMBERYARD_PROP_OK', obj.name, flush=True)
