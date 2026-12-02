"""Blender file import for ASCII Source Filmmaker sessions."""
import bpy
from bpy.props import BoolProperty, StringProperty
from bpy.types import Operator
from bpy_extras.io_utils import ImportHelper

from .import_settings import sfm_game_directory


class IMPORT_OT_sfm_session(Operator, ImportHelper):
    """Import a Source Filmmaker session saved in ASCII DMX format"""
    bl_idname = "import_scene.sbsp_sfm_session"
    bl_label = "Source Filmmaker Session"
    bl_options = {'UNDO'}

    filename_ext = ".dmx"
    filter_glob: StringProperty(default="*.dmx", options={'HIDDEN'})
    import_cameras: BoolProperty(name="Import Cameras", default=True)
    import_models: BoolProperty(name="Import Models", default=True)
    import_lights: BoolProperty(name="Import Lights", default=True)
    import_sound: BoolProperty(name="Import Sound", default=True)
    import_overlays: BoolProperty(name="Import Overlays", default=True)
    import_map: BoolProperty(name="Import Referenced BSP", default=True,
                            description="Load the session's map when it is mounted and the session uses one map")
    convert_to_meters: BoolProperty(name="Convert Hammer units to meters", default=False)
    game_directory: StringProperty(
        name="Game Directory", subtype='DIR_PATH',
        description="Optional fallback game folder. Sessions inside an SFM install automatically use its mounts",
    )

    def draw(self, context):
        self.layout.prop(self, 'game_directory')
        self.layout.prop(self, 'import_cameras')
        self.layout.prop(self, 'import_models')
        self.layout.prop(self, 'import_lights')
        self.layout.prop(self, 'import_sound')
        self.layout.prop(self, 'import_overlays')
        self.layout.prop(self, 'import_map')
        self.layout.prop(self, 'convert_to_meters')

    def execute(self, context):
        from ..sfm import sfm_import
        try:
            result = sfm_import.import_session(
                context, self.filepath,
                import_cameras=self.import_cameras,
                import_models=self.import_models,
                import_lights=self.import_lights,
                import_sound=self.import_sound,
                import_overlays=self.import_overlays,
                import_map=self.import_map,
                convert_to_meters=self.convert_to_meters,
                game_directory=bpy.path.abspath(self.game_directory or sfm_game_directory(context)),
            )
        except Exception as exc:
            import traceback
            traceback.print_exc()
            self.report({'ERROR'}, f"Could not import SFM session: {exc}")
            return {'CANCELLED'}
        if result["warnings"]:
            self.report({'WARNING'}, f"SFM import: {len(result['warnings'])} notes; see the system console")
        else:
            self.report({'INFO'}, "Imported Source Filmmaker session")
        return {'FINISHED'}
