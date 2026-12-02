"""Shared paths for development checks outside Blender's add-on loader."""
import os
import sys
import tempfile
from pathlib import Path
from types import ModuleType

REPO_ROOT = Path(__file__).resolve().parents[2]
ROOT = REPO_ROOT / 'addon'

if 'sbsp_unit' not in sys.modules:
    package = ModuleType('sbsp_unit')
    package.__path__ = [str(ROOT)]
    sys.modules['sbsp_unit'] = package


# Keep fixture output beside the tests, away from installed game files.
TEST_TMP = Path(os.environ.get('SBSP_TEST_TMP') or REPO_ROOT / '.local' / 'tmp')
TEST_TMP.mkdir(exist_ok=True, parents=True)
tempfile.tempdir = str(TEST_TMP)


def game_path(code):
    override = os.environ.get(f'SBSP_GAME_{code}')
    if override:
        return override
    from sbsp_unit.assets.game_profiles import PROFILE_BY_CODE, discover_game

    if code == 'SFM_TF':
        sfm = discover_game(PROFILE_BY_CODE['SFM'])
        return str(Path(sfm).parent / 'tf') if sfm else str(TEST_TMP / 'missing_sfm_tf')
    profile = code.removesuffix('_INSTALL')
    found = discover_game(PROFILE_BY_CODE[profile])
    if not found:
        return str(TEST_TMP / f'missing_{code.lower()}')
    return str(Path(found).parent) if code.endswith('_INSTALL') else found
