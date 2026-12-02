"""Register Blender operators, panels, scene properties and menus."""
import bpy

from ..lighting import cubemap_nodes, dynamic_shadows, light_import, skybox_import
from ..lightmaps import lightmap_import
from ..lightmaps.lightmap_export import TF2_OT_export_lightmaps_to_bsp, TF2_OT_export_mounted_lightmaps
from ..materials import vertexlit_material
from ..models import prop_lighting
from . import bake_panels, light_add, map_browser, prop_lightmap_ui
from .bsp_operators import IMPORT_OT_tf2_bsp_faces_lightmaps, TF2_OT_apply_3d_skybox_transform
from .preferences import register_preferences, unregister_preferences
from .sfm_operator import IMPORT_OT_sfm_session


_CLASSES = (
    IMPORT_OT_tf2_bsp_faces_lightmaps,
    IMPORT_OT_sfm_session,
    TF2_OT_apply_3d_skybox_transform,
    TF2_OT_export_lightmaps_to_bsp,
    TF2_OT_export_mounted_lightmaps,
)
_COMPONENTS = (
    bake_panels, prop_lightmap_ui, skybox_import, light_import, light_add,
    lightmap_import, prop_lighting, vertexlit_material, cubemap_nodes, dynamic_shadows,
)


def menu_func_import(self, context):
    self.layout.operator(
        IMPORT_OT_tf2_bsp_faces_lightmaps.bl_idname,
        text="TF2 BSP Faces + Lightmaps + Displacements (.bsp)",
    )
    self.layout.operator('sbsp.browse_mounted_maps', text='Source Game: Browse Mounted Maps')
    self.layout.operator(IMPORT_OT_sfm_session.bl_idname, text='Source Filmmaker Session ASCII (.dmx)')


def menu_func_export(self, context):
    self.layout.operator(
        TF2_OT_export_lightmaps_to_bsp.bl_idname,
        text="TF2 BSP Lightmaps -> BSP Copy (.bsp)",
    )



def register():
    register_preferences(IMPORT_OT_tf2_bsp_faces_lightmaps)
    for cls in _CLASSES:
        bpy.utils.register_class(cls)
    map_browser.register(IMPORT_OT_tf2_bsp_faces_lightmaps)
    for component in _COMPONENTS:
        component.register()
    bpy.types.TOPBAR_MT_file_import.append(menu_func_import)
    bpy.types.TOPBAR_MT_file_export.append(menu_func_export)


def unregister():
    bpy.types.TOPBAR_MT_file_export.remove(menu_func_export)
    bpy.types.TOPBAR_MT_file_import.remove(menu_func_import)
    for component in reversed(_COMPONENTS):
        component.unregister()
    map_browser.unregister()
    for cls in reversed(_CLASSES):
        bpy.utils.unregister_class(cls)
    unregister_preferences()
