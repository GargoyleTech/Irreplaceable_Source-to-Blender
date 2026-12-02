"""Check BSP face planes, brush winding and per-corner UVs in Blender."""
import contextlib
import importlib.util
import io
import os
from pathlib import Path
import struct
import sys
import tempfile

import bpy
from mathutils import Vector


ROOT = Path(__file__).resolve().parents[2] / 'addon'
sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_bsp_lightmap_io import fixture

spec = importlib.util.spec_from_file_location('sbsp_brush_test', ROOT / '__init__.py',
                                             submodule_search_locations=[str(ROOT)])
addon = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = addon
spec.loader.exec_module(addon)


def source_fixture():
    """Two Source-clockwise faces and one already-correct Blender winding."""
    data = bytearray(fixture())

    def add(index, payload, version=0):
        data.extend(bytes(-len(data) % 4))
        offset = len(data)
        data.extend(payload)
        struct.pack_into('<iiiI', data, 8 + index * 16, offset, len(payload), version, 0)

    vertices = [(0, 0, 0), (0, 1, 0), (1, 1, 0), (1, 0, 0),
                (2, 0, 0), (3, 0, 0), (3, 1, 0), (2, 1, 0),
                (4, 0, 0), (5, 0, 0), (5, 1, 0), (4, 1, 0)]
    add(1, struct.pack('<4fi4fi', 0, 0, 1, 0, 2, 0, 0, -1, 0, 2))
    add(3, b''.join(struct.pack('<3f', *vertex) for vertex in vertices))
    edges = [(0, 0)] + [(4 * face + corner, 4 * face + (corner + 1) % 4)
                        for face in range(3) for corner in range(4)]
    add(12, b''.join(struct.pack('<HH', *edge) for edge in edges))
    add(13, struct.pack('<12i', *range(1, 13)))
    add(14, struct.pack('<9f3i', *(0,) * 9, 0, 0, 3))
    faces = []
    for index, plane in enumerate((0, 1, 0)):
        faces.append(struct.pack('<HBBihhhh4Bif2i2iiHHI',
                                 plane, plane & 1, 1, index * 4, 4, 0, -1, -1,
                                 255, 255, 255, 255, -1, 1.0, 0, 0, 1, 1,
                                 -1, 0, 0, 0))
    add(7, b''.join(faces), version=1)
    return bytes(data)


bpy.ops.wm.read_factory_settings(use_empty=True)
with tempfile.TemporaryDirectory(dir=os.environ.get('SBSP_TEST_TMP'), ignore_cleanup_errors=True) as temporary:
    path = Path(temporary) / 'brush-winding.bsp'
    path.write_bytes(source_fixture())
    document = addon.bsp.bsp_lightmap_io.read_document(str(path))
    with contextlib.redirect_stdout(io.StringIO()):
        faces, texinfos, lighting, _, _, _ = addon.bsp.bsp_io.parse_faces_and_lightmaps(str(path), document=document)
        addon.lightmaps.lightmap_import.create_face_objects_with_lightmaps(
            bpy.context, faces, texinfos, lighting,
            lm_cache={'load_lightmap_images': False},
            import_context={'import_id': 'brush-normals', 'source_sha256': document.source_sha256,
                            'source_path': str(path), 'lighting_mode': document.mode})

objects = {obj['sbsp_face_index']: obj for obj in bpy.context.scene.objects if obj.get('sbsp_import_id') == 'brush-normals'}
assert len(objects) == 3
for index, expected in enumerate(((0, 0, 1), (0, 0, -1), (0, 0, 1))):
    obj = objects[index]
    mesh = obj.data
    assert Vector(obj['sbsp_normal']).dot(Vector(expected)) > 0.999
    assert mesh.polygons[0].normal.dot(Vector(expected)) > 0.999
    assert tuple(mesh.polygons[0].vertices) == ((0, 3, 2, 1) if index < 2 else (0, 1, 2, 3))
    assert all((vertex.co - source).length < 1e-6 for vertex, source in zip(mesh.vertices, faces[index]['verts']))
    for loop in mesh.loops:
        point = mesh.vertices[loop.vertex_index].co
        material_uv = mesh.uv_layers['material'].data[loop.index].uv
        lightmap_uv = mesh.uv_layers['lightmap_atlas'].data[loop.index].uv
        assert (material_uv - Vector((point.x / 512, -point.y / 512))).length < 1e-6
        assert (lightmap_uv - Vector(((point.x + 0.5) / 2, (point.y + 0.5) / 2))).length < 1e-6
    assert len(addon.baking.lightmap_bake._world_basis(obj)) == 3

print('SOURCE_BSP_BRUSH_NORMALS_OK', bpy.app.version_string)
