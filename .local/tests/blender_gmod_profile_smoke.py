"""Switch browser profiles and import the installed gm_construct map."""
import hashlib
import importlib.util
from pathlib import Path
import sys
from types import SimpleNamespace

import bpy

from sys import path as _sys_path
from pathlib import Path as _Path
_sys_path.insert(0, str(_Path(__file__).resolve().parent))
from _support import game_path

ROOT = Path(__file__).resolve().parents[2] / 'addon'
spec = importlib.util.spec_from_file_location('sbsp_gmod_test', ROOT / '__init__.py',
                                             submodule_search_locations=[str(ROOT)])
addon = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = addon
spec.loader.exec_module(addon)
addon.register()
bpy.ops.wm.read_factory_settings(use_empty=True)
scene = bpy.context.scene
tf = game_path('TF2_INSTALL')
gmod = Path(game_path('GMOD'))
sfm = game_path('SFM_TF')
scene.sbsp_materials_dir = tf


class Entries(list):
    def add(self):
        item = SimpleNamespace()
        self.append(item)
        return item


browser = SimpleNamespace(maps=Entries(), report=lambda *args: None, search='')
context = SimpleNamespace(scene=scene,
                          window_manager=SimpleNamespace(invoke_props_dialog=lambda operator, width: {'RUNNING_MODAL'}))
assert addon.ui.map_browser.SBSP_OT_browse_mounted_maps.invoke(browser, context, None) == {'RUNNING_MODAL'}
assert browser.profile == 'TF2' and any(item.path.casefold().endswith('itemtest.bsp') for item in browser.maps)
browser.profile = 'GMOD'
addon.ui.map_browser._profile_updated(browser, context)
assert Path(browser.game_directory) == gmod
construct = next(item for item in browser.maps if item.path.casefold() == 'maps/gm_construct.bsp')
assert not construct.archive and Path(construct.source) == gmod / 'maps' / 'gm_construct.bsp'
browser.game_directory = str(gmod / 'maps')
addon.ui.map_browser._directory_updated(browser, context)
assert scene.sbsp_browser_gmod_directory == str(gmod / 'maps') and not browser.browser_error
browser.profile = 'CUSTOM'
addon.ui.map_browser._profile_updated(browser, context)
browser.game_directory = sfm
addon.ui.map_browser._directory_updated(browser, context)
assert any(item.path.casefold().endswith('itemtest.bsp') for item in browser.maps)
browser.profile = 'GMOD'
addon.ui.map_browser._profile_updated(browser, context)
assert browser.game_directory == str(gmod / 'maps')
assert any(item.path.casefold() == 'maps/gm_construct.bsp' for item in browser.maps)
browser.game_directory = str(gmod / 'not-a-real-game')
addon.ui.map_browser._directory_updated(browser, context)
assert browser.browser_error and not browser.maps
browser.game_directory = str(gmod / 'maps')
addon.ui.map_browser._directory_updated(browser, context)
assert not browser.browser_error
scene.sbsp_materials_dir = sfm
assert addon.ui.map_browser.SBSP_OT_browse_mounted_maps.invoke(browser, context, None) == {'RUNNING_MODAL'}
assert browser.profile == 'CUSTOM' and browser.game_directory == sfm
print('SOURCE_BSP_GMOD_PROFILES_OK', flush=True)

source = gmod / 'maps' / 'gm_construct.bsp'
before = hashlib.sha256(source.read_bytes()).hexdigest()
construct = next(item for item in addon.assets.game_mount.GameMount(gmod).maps()
                 if item.path.casefold() == 'maps/gm_construct.bsp')
result = bpy.ops.sbsp.browse_mounted_maps(
    maps=[{'name': construct.path, 'path': construct.path, 'source': construct.source, 'archive': False}],
    active_index=0, profile='GMOD', game_directory=str(gmod / 'maps'),
    auto_load_textures=True, load_static_props=True, load_prop_vertex_lighting=False,
    load_lightmap_images=True, import_lights=False, import_2d_skybox=True, import_3d_skybox=False,
    import_entities=False, import_decals=False, import_foliage=False)
assert result == {'FINISHED'}, result
scene = bpy.context.scene
assert scene['sbsp_mounted_map'].casefold() == 'maps/gm_construct.bsp'
assert scene['sbsp_source_sha256'] == before
meshes = [obj for obj in scene.objects if obj.type == 'MESH' and obj.get('sbsp_schema') == 1]
brushes = [obj for obj in meshes if obj.get('sbsp_face_index') is not None]
props = [obj for obj in meshes if obj.get('sbsp_prop_index') is not None]
assert len(brushes) > 9000 and len(props) >= 150, (len(brushes), len(props))


def face(name):
    return next(obj for obj in brushes if obj.get('vmt_name', '').casefold() == name.casefold())


for name in ('gm_construct/construct_concrete_ground', 'brick/brickwall003a_construct', 'gm_construct/grass_13'):
    obj = face(name)
    material = obj.material_slots[0].material
    base = material.get('sbsp_base_image')
    assert base and base.packed_file, (name, material.name)
    if name.endswith('grass_13'):
        assert material.get('sbsp_vmt_shader') == 'worldvertextransition'
        assert material.get('sbsp_vmt_texture_basetexture2')
mirror = face('glass/reflectiveglass001').material_slots[0].material
assert mirror.get('sbsp_reflective_material') and mirror['sbsp_normal_image'].packed_file
assert mirror.node_tree.nodes.get('Source live reflection')
water = next(obj.material_slots[0].material for obj in brushes
             if obj.material_slots and obj.material_slots[0].material.get('sbsp_water_material'))
assert water['sbsp_normal_image'].packed_file
color_room = face('gm_construct/color_room').material_slots[0].material
assert color_room.get('sbsp_brush_unlit_material')
assert color_room.node_tree.nodes.get('Source unlit surface')
assert any(slot.material and slot.material.get('sbsp_base_image') for obj in props for slot in obj.material_slots)
assert scene.world and scene.world.get('sbsp_skybox_2d')
for mode in ('GAME', 'BLENDER'):
    scene.sbsp_lighting_preview = mode
    assert mirror.node_tree.nodes.get('Source live reflection')
    assert water.node_tree.nodes.get('Source water')
    assert color_room.node_tree.nodes.get('Source unlit surface')
assert hashlib.sha256(source.read_bytes()).hexdigest() == before
print('SOURCE_BSP_GMOD_CONSTRUCT_OK', len(brushes), len(props), scene.world['sbsp_skybox_2d'], flush=True)
addon.unregister()
