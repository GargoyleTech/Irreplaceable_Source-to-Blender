"""Import a packaged copy of an installed TF2 map with packaged TF2 assets.

Run with Blender --background --factory-startup --python-exit-code 1 --python
this_file.py. Pass the TF2 installation directory after -- if necessary.
"""
from sys import path as _sys_path
from pathlib import Path as _Path
_sys_path.insert(0, str(_Path(__file__).resolve().parent))
from _support import game_path

import hashlib
import importlib.util
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace

import bpy

ROOT = Path(__file__).resolve().parents[2] / 'addon'
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(ROOT.parent))
from test_game_mount import make_vpk

arguments = sys.argv[sys.argv.index('--') + 1:] if '--' in sys.argv else []
install = Path(arguments[0] if arguments else game_path('TF2_INSTALL'))
game = install / 'tf'
source = game / 'maps' / 'itemtest.bsp'
source_bytes = source.read_bytes()
source_hash = hashlib.sha256(source_bytes).hexdigest()

spec = importlib.util.spec_from_file_location('sbsp_tf2_vpk_test', ROOT / '__init__.py',
                                             submodule_search_locations=[str(ROOT)])
addon = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = addon
spec.loader.exec_module(addon)
addon.register()

# The stock map is loose in TF2. Put it in a fixture VPK so the import has no
# loose BSP, while the models/materials/textures still come from the real game.
test_root = Path(os.environ.get('SBSP_TEST_TMP', ROOT))
with tempfile.TemporaryDirectory(dir=test_root, ignore_cleanup_errors=True) as temp:
    fixture = Path(temp) / 'tf'
    fixture.mkdir()
    make_vpk(fixture / 'maps_dir.vpk', {'maps/itemtest.bsp': source_bytes}, version=2, split=True)
    paths = [fixture / 'maps.vpk', game / 'tf2_textures.vpk', game / 'tf2_misc.vpk']
    search = '\n'.join(f'"game+mod" "{path.as_posix()}"' for path in paths)
    (fixture / 'gameinfo.txt').write_text(f'"GameInfo" {{ "FileSystem" {{ "SearchPaths" {{ {search} }} }} }}')
    mount = addon.assets.game_mount.GameMount(fixture)
    listed = mount.maps()
    assert len(listed) == 1 and listed[0].path == 'maps/itemtest.bsp' and listed[0].archive
    assert not (fixture / 'maps' / 'itemtest.bsp').exists()
    assert hashlib.sha256(mount.find('maps/itemtest.bsp').data).hexdigest() == source_hash

    # Exercise the browser's indexing before invoking its registered operator.
    class Entries(list):
        def add(self):
            item = SimpleNamespace()
            self.append(item)
            return item
    browser = SimpleNamespace(maps=Entries(), report=lambda *args: None)
    browser_context = SimpleNamespace(
        scene=SimpleNamespace(sbsp_materials_dir=str(fixture)),
        window_manager=SimpleNamespace(invoke_props_dialog=lambda operator, width: {'RUNNING_MODAL'}))
    assert addon.ui.map_browser.SBSP_OT_browse_mounted_maps.invoke(browser, browser_context, None) == {'RUNNING_MODAL'}
    assert len(browser.maps) == 1 and browser.maps[0].path == listed[0].path
    ui_list = SimpleNamespace(filter_name='', bitflag_filter_item=1)
    browser.search = 'ITEMTEST'
    assert addon.ui.map_browser.SBSP_UL_mounted_maps.filter_items(ui_list, None, browser, 'maps')[0] == [1]
    browser.search = 'no-such-map'
    assert addon.ui.map_browser.SBSP_UL_mounted_maps.filter_items(ui_list, None, browser, 'maps')[0] == [0]

    bpy.ops.wm.read_factory_settings(use_empty=True)
    assert bpy.ops.sbsp.browse_mounted_maps(
        maps=[{'name': listed[0].path, 'path': listed[0].path, 'source': listed[0].source, 'archive': True}],
        active_index=0, game_directory=str(fixture),
        auto_load_textures=True, load_static_props=True, load_prop_vertex_lighting=True,
        load_lightmap_images=True, import_lights=False, import_2d_skybox=False,
        import_3d_skybox=False) == {'FINISHED'}
    scene = bpy.context.scene
    assert scene['sbsp_source_sha256'] == source_hash
    assert scene['sbsp_mounted_map'] == 'maps/itemtest.bsp'
    assert scene['sbsp_source_path'].startswith('game://')
    brushes = [obj for obj in scene.objects if obj.type == 'MESH' and 'vmt_name' in obj]
    props = [obj for obj in scene.objects if 'sbsp_prop_index' in obj]
    assert len(brushes) >= 500, len(brushes)
    assert len(props) >= 130, len(props)
    prop_images = {slot.material.get('sbsp_base_image') for obj in props
                   for slot in obj.material_slots if slot.material}
    prop_images.discard(None)
    assert prop_images and all(image.packed_file for image in prop_images)
    assert any(image.get('sbsp_texture_path', '').startswith('game://') for image in prop_images)
    assert not (fixture / 'maps' / 'itemtest.bsp').exists()
    from sbsp_tf2_vpk_test.lightmaps import lightmap_export
    copy = Path(temp) / 'copy.bsp'
    output, changed, count, _ = lightmap_export.write_mounted_lightmaps_to_bsp_copy(
        str(fixture), 'maps/itemtest.bsp', str(copy),
        import_id=scene['sbsp_import_id'], lighting_mode=scene['sbsp_lighting_mode'],
        image_source='ORIGINAL')
    assert changed == 0 and count > 0 and copy.read_bytes() == source_bytes
    second_copy = Path(temp) / 'operator-copy.bsp'
    assert bpy.ops.tf2.export_mounted_lightmaps(
        filepath=str(second_copy), game_directory=str(fixture),
        mounted_map='maps/itemtest.bsp', import_id=scene['sbsp_import_id'],
        lighting_mode=scene['sbsp_lighting_mode'], image_source='ORIGINAL') == {'FINISHED'}
    assert second_copy.read_bytes() == source_bytes
    changed_source = bytearray(source_bytes)
    changed_source[8 + 64 * 16] ^= 1  # The map revision, without changing the lighting.
    make_vpk(fixture / 'maps_dir.vpk', {'maps/itemtest.bsp': bytes(changed_source)}, version=2, split=True)
    try:
        lightmap_export.write_mounted_lightmaps_to_bsp_copy(
            str(fixture), 'maps/itemtest.bsp', str(Path(temp) / 'copy.bsp'),
            import_id=scene['sbsp_import_id'], lighting_mode=scene['sbsp_lighting_mode'],
            image_source='ORIGINAL')
    except ValueError as error:
        assert 'differs from the imported' in str(error)
    else:
        raise AssertionError('Changed packaged BSP was accepted for export')
    print('SOURCE_BSP_TF2_VPK_OK', len(brushes), len(props), len(prop_images), flush=True)

# Also exercise TF2's unmodified gameinfo, including its real custom, HL2 and
# platform search paths, using the loose stock map and packaged dependencies.
bpy.ops.wm.read_factory_settings(use_empty=True)
assert bpy.ops.import_scene.tf2_bsp_faces_lightmaps(
    filepath=str(source), tf_materials_dir=str(install), auto_load_textures=True,
    load_static_props=True, load_lightmap_images=False, import_lights=False,
    import_2d_skybox=True, import_3d_skybox=False) == {'FINISHED'}
props = [obj for obj in bpy.context.scene.objects if 'sbsp_prop_index' in obj]
assert len(props) >= 130, len(props)
assert bpy.context.scene.world.get('sbsp_skybox_2d')
assert hashlib.sha256(source.read_bytes()).hexdigest() == source_hash
print('SOURCE_BSP_REAL_TF2_MOUNTS_OK', len(props), bpy.context.scene.world['sbsp_skybox_2d'], flush=True)

addon.unregister()
