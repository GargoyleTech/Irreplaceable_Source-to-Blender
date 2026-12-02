"""Persistent game paths and import defaults in Blender Preferences."""
import bpy
from bpy.props import EnumProperty, StringProperty

from ..assets.game_profiles import PROFILES, PROFILE_ITEMS
from .import_settings import IMPORT_OPTIONS


class SBSP_AddonPreferences(bpy.types.AddonPreferences):
    bl_idname = __package__.split('.')[0]

    default_game_profile: EnumProperty(name='Default BSP Game', items=PROFILE_ITEMS, default='TF2')

    def draw(self, context):
        paths = self.layout.box()
        paths.label(text='Source Game Paths', icon='FILE_FOLDER')
        paths.prop(self, 'default_game_profile')
        paths.label(text='Leave a path empty to use Steam discovery.')
        for profile in PROFILES:
            paths.prop(self, profile.preference, text=profile.label)

        defaults = self.layout.box()
        defaults.label(text='BSP Import Defaults', icon='IMPORT')
        for setting in IMPORT_OPTIONS:
            defaults.prop(self, setting)


def register_preferences(import_operator):
    properties = SBSP_AddonPreferences.__annotations__
    for profile in PROFILES:
        properties[profile.preference] = StringProperty(
            name=profile.label, subtype='DIR_PATH',
            description=f'Game or mod folder for {profile.label}',
        )
    properties.update({name: import_operator.__annotations__[name] for name in IMPORT_OPTIONS})
    bpy.utils.register_class(SBSP_AddonPreferences)


def unregister_preferences():
    bpy.utils.unregister_class(SBSP_AddonPreferences)
