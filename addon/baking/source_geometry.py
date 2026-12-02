"""Resolve source BSPs and fingerprint imported receiver geometry."""
from array import array
import hashlib
import json

from ..assets.game_mount import GameMount
from ..bsp.bsp_lightmap_io import parse_document, read_document


def read_bake_source(owner):
    path = owner['sbsp_source_path']
    mode = owner['sbsp_lighting_mode']
    if path.startswith('game://'):
        asset = GameMount(owner['sbsp_game_directory']).find(owner['sbsp_mounted_map'])
        if asset is None:
            raise ValueError('The mounted source BSP is no longer available')
        document = parse_document(asset.data, path=path, lighting_mode=mode)
    else:
        document = read_document(path, mode)
    if document.source_sha256 != owner.get('sbsp_source_sha256'):
        raise ValueError('The source BSP changed since import; reimport before baking or exporting')
    return document


def geometry_digest(obj):
    """Record the actual receiver geometry, UVs and transform used by this bake."""
    digest = hashlib.sha256()
    values = [value for row in obj.matrix_world for value in row]
    values += [value for vertex in obj.data.vertices for value in vertex.co]
    uv = obj.data.uv_layers.get("lightmap_atlas")
    if uv is not None:
        values += [value for loop in uv.data for value in loop.uv]
    digest.update(array('f', values).tobytes())
    digest.update(json.dumps([list(p.vertices) for p in obj.data.polygons]).encode())
    digest.update(json.dumps([p.use_smooth for p in obj.data.polygons]).encode())
    digest.update(json.dumps([list(obj.get(key, ())) for key in
                             ('sbsp_normal', 'sbsp_tex_u', 'sbsp_tex_v')]).encode())
    return digest.hexdigest()
