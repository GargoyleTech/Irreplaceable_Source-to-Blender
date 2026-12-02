"""Resolve file import and browser defaults from Blender preferences."""
from ..assets.game_profiles import PROFILE_BY_CODE, discover_game


IMPORT_OPTIONS = (
    'lighting_mode', 'convert_to_meters', 'flip_lightmap_v', 'use_alt_texstring_mode',
    'auto_load_textures', 'emissive_materials_cast_light', 'load_lightmap_images',
    'use_lightmap_atlases', 'setup_lightmap_shadows', 'import_lights',
    'import_2d_skybox', 'import_3d_skybox', 'load_static_props',
    'load_prop_vertex_lighting', 'import_entities', 'import_decals', 'import_foliage',
)


def preferences(context):
    settings = getattr(context, 'preferences', None)
    addon = settings.addons.get(__package__.split('.')[0]) if settings else None
    return addon.preferences if addon else None


def apply_import_defaults(operator, context):
    """Fill unspecified operator arguments without overriding explicit choices."""
    defaults = preferences(context)
    if defaults is not None:
        for name in IMPORT_OPTIONS:
            if not operator.properties.is_property_set(name):
                setattr(operator, name, getattr(defaults, name))


def default_profile(context):
    return getattr(preferences(context), 'default_game_profile', 'TF2')


def profile_directory(context, code, *, scene_override=True):
    """Resolve a scene override, global preference, then Steam discovery."""
    profile = PROFILE_BY_CODE[code]
    if scene_override and context.scene:
        if directory := getattr(context.scene, profile.scene_field, ''):
            return directory
    return getattr(preferences(context), profile.preference, '') or discover_game(profile)


def default_game_directory(context):
    """Keep a file's explicitly selected asset root across reloads."""
    directory = getattr(context.scene, 'sbsp_materials_dir', '')
    return directory or profile_directory(context, default_profile(context))


def sfm_game_directory(context):
    """User-selected fallback for sessions outside an SFM installation."""
    return getattr(preferences(context), 'sfm_game_directory', '')
