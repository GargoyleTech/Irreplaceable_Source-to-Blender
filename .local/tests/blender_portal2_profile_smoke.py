"""Exercise Portal 2's profile, installed mounts, and a real textured map import.

Run in Blender background mode; optionally pass an installation folder after --.
"""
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
arguments = sys.argv[sys.argv.index('--') + 1:] if '--' in sys.argv else []
install = Path(arguments[0] if arguments else game_path('PORTAL2_INSTALL'))
spec = importlib.util.spec_from_file_location('sbsp_portal2_test', ROOT / '__init__.py',
                                             submodule_search_locations=[str(ROOT)])
addon = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = addon
spec.loader.exec_module(addon)
addon.register()
bpy.ops.wm.read_factory_settings(use_empty=True)
scene = bpy.context.scene

# Existing saved profile values must not change when adding the new choice.
items = bpy.types.Scene.bl_rna.properties['sbsp_browser_profile'].enum_items
assert {item.identifier: item.value for item in items} == {
    'TF2': 0, 'GMOD': 1, 'CUSTOM': 2, 'PORTAL2': 3, 'HL2': 4,
    'BLACK_MESA': 5, 'CSGO': 6, 'SFM': 7}
assert not scene.sbsp_browser_portal2_directory
scene.sbsp_browser_portal2_directory = str(install)
scene.sbsp_materials_dir = str(install)


class Entries(list):
    def add(self):
        item = SimpleNamespace()
        self.append(item)
        return item


browser = SimpleNamespace(maps=Entries(), report=lambda *args: None, search='')
context = SimpleNamespace(scene=scene,
                          window_manager=SimpleNamespace(invoke_props_dialog=lambda operator, width: {'RUNNING_MODAL'}))
assert addon.ui.map_browser.SBSP_OT_browse_mounted_maps.invoke(browser, context, None) == {'RUNNING_MODAL'}
assert browser.profile == 'PORTAL2' and not browser.browser_error
names = {entry.path.casefold() for entry in browser.maps}
assert 'maps/sp_a2_triple_laser.bsp' in names
if (install / 'portal2_dlc1' / 'gameinfo.txt').is_file():
    assert 'maps/mp_coop_paint_rat_maze.bsp' in names
if (install / 'portal2_dlc2' / 'gameinfo.txt').is_file():
    assert 'maps/mp_coop_community_hub.bsp' in names
browser.game_directory = str(install / 'portal2' / 'maps')
addon.ui.map_browser._directory_updated(browser, context)
assert scene.sbsp_browser_portal2_directory == browser.game_directory and not browser.browser_error
browser.profile = 'CUSTOM'
addon.ui.map_browser._profile_updated(browser, context)
browser.game_directory = r'C:\custom-source-game'
addon.ui.map_browser._directory_updated(browser, context)
browser.profile = 'PORTAL2'
addon.ui.map_browser._profile_updated(browser, context)
assert browser.game_directory == str(install / 'portal2' / 'maps') and not browser.browser_error
assert 'maps/sp_a2_triple_laser.bsp' in {entry.path.casefold() for entry in browser.maps}

mount = addon.assets.game_mount.GameMount(install)
entry = next(item for item in mount.maps() if item.path.casefold() == 'maps/sp_a2_triple_laser.bsp')
source = Path(entry.source)
before = hashlib.sha256(source.read_bytes()).hexdigest()

result = bpy.ops.sbsp.browse_mounted_maps(
    maps=[{'name': entry.path, 'path': entry.path, 'source': entry.source, 'archive': entry.archive}],
    active_index=0, profile='PORTAL2', game_directory=str(install),
    auto_load_textures=True, load_static_props=True, load_prop_vertex_lighting=True,
    load_lightmap_images=True, import_lights=True, import_2d_skybox=True,
    import_3d_skybox=False, import_entities=True, import_decals=True, import_foliage=True)
assert result == {'FINISHED'}, result
assert scene['sbsp_mounted_map'].casefold() == entry.path.casefold()
assert scene['sbsp_source_sha256'] == before
brushes = [obj for obj in scene.objects if obj.type == 'MESH' and obj.get('sbsp_face_index') is not None]
props = [obj for obj in scene.objects if obj.type == 'MESH' and obj.get('sbsp_prop_index') is not None]
assert len(brushes) >= 1000 and len(props) >= 100, (len(brushes), len(props))
assert any(slot.material and slot.material.get('sbsp_base_image')
           for obj in brushes for slot in obj.material_slots)
assert any(slot.material and slot.material.get('sbsp_base_image')
           for obj in props for slot in obj.material_slots)
assert hashlib.sha256(source.read_bytes()).hexdigest() == before
print('SOURCE_BSP_PORTAL2_PROFILE_OK', len(names), len(brushes), len(props), flush=True)

if (install / 'portal2_dlc2' / 'gameinfo.txt').is_file():
    entry = next(item for item in mount.maps() if item.path.casefold() == 'maps/mp_coop_community_hub.bsp')
    source = Path(entry.source)
    before = hashlib.sha256(source.read_bytes()).hexdigest()
    previous_import = scene['sbsp_import_id']
    result = bpy.ops.sbsp.browse_mounted_maps(
        maps=[{'name': entry.path, 'path': entry.path, 'source': entry.source, 'archive': entry.archive}],
        active_index=0, profile='PORTAL2', game_directory=str(install),
        auto_load_textures=True, load_static_props=False, load_lightmap_images=True,
        import_lights=False, import_2d_skybox=False, import_3d_skybox=False,
        import_entities=False, import_decals=False, import_foliage=False)
    assert result == {'FINISHED'}, result
    scene = bpy.context.scene
    assert scene['sbsp_source_sha256'] == before
    assert scene['sbsp_mounted_map'].casefold() == entry.path.casefold()
    assert scene['sbsp_import_id'] != previous_import
    assert any(obj.get('sbsp_face_index') is not None and obj.get('sbsp_import_id') == scene['sbsp_import_id']
               for obj in scene.objects)
    assert hashlib.sha256(source.read_bytes()).hexdigest() == before
    print('SOURCE_BSP_PORTAL2_DLC_IMPORT_OK', entry.path, flush=True)
addon.unregister()
