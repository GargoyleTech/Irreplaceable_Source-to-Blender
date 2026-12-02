"""Parse a compressed official TF2 BSP and its compressed static-prop lump."""
from sys import path as _sys_path
from pathlib import Path as _Path
_sys_path.insert(0, str(_Path(__file__).resolve().parent))
from _support import game_path

import importlib.util
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2] / 'addon'
sys.path.insert(0, str(ROOT.parent))
arguments = sys.argv[sys.argv.index('--') + 1:] if '--' in sys.argv else []
game = Path(arguments[0] if arguments else game_path('TF2'))
spec = importlib.util.spec_from_file_location('sbsp_compressed_tf2', ROOT / '__init__.py',
                                             submodule_search_locations=[str(ROOT)])
addon = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = addon
spec.loader.exec_module(addon)
document = addon.bsp.bsp_lightmap_io.read_document(game / 'maps' / 'ctf_2fort.bsp')
assert document.lumps[7]['fourcc'] != bytes(4)
props = addon.models.prop_import.static_props(document)
assert len(props) > 2000
faces, texinfos, lighting, all_faces, disps, vertices = addon.bsp.bsp_io.parse_faces_and_lightmaps(
    document.path, document=document)
assert len(faces) > 10000 and len(all_faces) == len(document.faces)
assert texinfos and lighting and disps and vertices
print('SOURCE_BSP_TF2_COMPRESSED_OK', len(faces), len(props), flush=True)
