"""Exercise actual modal browser RNA updates in a standalone Blender UI."""
import importlib.util
from pathlib import Path
import sys
import traceback

import bpy

from sys import path as _sys_path
from pathlib import Path as _Path
_sys_path.insert(0, str(_Path(__file__).resolve().parent))
from _support import game_path

if bpy.app.background:
    raise RuntimeError('Run this test in a standalone Blender UI, without --background')

ROOT = Path(__file__).resolve().parents[2] / 'addon'
spec = importlib.util.spec_from_file_location('sbsp_browser_ui_test', ROOT / '__init__.py',
                                             submodule_search_locations=[str(ROOT)])
addon = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = addon
spec.loader.exec_module(addon)
addon.register()
operators = []
populate = addon.ui.map_browser._populate_maps


def capture(operator):
    if not operators:
        operators.append(operator)
    populate(operator)


addon.ui.map_browser._populate_maps = capture


def check():
    try:
        window = bpy.context.window_manager.windows[0]
        area = next(area for area in window.screen.areas if area.type == 'VIEW_3D')
        region = next(region for region in area.regions if region.type == 'WINDOW')
        with bpy.context.temp_override(window=window, area=area, region=region):
            result = bpy.ops.sbsp.browse_mounted_maps('INVOKE_DEFAULT')
            assert result == {'RUNNING_MODAL'}, result
            operator = operators[0]
            assert operator.profile == 'TF2' and operator.maps
            operator.profile = 'GMOD'
            gmod = Path(game_path('GMOD'))
            assert Path(operator.game_directory) == gmod
            assert any(item.path.casefold() == 'maps/gm_construct.bsp' for item in operator.maps)
            operator.game_directory = str(gmod / 'maps')
            assert bpy.context.scene.sbsp_browser_gmod_directory == str(gmod / 'maps')
            assert not operator.browser_error
            operator.profile = 'TF2'
            assert any(item.path.casefold().endswith('itemtest.bsp') for item in operator.maps)
            operator.profile = 'GMOD'
            assert operator.game_directory == str(gmod / 'maps')
            assert any(item.path.casefold() == 'maps/gm_construct.bsp' for item in operator.maps)
            operator.profile = 'PORTAL2'
            portal2 = Path(game_path('PORTAL2_INSTALL'))
            assert Path(operator.game_directory) == portal2
            assert any(item.path.casefold() == 'maps/mp_coop_credits.bsp' for item in operator.maps)
            assert any(item.path.casefold() == 'maps/mp_coop_community_hub.bsp' for item in operator.maps)
            operator.game_directory = str(portal2 / 'portal2' / 'maps')
            assert bpy.context.scene.sbsp_browser_portal2_directory == operator.game_directory
            operator.profile = 'GMOD'
            operator.profile = 'PORTAL2'
            assert operator.game_directory == str(portal2 / 'portal2' / 'maps')
            assert not operator.browser_error
            operator.profile = 'HL2'
            hl2 = Path(game_path('HL2'))
            assert Path(operator.game_directory) == hl2
            assert any(item.path.casefold() == 'maps/d1_trainstation_01.bsp' for item in operator.maps)
            operator.game_directory = str(hl2 / 'maps')
            assert bpy.context.scene.sbsp_browser_hl2_directory == operator.game_directory
            operator.profile = 'PORTAL2'
            assert operator.game_directory == str(portal2 / 'portal2' / 'maps')
            operator.profile = 'HL2'
            assert operator.game_directory == str(hl2 / 'maps')
            assert not operator.browser_error
        print('SOURCE_BSP_BROWSER_MODAL_UI_OK', flush=True)
    except Exception:
        traceback.print_exc()
        sys.stdout.flush()
        import os
        os._exit(1)
    bpy.ops.wm.quit_blender()
    return None


bpy.app.timers.register(check, first_interval=1.0)
