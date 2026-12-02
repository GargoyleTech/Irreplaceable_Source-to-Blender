"""Brush materials resolve BSP, loose, mounted and VPK assets in Blender.

Run with --background --factory-startup --python-exit-code 1 --python this_file.py.
"""
import importlib.util
import io
import json
import os
from pathlib import Path
import struct
import sys
import tempfile
from types import SimpleNamespace
import zipfile
import zlib

import bpy


ROOT = Path(__file__).resolve().parents[2] / 'addon'
if os.environ.get('SBSP_TEST_TMP'):
    tempfile.tempdir = os.environ['SBSP_TEST_TMP']
sys.path.insert(0, str(ROOT.parent))
spec = importlib.util.spec_from_file_location('sbsp_brush_mounts', ROOT / '__init__.py',
                                             submodule_search_locations=[str(ROOT)])
addon = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = addon
spec.loader.exec_module(addon)


def vtf(cubemap=False):
    header = bytearray(80)
    header[:4] = b'VTF\0'
    struct.pack_into('<3I', header, 4, 7, 2, len(header))
    struct.pack_into('<HHIH', header, 16, 4, 4, 0x6000 if cubemap else 0x2000, 1)
    if cubemap:
        struct.pack_into('<H', header, 26, 0xffff)
    struct.pack_into('<I', header, 52, 12)  # Source SDK IMAGE_FORMAT_BGRA8888
    header[56] = 1
    struct.pack_into('<i', header, 57, -1)
    struct.pack_into('<H', header, 63, 1)
    face = b''.join(bytes((32, 96, 192, 0 if x < 2 else 255))
                    for y in range(4) for x in range(4))
    return bytes(header) + face * (6 if cubemap else 1)


def make_vpk(path, files):
    grouped = {}
    for name, data in files.items():
        folder, filename = name.rsplit('/', 1)
        stem, extension = filename.rsplit('.', 1)
        grouped.setdefault(extension, {}).setdefault(folder, []).append((stem, data))
    tree, payload = bytearray(), bytearray()
    for extension, folders in grouped.items():
        tree.extend(extension.encode() + b'\0')
        for folder, entries in folders.items():
            tree.extend(folder.encode() + b'\0')
            for name, data in entries:
                tree.extend(name.encode() + b'\0')
                tree.extend(struct.pack('<IHHIIH', zlib.crc32(data), 0, 0x7fff,
                                        len(payload), len(data), 0xffff))
                payload.extend(data)
            tree.extend(b'\0')
        tree.extend(b'\0')
    tree.extend(b'\0')
    path.write_bytes(struct.pack('<III', 0x55aa1234, 1, len(tree)) + tree + payload)


def put(root, name, contents):
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(contents if isinstance(contents, bytes) else contents.encode())


def surface(name, material_name):
    mesh = bpy.data.meshes.new(name)
    mesh.from_pydata([(0, 0, 0), (1, 0, 0), (1, 1, 0), (0, 1, 0)], [], [(0, 1, 2, 3)])
    uv = mesh.uv_layers.new(name='material')
    for loop in mesh.loops:
        uv.data[loop.index].uv = mesh.vertices[loop.vertex_index].co[:2]
    material = bpy.data.materials.new(name)
    mesh.materials.append(material)
    obj = bpy.data.objects.new(name, mesh)
    bpy.context.scene.collection.objects.link(obj)
    obj['vmt_name'] = material_name
    return obj


bpy.ops.wm.read_factory_settings(use_empty=True)
with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as directory:
    root = Path(directory)
    game, mounted = root / 'tf', root / 'hl2'
    (game / 'materials').mkdir(parents=True)
    put(game, 'gameinfo.txt',
        '"GameInfo" { "FileSystem" { "SteamAppId" "440" "SearchPaths" '
        '{ "Game" "|gameinfo_path|." "Game" "|all_source_engine_paths|hl2" } } }')
    put(mounted, 'materials/fixture/mounted.vmt',
        'LightmappedGeneric { "$basetexture" "fixture/mounted" "$translucent" "1" }')
    put(mounted, 'materials/fixture/mounted.vtf', vtf())
    put(mounted, 'materials/fixture/base.vmt',
        'LightmappedGeneric { "$basetexture" "fixture/mounted" "$translucent" "1" }')
    put(mounted, 'materials/fixture/missing_cube.vmt',
        'LightmappedGeneric { "$basetexture" "fixture/mounted" "$translucent" "1" '
        '"$envmap" "fixture/missing_cube" "$envmapcontrast" "1" }')
    put(game, 'materials/fixture/packed.vmt', 'LightmappedGeneric { "$basetexture" "fixture/missing" }')
    put(game, 'materials/fixture/unlit.vmt',
        'UnlitGeneric { "$basetexture" "fixture/mounted" "$translucent" "1" "$nocull" "1" }')
    put(game, 'materials/fixture/detail.vtf', b'loose asset must not override the BSP')
    make_vpk(game / 'pak01_dir.vpk', {
        'materials/fixture/archive.vmt': (b'LightmappedGeneric { "$basetexture" "fixture/archive" "$alphatest" "1" '
                                          b'"$envmap" "fixture/reflection" "$envmapcontrast" "1" }'),
        'materials/fixture/archive.vtf': vtf(),
        'materials/fixture/reflection.vtf': vtf(cubemap=True),
    })
    pak = io.BytesIO()
    with zipfile.ZipFile(pak, 'w') as archive:
        archive.writestr('MATERIALS/FIXTURE/PACKED.VMT',
                         'Patch { include "fixture/unused/../base" insert { "$detail" "fixture/detail" } }')
        archive.writestr('materials/fixture/detail.vtf', vtf())
    document = SimpleNamespace(source_sha256='fixture', mode='HDR',
                               lump_bytes=lambda index: pak.getvalue() if index == 40 else b'')
    mounted_obj = surface('Mounted', 'FIXTURE/MOUNTED')
    duplicate = surface('Duplicate', 'fixture/mounted')
    packed_obj = surface('BSP patch', 'fixture/packed')
    archive_obj = surface('VPK', 'fixture/archive')
    unlit_obj = surface('Unlit', 'fixture/unlit')
    summary = addon.assets.texture_import.assign_vmt_textures_to_objects(game, [mounted_obj, duplicate, packed_obj, archive_obj, unlit_obj],
                                                   document=document)
    assert summary['objects'] == 5 and not summary['warnings'], summary
    mounted_material = mounted_obj.material_slots[0].material
    packed_material = packed_obj.material_slots[0].material
    archive_material = archive_obj.material_slots[0].material
    assert json.loads(mounted_material['sbsp_vmt_parameters'])['$translucent'] == '1'
    assert mounted_material['sbsp_base_image']['sbsp_texture_path'].startswith('game://')
    assert duplicate.material_slots[0].material['sbsp_base_image'] == mounted_material['sbsp_base_image']
    assert packed_material['sbsp_base_image'] == mounted_material['sbsp_base_image']
    assert packed_material['sbsp_vmt_texture_detail']['sbsp_texture_path'].startswith('bsp://fixture/')
    assert archive_material['sbsp_base_image']['sbsp_texture_path'].startswith('game://')
    assert json.loads(archive_material['sbsp_vmt_parameters'])['$alphatest'] == '1'
    assert archive_material.node_tree.nodes['$envmap'].type == 'EMISSION'
    assert all(archive_material[f'sbsp_vmt_texture_envmap_face{i}']['sbsp_cubemap_source'].endswith('reflection.vtf')
               for i in range(6))  # HDR mode falls back to the available LDR VPK.
    unlit_material = unlit_obj.material_slots[0].material
    assert unlit_material['sbsp_vmt_shader'] == 'unlitgeneric'
    assert json.loads(unlit_material['sbsp_vmt_parameters'])['$nocull'] == '1'
    assert unlit_material.node_tree.nodes.get('Source effect opacity')
    assert unlit_material.node_tree.nodes.get('Source unlit surface')
    assert not unlit_material.use_backface_culling
    for material in (mounted_material, packed_material, archive_material):
        image = material['sbsp_base_image']
        assert image.packed_file
        alpha = image.pixels[:][3::4]
        assert min(alpha) < 0.01 and max(alpha) > 0.99, (min(alpha), max(alpha))
        assert material.node_tree.nodes.get('Source opacity')
        assert material.node_tree.nodes['$basetexture'].outputs['Alpha'].is_linked

    # Callers without a BSP still get the selected game's mounted assets.
    without_pak = surface('No BSP', 'fixture/mounted')
    summary = addon.assets.texture_import.assign_vmt_textures_to_objects(game / 'materials', [without_pak])
    assert summary['objects'] == 1 and not summary['warnings'], summary
    assert without_pak.material_slots[0].material['sbsp_base_image'] == mounted_material['sbsp_base_image']

    # Missing cubemaps remain recoverable and retain the existing live reflection.
    missing = surface('Missing cubemap', 'fixture/missing_cube')
    summary = addon.assets.texture_import.assign_vmt_textures_to_objects(game, [missing], document=document)
    assert summary['objects'] == 1 and any('using scene reflections' in warning for warning in summary['warnings'])
    assert missing.material_slots[0].material.node_tree.nodes['$envmap'].type == 'BSDF_GLOSSY'

    # Render the mounted material so alpha is checked at the shader output too.
    for obj in (duplicate, packed_obj, archive_obj, unlit_obj, without_pak, missing):
        obj.hide_render = True
    scene = bpy.context.scene
    scene.render.engine = 'CYCLES'
    scene.cycles.device = 'CPU'
    scene.cycles.samples = 16
    scene.cycles.use_denoising = False
    scene.render.film_transparent = True
    scene.render.resolution_x = scene.render.resolution_y = 32
    scene.render.resolution_percentage = 100
    scene.render.image_settings.file_format = 'OPEN_EXR'
    scene.render.image_settings.color_mode = 'RGBA'
    scene.render.filepath = str(root / 'alpha.exr')
    camera_data = bpy.data.cameras.new('Camera')
    camera_data.type = 'ORTHO'
    camera_data.ortho_scale = 1
    camera = bpy.data.objects.new('Camera', camera_data)
    camera.location = (0.5, 0.5, 2)
    scene.collection.objects.link(camera)
    scene.camera = camera
    bpy.ops.render.render(write_still=True)
    rendered = bpy.data.images.load(scene.render.filepath, check_existing=False)
    pixels = rendered.pixels[:]
    left = pixels[(16 * 32 + 6) * 4 + 3]
    right = pixels[(16 * 32 + 26) * 4 + 3]
    assert left < 0.05 and right > 0.95, (left, right)
    bpy.data.images.remove(rendered)

print('SOURCE_BSP_BRUSH_MATERIAL_MOUNTS_OK', flush=True)
