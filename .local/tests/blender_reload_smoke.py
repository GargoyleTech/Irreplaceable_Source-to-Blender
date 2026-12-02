"""Regression for stale child modules and repeated F8 reloads in real Blender.

Run with --background --factory-startup --python-exit-code 1 --python this_file.py.
SBSP_ADDON_ROOT can point at another installed/working Source-BSP directory.
No preferences are saved and no scene assets are loaded or modified.
"""
import importlib
import os
from pathlib import Path
import sys
import types

import addon_utils
import bpy


ROOT = Path(os.environ.get('SBSP_ADDON_ROOT', Path(__file__).resolve().parents[2] / 'addon')).resolve()
NAME = ROOT.name
sys.path.insert(0, str(ROOT.parent))

# Keep normal Blender discovery, but ensure a working copy takes precedence over
# the user's installed version instead of reloading two copies of the same add-on.
original_paths = addon_utils.paths


def test_paths():
    return [str(ROOT.parent)] + [path for path in original_paths()
                                if not (Path(path) / NAME).exists()]


addon_utils.paths = test_paths
errors = []
try:
    addon = addon_utils.enable(NAME, default_set=True, handle_error=errors.append)
    assert addon is not None and not errors, errors
    assert addon_utils.check(NAME) == (True, True)
    light_data = sys.modules[NAME + '.lighting.light_data']
    light_import = sys.modules[NAME + '.lighting.light_import']
    bpy.context.scene.sbsp_lighting_preview = 'GAME'
    lighting = sys.modules[NAME + '.lightmaps.lightmap_preview']
    lightmap = bpy.data.images.new('Reload lightmap', width=1, height=1, float_buffer=True)
    material = bpy.data.materials.new('Reload lighting material')
    lighting.build_material(material, lightmap=lightmap, mode='ORIGINAL')
    bpy.context.object.data.materials.clear()
    bpy.context.object.data.materials.append(material)
    old_preview = sys.modules[NAME + '.baking.bake_materials'].preview_material
    previous_class = addon.ui.bake_panels.SBSP_OT_bake_lightmaps
    trigger_mesh = bpy.data.meshes.new('Legacy trigger mesh')
    trigger = bpy.data.objects.new('Legacy trigger', trigger_mesh)
    bpy.context.scene.collection.objects.link(trigger)
    trigger['sbsp_schema'], trigger['sbsp_face_index'] = 1, 123
    trigger['vmt_name'] = 'TOOLS/TOOLSTRIGGER'
    settings = addon.ui.import_settings
    prefs = settings.preferences(bpy.context)
    prefs.default_game_profile = 'SFM'
    prefs.sfm_game_directory = str(Path(__file__).resolve().parents[1] / 'fixtures' / 'usermod')
    assert settings.default_game_directory(bpy.context) == prefs.sfm_game_directory
    bpy.context.scene.sbsp_browser_profile = 'GMOD'
    bpy.context.scene.sbsp_browser_gmod_directory = r'G:\Games\Custom GarrysMod\garrysmod'
    bpy.context.scene.sbsp_browser_portal2_directory = r'O:\Games\Custom Portal 2'
    bpy.context.scene.sbsp_browser_hl2_directory = r'A:\Games\Custom Half-Life 2\hl2'

    # Simulate references left behind by modules already loaded in Blender.
    sys.modules[NAME + '.baking.bake_materials'].preview_material = lambda *args: None
    light_data.lights_from_document = lambda *args: None
    light_import.import_source_lights = lambda *args: None

    # An unrelated module under this namespace must not be blindly reloaded;
    # in particular native third-party dependencies must retain their identity.
    sentinel_name = NAME + '.external_cache_for_reload_test'
    sentinel = types.ModuleType(sentinel_name)
    sys.modules[sentinel_name] = sentinel

    for cycle in range(3):
        bpy.utils.load_scripts(reload_scripts=True)
        addon = sys.modules[NAME]
        assert addon_utils.check(NAME) == (True, True)
        assert addon.baking.lightmap_bake.preview_material is sys.modules[NAME + '.baking.bake_materials'].preview_material
        assert addon.baking.lightmap_bake.preview_material is not old_preview
        assert addon.bsp.map_import.read_document is addon.bsp.bsp_lightmap_io.read_document
        assert addon.bsp.map_import.prepare_lightmap_atlases is addon.lightmaps.lightmap_import.prepare_lightmap_atlases
        assert sys.modules[NAME + '.lightmaps.lightmap_preview'].AtlasRegion is sys.modules[NAME + '.lightmaps.lightmap_atlas'].AtlasRegion
        assert addon.bsp.map_import.lights_from_document is light_data.lights_from_document
        assert addon.bsp.map_import.import_source_lights is light_import.import_source_lights
        assert light_import.lights_from_document is light_data.lights_from_document
        assert addon.ui.registration.TF2_OT_export_lightmaps_to_bsp is addon.lightmaps.lightmap_export.TF2_OT_export_lightmaps_to_bsp
        assert addon.ui.bake_panels.SBSP_OT_bake_lightmaps is not previous_class
        assert addon.ui.bake_panels.SBSP_OT_bake_lightmaps.is_registered
        assert addon.lighting.skybox_import.SBSP_OT_select_skybox_camera.is_registered
        assert not previous_class.is_registered
        assert hasattr(bpy.types.Scene, 'sbsp_materials_dir')
        prefs = addon.ui.import_settings.preferences(bpy.context)
        assert prefs.default_game_profile == 'SFM'
        assert prefs.sfm_game_directory == str(Path(__file__).resolve().parents[1] / 'fixtures' / 'usermod')
        assert bpy.context.scene.sbsp_browser_profile == 'GMOD'
        assert bpy.context.scene.sbsp_browser_gmod_directory == r'G:\Games\Custom GarrysMod\garrysmod'
        assert bpy.context.scene.sbsp_browser_portal2_directory == r'O:\Games\Custom Portal 2'
        assert bpy.context.scene.sbsp_browser_hl2_directory == r'A:\Games\Custom Half-Life 2\hl2'
        assert sum(getattr(handler, 'sbsp_light_sampling_handler', False)
                   for handler in bpy.app.handlers.load_post) == 1
        assert sum(getattr(handler, 'sbsp_vertex_lighting_handler', False)
                   for handler in bpy.app.handlers.load_post) == 1
        assert sum(getattr(handler, 'sbsp_vertex_layout_handler', False)
                   for handler in bpy.app.handlers.load_post) == 1
        assert sum(getattr(handler, 'sbsp_trigger_visibility_handler', False)
                   for handler in bpy.app.handlers.load_post) == 1
        if 'sbsp_trigger_visibility_version' not in trigger:
            # F8 can run registration with restricted bpy.data; its timer runs
            # after reload returns to Blender's event loop.
            deferred = addon.lightmaps.lightmap_import._deferred_trigger_upgrade
            assert bpy.app.timers.is_registered(deferred)
            deferred()
        assert trigger.visible_camera and not trigger.visible_shadow
        assert trigger['sbsp_trigger_visibility_version'] == 1
        assert sys.modules[NAME + '.models.prop_import'].add_vertex_lighting is sys.modules[NAME + '.models.prop_lighting'].add_vertex_lighting
        assert bpy.context.scene.sbsp_lighting_preview == 'GAME'
        assert len(material.node_tree.animation_data.drivers) == 1
        material[lighting.LIGHTING_PROPERTY] = bool(cycle % 2)
        material.update_tag()
        bpy.context.view_layer.update()
        assert material.node_tree.nodes['Use lightmap preview'].outputs[0].default_value == float(cycle % 2)
        assert sys.modules[sentinel_name] is sentinel
        previous_class = addon.ui.bake_panels.SBSP_OT_bake_lightmaps

    addon_utils.disable(NAME, default_set=True, handle_error=errors.append)
    assert not errors, errors
    assert not hasattr(bpy.types.Scene, 'sbsp_materials_dir')
    assert not hasattr(bpy.types.Scene, 'sbsp_browser_profile')
    assert not addon.lighting.skybox_import.SBSP_OT_select_skybox_camera.is_registered
    assert not any(getattr(handler, 'sbsp_light_sampling_handler', False)
                   for handler in bpy.app.handlers.load_post)
    assert not any(getattr(handler, 'sbsp_vertex_lighting_handler', False)
                   for handler in bpy.app.handlers.load_post)
    assert not any(getattr(handler, 'sbsp_vertex_layout_handler', False)
                   for handler in bpy.app.handlers.load_post)
    assert not any(getattr(handler, 'sbsp_trigger_visibility_handler', False)
                   for handler in bpy.app.handlers.load_post)
    assert not bpy.app.timers.is_registered(addon.lightmaps.lightmap_import._deferred_trigger_upgrade)
    assert not previous_class.is_registered
    # A native property driver continues to work while the add-on is disabled.
    material[lighting.LIGHTING_PROPERTY] = True
    material.update_tag()
    bpy.context.view_layer.update()
    assert material.node_tree.nodes['Use lightmap preview'].outputs[0].default_value == 1
    addon = addon_utils.enable(NAME, default_set=True, handle_error=errors.append)
    assert addon is not None and not errors, errors
    assert addon.ui.bake_panels.SBSP_OT_bake_lightmaps.is_registered
    addon_utils.disable(NAME, default_set=True, handle_error=errors.append)
    print('SOURCE_BSP_RELOAD_OK', bpy.app.version_string, '3 F8 cycles; disable/enable clean')
finally:
    addon_utils.paths = original_paths
