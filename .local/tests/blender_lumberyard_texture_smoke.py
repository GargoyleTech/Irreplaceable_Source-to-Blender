"""Import the real SFM Lumberyard map and verify the mounted HL2 fence material.

Optional arguments after -- are the game folder and BSP path. Game files are read only.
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
map_path = Path(args[1]) if len(args) > 1 else game / 'maps' / 'arena_lumberyard.bsp'
include_props = os.environ.get('SBSP_TEST_REAL_PROPS') == '1'
lighting_mode = 'LDR' if os.environ.get('SBSP_TEST_LDR') == '1' else 'AUTO'
spec = importlib.util.spec_from_file_location('sbsp_lumberyard', ROOT / '__init__.py',
                                             submodule_search_locations=[str(ROOT)])
addon = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = addon
spec.loader.exec_module(addon)
addon.register()
bpy.ops.wm.read_factory_settings(use_empty=True)
assert bpy.ops.import_scene.tf2_bsp_faces_lightmaps(
    filepath=str(map_path), tf_materials_dir=str(game), load_lightmap_images=False,
    load_static_props=include_props, import_lights=False, import_2d_skybox=False,
    import_3d_skybox=False, lighting_mode=lighting_mode) == {'FINISHED'}
fences = [obj for obj in bpy.context.scene.objects
          if obj.get('vmt_name', '').casefold() == 'metal/metalfence004a']
assert fences, 'Lumberyard fence geometry was not imported'
for obj in fences:
    for slot in obj.material_slots:
        material = slot.material
        assert material and material.get('sbsp_vmt_name', '').casefold() == 'metal/metalfence004a'
        assert json.loads(material['sbsp_vmt_parameters'])['$translucent'] == '1'
        image = material['sbsp_base_image']
        assert image.packed_file and image['sbsp_texture_path'].startswith('game://')
        assert material.node_tree.nodes.get('Source opacity')
        assert material.use_backface_culling
        assert material.node_tree.nodes.get('Source backface culling')
image = fences[0].material_slots[0].material['sbsp_base_image']
alpha = image.pixels[:][3::4]
assert min(alpha) < 0.1 and max(alpha) > 0.9, (min(alpha), max(alpha))
windows = [obj for obj in bpy.context.scene.objects
           if obj.get('vmt_name', '').casefold().startswith('maps/arena_lumberyard/glass/glasswindow001c_')]
assert windows, 'Lumberyard window geometry was not imported'
for obj in windows:
    material = obj.material_slots[0].material
    assert material.node_tree.nodes.get('Source cubemap')
    assert material.node_tree.nodes['$envmap'].type == 'EMISSION'
    assert all(material[f'sbsp_vmt_texture_envmap_face{i}'].packed_file for i in range(6))
    source = material['sbsp_vmt_texture_envmap_face0']['sbsp_cubemap_source'].casefold()
    assert source.endswith('.vtf') and source.endswith('.hdr.vtf') == (lighting_mode != 'LDR'), source
    assert material.use_backface_culling
if include_props:
    gate = bpy.data.objects.get('prop_00328_train_gate001b_0')
    assert gate and gate['sbsp_prop_lighting_status'] == 'MATCHED'
    assert gate.material_slots[0].material['sbsp_base_image'].packed_file
    assert gate.material_slots[0].material['sbsp_base_image'].name.startswith('train_gate001_forest')
print('SOURCE_BSP_LUMBERYARD_FENCE_OK', len(fences), image['sbsp_vtf_format'], flush=True)
