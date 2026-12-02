"""Browse BSPs in the selected Source game's loose and VPK search paths."""
import os

import bpy
from bpy.props import BoolProperty, CollectionProperty, EnumProperty, IntProperty, StringProperty

from ..assets.game_mount import GameMount, game_directory
from ..assets.game_profiles import PROFILES, PROFILE_BY_CODE, PROFILE_ITEMS
from .import_settings import IMPORT_OPTIONS, apply_import_defaults, default_profile, profile_directory


def _path_identity(value):
    if not value:
        return ''
    path = bpy.path.abspath(value)
    try:
        path = str(game_directory(path))
    except (ValueError, OSError):
        path = os.path.normpath(path)
    return os.path.normcase(path).casefold()


def _populate_maps(operator):
    operator.maps.clear()
    operator.active_index = 0
    operator.browser_error = ''
    if not operator.game_directory:
        operator.browser_error = 'Choose a game folder here or in the add-on preferences'
        return
    try:
        entries = GameMount(bpy.path.abspath(operator.game_directory)).maps()
        for entry in entries:
            item = operator.maps.add()
            item.path, item.source, item.archive = entry.path, entry.source, entry.archive
        if not entries:
            operator.browser_error = 'No BSP maps found in this game’s search paths'
    except (ValueError, OSError) as error:
        operator.browser_error = f'Unable to mount game: {error}'


def _profile_updated(operator, context):
    if not operator.browser_ready or not context or not context.scene:
        return
    scene = context.scene
    profile = operator.profile
    directory = profile_directory(context, profile)
    scene.sbsp_browser_profile = profile
    scene.sbsp_materials_dir = directory
    operator.browser_ready = False
    try:
        operator.game_directory = directory
        operator.search = ''
    finally:
        operator.browser_ready = True
    _populate_maps(operator)


def _directory_updated(operator, context):
    if not operator.browser_ready or not context or not context.scene:
        return
    scene = context.scene
    setattr(scene, PROFILE_BY_CODE[operator.profile].scene_field, operator.game_directory)
    scene.sbsp_materials_dir = operator.game_directory
    _populate_maps(operator)


class SBSP_PG_mounted_map(bpy.types.PropertyGroup):
    path: StringProperty()
    source: StringProperty()
    archive: bpy.props.BoolProperty()


class SBSP_UL_mounted_maps(bpy.types.UIList):
    def draw_item(self, context, layout, data, item, icon, active_data, active_propname, index):
        layout.label(text=item.path, icon='PACKAGE' if item.archive else 'FILE')

    def draw_filter(self, context, layout):
        layout.prop(self, 'filter_name', text='', icon='VIEWZOOM')

    def filter_items(self, context, data, propname):
        items = getattr(data, propname)
        queries = (data.search.casefold().strip(), self.filter_name.casefold().strip())
        flags = [self.bitflag_filter_item if all(query in item.path.casefold() for query in queries) else 0
                 for item in items]
        return flags, []


class SBSP_OT_browse_mounted_maps(bpy.types.Operator):
    """Find and import a map from the game's mounted folders and VPK archives"""
    bl_idname = 'sbsp.browse_mounted_maps'
    bl_label = 'Import Mounted Source Map'
    bl_options = {'REGISTER', 'UNDO'}

    maps: CollectionProperty(type=SBSP_PG_mounted_map, options={'SKIP_SAVE'})
    active_index: IntProperty(default=0, options={'SKIP_SAVE'})
    profile: EnumProperty(name='Game Profile', items=PROFILE_ITEMS, default='TF2', update=_profile_updated)
    game_directory: StringProperty(name='Game / Maps Folder', subtype='DIR_PATH',
                                   options={'SKIP_SAVE'}, update=_directory_updated)
    search: StringProperty(name='Search Maps', options={'SKIP_SAVE'})
    browser_error: StringProperty(options={'HIDDEN', 'SKIP_SAVE'})
    browser_ready: BoolProperty(options={'HIDDEN', 'SKIP_SAVE'})

    def invoke(self, context, event):
        scene = context.scene
        apply_import_defaults(self, context)
        profile = (scene.sbsp_browser_profile if scene.is_property_set('sbsp_browser_profile')
                   else default_profile(context))
        directory = profile_directory(context, profile)
        saved_path = scene.sbsp_materials_dir
        if saved_path and _path_identity(saved_path) != _path_identity(directory):
            saved_identity = _path_identity(saved_path)
            profile = next((p.code for p in PROFILES
                            if saved_identity == _path_identity(profile_directory(context, p.code))), 'CUSTOM')
            directory = saved_path
            setattr(scene, PROFILE_BY_CODE[profile].scene_field, directory)
        scene.sbsp_browser_profile = profile
        self.browser_ready = False
        self.profile = profile
        self.game_directory = directory
        self.browser_ready = True
        _populate_maps(self)
        return context.window_manager.invoke_props_dialog(self, width=720)

    def draw(self, context):
        layout = self.layout
        layout.prop(self, 'profile')
        layout.prop(self, 'game_directory')
        if self.browser_error:
            layout.label(text=self.browser_error, icon='ERROR')
        layout.label(text=f'{len(self.maps)} mounted maps')
        layout.prop(self, 'search', icon='VIEWZOOM')
        layout.template_list('SBSP_UL_mounted_maps', '', self, 'maps', self, 'active_index', rows=10)
        if 0 <= self.active_index < len(self.maps):
            entry = self.maps[self.active_index]
            layout.label(text='Selected: ' + entry.path)
            layout.label(text=('VPK: ' if entry.archive else 'File: ') + entry.source)
        options = layout.box()
        options.label(text='Import Options')
        for name in _IMPORT_OPTIONS:
            options.prop(self, name)

    def execute(self, context):
        apply_import_defaults(self, context)
        if not 0 <= self.active_index < len(self.maps):
            self.report({'ERROR'}, 'Select a map to import')
            return {'CANCELLED'}
        entry = self.maps[self.active_index]
        options = {name: getattr(self, name) for name in _IMPORT_OPTIONS}
        try:
            return bpy.ops.import_scene.tf2_bsp_faces_lightmaps(
                'EXEC_DEFAULT', mounted_map=entry.path, tf_materials_dir=self.game_directory, **options)
        except RuntimeError as error:
            self.report({'ERROR'}, str(error))
            return {'CANCELLED'}


_IMPORT_OPTIONS = IMPORT_OPTIONS
_CLASSES = (SBSP_PG_mounted_map, SBSP_UL_mounted_maps, SBSP_OT_browse_mounted_maps)


def register(import_operator):
    # Keep browser and file-import settings identical, including their defaults.
    SBSP_OT_browse_mounted_maps.__annotations__.update(
        {name: import_operator.__annotations__[name] for name in _IMPORT_OPTIONS})
    for cls in _CLASSES:
        bpy.utils.register_class(cls)
    bpy.types.Scene.sbsp_browser_profile = EnumProperty(name='Game Profile', items=PROFILE_ITEMS, default='TF2')
    for profile in PROFILES:
        setattr(bpy.types.Scene, profile.scene_field, StringProperty(name='Game / Maps Folder', subtype='DIR_PATH'))


def unregister():
    for name in ('sbsp_browser_profile', *(profile.scene_field for profile in PROFILES)):
        delattr(bpy.types.Scene, name)
    for cls in reversed(_CLASSES):
        bpy.utils.unregister_class(cls)
