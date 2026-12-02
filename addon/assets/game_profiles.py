"""Game profiles shared by add-on preferences and the mounted-map browser."""
from dataclasses import dataclass

from .steam_paths import find_steam_game


@dataclass(frozen=True)
class GameProfile:
    code: str
    label: str
    number: int
    preference: str
    scene_field: str
    install_names: tuple = ()
    game_folder: str = ''
    marker: str = 'gameinfo.txt'


# Numeric IDs are stored in .blend files. Keep existing IDs stable.
PROFILES = (
    GameProfile('TF2', 'Team Fortress 2', 0, 'tf_materials_dir', 'sbsp_browser_tf2_directory',
                ('Team Fortress 2',), 'tf'),
    GameProfile('GMOD', "Garry's Mod", 1, 'gmod_game_directory', 'sbsp_browser_gmod_directory',
                ('GarrysMod',), 'garrysmod'),
    GameProfile('PORTAL2', 'Portal 2', 3, 'portal2_game_directory', 'sbsp_browser_portal2_directory',
                ('Portal 2',), 'portal2'),
    GameProfile('HL2', 'Half-Life 2', 4, 'hl2_game_directory', 'sbsp_browser_hl2_directory',
                ('Half-Life 2',), 'hl2'),
    GameProfile('BLACK_MESA', 'Black Mesa', 5, 'black_mesa_game_directory', 'sbsp_browser_black_mesa_directory',
                ('Black Mesa',), 'bms'),
    GameProfile('CSGO', 'CS:GO Legacy', 6, 'csgo_game_directory', 'sbsp_browser_csgo_directory',
                ('csgo legacy', 'Counter-Strike Global Offensive'), 'csgo'),
    GameProfile('SFM', 'Source Filmmaker', 7, 'sfm_game_directory', 'sbsp_browser_sfm_directory',
                ('SourceFilmmaker',), 'game/usermod'),
    GameProfile('CUSTOM', 'Custom Source Game', 2, 'custom_game_directory', 'sbsp_browser_custom_directory'),
)
PROFILE_BY_CODE = {profile.code: profile for profile in PROFILES}
PROFILE_ITEMS = tuple((profile.code, profile.label, f'Use {profile.label} asset mounts', 'NONE', profile.number)
                      for profile in PROFILES)


def discover_game(profile):
    if not profile.install_names:
        return ''
    path = find_steam_game(profile.install_names, profile.game_folder, marker=profile.marker)
    return str(path) if path else ''
