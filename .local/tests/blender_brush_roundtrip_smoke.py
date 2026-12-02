"""Import a mixed BSP, bake brush lighting, save/reopen and export all passes.

Run in background Blender with --python-exit-code 1. Optional arguments after
-- are a real BSP and an output directory; game assets are always read only.
"""
import importlib.util
import math
from pathlib import Path
import struct
import sys
import tempfile
from types import SimpleNamespace
from unittest.mock import patch

import bpy
from mathutils import Vector

ROOT = Path(__file__).resolve().parents[2] / 'addon'
sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_bsp_lightmap_io import fixture

spec = importlib.util.spec_from_file_location('sbsp_roundtrip', ROOT / '__init__.py',
                                             submodule_search_locations=[str(ROOT)])
addon = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = addon
spec.loader.exec_module(addon)
addon.register()
from sbsp_roundtrip.baking import lightmap_bake as bake
from sbsp_roundtrip.lightmaps import lightmap_export as export
from sbsp_roundtrip.bsp import bsp_lightmap_io as storage
from sbsp_roundtrip.lightmaps import lightmap_data as data
from sbsp_roundtrip.lightmaps.lightmap_atlas import BAKED_ATLAS_KIND, baked_images, display_image


def mixed_fixture(mode='LDR', compressed=False):
    raw = bytearray(fixture(ldr=mode == 'LDR', hdr=mode == 'HDR', compressed=compressed))
    polygons = [((0, 0, 0), (6, 0, 0), (0, 4, 0)),
                ((10.2, .2, 0), (13.8, .2, 0), (13.8, 1.8, 0), (10.2, 1.8, 0)),
                ((20, 0, 0), (24, 0, 0), (24, 2, 0), (20, 2, 0)),
                ((0, 10, 0), (6, 10, 0), (6, 14, 0), (0, 14, 0)),
                ((40.75, 0, 0), (41, 0, 0), (41, 4, 0), (40.75, 4, 0)),
                ((50.15, .15, 0), (50.25, .15, 0), (50.25, .25, 0), (50.15, .25, 0)),
                ((61, 0, 0), (60.937501, 0, 0), (61, .0625, 0))]
    sizes = ((6, 4), (4, 2), (4, 2), (6, 4), (1, 4), (0, 0), (1, 1))
    lighting, faces, vertices, edges, surfedges, texinfos = bytearray(), [], [], [], [], []
    for index, (polygon, size) in enumerate(zip(polygons, sizes)):
        firstedge, firstvert = len(edges), len(vertices)
        vertices.extend(polygon)
        edges.extend((firstvert + i, firstvert + (i + 1) % len(polygon)) for i in range(len(polygon)))
        surfedges.extend(range(firstedge, len(edges)))
        styles = (0, 7, 255, 255) if index == 2 else (0, 255, 255, 255)
        if index == 3:
            offset = -1
        else:
            lighting.extend(bytes((31, 47, 63, 0)) * (2 if index == 2 else 1))
            offset = len(lighting)
            count = (size[0] + 1) * (size[1] + 1) * (4 if index in (0, 4) else 2 if index == 2 else 1)
            lighting.extend(bytes((31, 47, 63, 0)) * count)
        faces.append(struct.pack('<HBBihhhh4Bif2i2iiHHI',
                                 0, 0, 1, firstedge, len(polygon), index, -1, -1,
                                 *styles, offset, 12.0, 0, 0, *size, -1, 0, 0, 0))
        shift = {1: 10, 2: 20, 4: 40, 5: 50, 6: 60}.get(index, 0)
        texinfos.append(struct.pack('<16fii', 1, 0, 0, 0, 0, 1, 0, 0,
                                    1, 0, 0, -shift, 0, 1, 0, 0,
                                    0x800 if index in (0, 4) else 0x6 if index == 3 else 0, 0))
    payloads = {1: struct.pack('<4fi', 0, 0, 1, 0, 2),
                3: b''.join(struct.pack('<3f', *p) for p in vertices),
                6: b''.join(texinfos),
                12: b''.join(struct.pack('<2H', *edge) for edge in edges),
                13: struct.pack(f'<{len(surfedges)}i', *surfedges),
                58 if mode == 'HDR' else 7: b''.join(faces),
                53 if mode == 'HDR' else 8: bytes(lighting)}
    for index, payload in payloads.items():
        raw.extend(bytes(-len(raw) % 4))
        packed = storage.compress_lump(payload) if compressed else payload
        version = 1 if index in (7, 8, 53, 58) else 0
        struct.pack_into('<iiiI', raw, 8 + index * 16, len(raw), len(packed),
                         version, len(payload) if compressed else 0)
        raw.extend(packed)
    return bytes(raw)


def import_map(path, flip=False, atlases=True):
    bpy.ops.wm.read_factory_settings(use_empty=True)
    assert bpy.ops.import_scene.tf2_bsp_faces_lightmaps(
        filepath=str(path), auto_load_textures=False, load_static_props=False,
        import_lights=False, import_2d_skybox=False, import_3d_skybox=False,
        flip_lightmap_v=flip, use_lightmap_atlases=atlases,
        convert_to_meters=flip) == {'FINISHED'}
    scene = bpy.context.scene
    scene.sbsp_bake_samples = 8
    scene.sbsp_bake_bounces = 2
    sun = bpy.data.lights.new('Roundtrip sun', 'SUN')
    sun.energy = 1
    obj = bpy.data.objects.new(sun.name, sun)
    scene.collection.objects.link(obj)
    obj.rotation_euler = Vector((.8, .1, .6)).normalized().to_track_quat('Z', 'Y').to_euler()
    return scene


def expect_error(function, message):
    try:
        function()
    except ValueError as error:
        assert message in str(error), error
    else:
        raise AssertionError(f'Expected export rejection: {message}')


def synthetic_roundtrip(directory, mode, compressed, flip, atlases):
    path = directory / f'mixed_{mode}_{compressed}_{flip}_{atlases}.bsp'
    source_bytes = mixed_fixture(mode, compressed)
    path.write_bytes(source_bytes)
    scene = import_map(path, flip, atlases)
    doc = storage.read_document(path)
    import_id = scene['sbsp_import_id']
    receiver = bpy.data.objects['face_00000']
    ordinary = bpy.data.objects['face_00001']
    # A mixed selection must produce four images for bumped faces and one for
    # ordinary faces. Selecting lights is unnecessary in whole-map mode.
    receiver.select_set(True)
    ordinary.select_set(True)
    bpy.context.view_layer.objects.active = receiver
    assert len(bake.eligible_receivers(bpy.context, directional=True)) == 2
    targets, skipped = bake.map_brush_receivers(bpy.context)
    assert [o['sbsp_face_index'] for o in targets] == [0, 1, 4, 5, 6]
    assert skipped == {'light styles': 1, 'unlit/occluders': 1}, skipped
    settings = (scene.render.engine, scene.cycles.samples, scene.render.bake.margin)
    assert bpy.ops.sbsp.bake_lightmaps(directional=True, scope='IMPORT') == {'FINISHED'}
    job_id = scene['sbsp_job_id']
    images = list(baked_images(job_id=job_id))
    assert len(images) == 11
    pages = {display_image(image) for image in images}
    assert len(pages) == 4 and all(i.get('sbsp_kind') == BAKED_ATLAS_KIND for i in pages)
    assert all(i['sbsp_bake_raster_scale'] > 1 for i in images if i['sbsp_face_index'] in (4, 5))
    tiny_scale = next(i for i in images if i['sbsp_face_index'] == 6)['sbsp_bake_raster_scale']
    assert tiny_scale >= 16
    if not flip:
        assert tiny_scale == 64
    assert sum(i['sbsp_filled_luxels'] for i in images) > 0
    assert all(alpha == 1 for i in images for alpha in i.pixels[3::4])
    assert all(math.isfinite(v) and v >= 0 for i in images for v in i.pixels[:])
    assert (scene.render.engine, scene.cycles.samples, scene.render.bake.margin) == settings
    assert set(bpy.context.selected_objects) == {receiver, ordinary}
    assert export.collect_replacements(doc, import_id, 'ORIGINAL') == ({}, 7)

    # Exporting the latest job must choose its source even when an object from
    # another import becomes active before opening the file selector.
    other = bpy.data.objects.new('Other import', None)
    scene.collection.objects.link(other)
    other['sbsp_import_id'], other['sbsp_source_path'] = 'other-import', 'other.bsp'
    bpy.context.view_layer.objects.active = other
    operator = SimpleNamespace(image_source='BAKED',
        properties=SimpleNamespace(is_property_set=lambda name: False))
    with patch.object(export.ImportHelper, 'invoke', return_value={'FINISHED'}):
        export.TF2_OT_export_lightmaps_to_bsp.invoke(operator, bpy.context, None)
    assert operator.import_id == import_id and operator.filepath == str(path)
    assert operator.replacement_mode == 'RAW_RNM' and operator.lighting_mode == mode
    bpy.data.objects.remove(other, do_unlink=True)
    bpy.context.view_layer.objects.active = receiver

    def patches(pool=None, replacement='RAW_RNM'):
        return export.collect_replacements(doc, import_id, 'BAKED', replacement, job_id, images=pool)

    replacements, count = patches()
    assert count == 11 and len(replacements) == 11
    assert len(patches(replacement='BASE')[0]) == 5
    # Missing a whole brush's results is just as invalid as a missing RNM pass.
    expect_error(lambda: patches([i for i in images if i['sbsp_role'] != 'rnm1']), 'missing images')
    expect_error(lambda: patches([i for i in images if i['sbsp_lightofs'] != ordinary['sbsp_lightofs']]), 'missing images')
    before = tuple(receiver.data.vertices[0].co)
    receiver.data.vertices[0].co.x += .1
    expect_error(patches, 'changed after baking')
    receiver.data.vertices[0].co = before
    patches()
    receiver.location.z += 1
    expect_error(patches, 'changed after baking')
    receiver.location.z -= 1
    patches()
    uv = receiver.data.uv_layers['lightmap_atlas'].data[0]
    old_uv = tuple(uv.uv)
    uv.uv.x += .01
    expect_error(patches, 'changed after baking')
    receiver.data.uv_layers['lightmap_atlas'].data[0].uv = old_uv

    for i in pages:
        i.name = 'Renamed completed ' + i['sbsp_role']
    assert patches()[0] == replacements
    saved = directory / 'completed.blend'
    bpy.ops.wm.save_as_mainfile(filepath=str(saved))
    bpy.ops.wm.open_mainfile(filepath=str(saved))
    assert patches()[0] == replacements
    output, changed, count, _ = export.write_lightmaps_to_bsp_copy(
        path, import_id=import_id, image_source='BAKED', replacement_mode='RAW_RNM', job_id=job_id)
    checked = storage.read_document(output)
    assert changed == 11 and count == 11
    assert checked.lighting == data.patch_lightmap_blocks(doc.lighting, doc.layout, replacements)
    for key, expected in replacements.items():
        group = checked.layout[key[0]]
        start, length = group.range_for(key[1], key[2])
        assert checked.lighting[start:start + length] == expected
    # Animated groups and every unrelated lump retain their exact payload.
    animated = doc.layout[doc.faces[2]['lightofs']]
    assert checked.lighting[animated.allocation_start:animated.sample_end] == doc.lighting[animated.allocation_start:animated.sample_end]
    for index in range(64):
        if index != doc.lighting_lump_index:
            assert checked.lump_bytes(index) == doc.lump_bytes(index)
    assert path.read_bytes() == source_bytes
    print('BRUSH_ROUNDTRIP', mode, compressed, flip, atlases, changed, flush=True)


with tempfile.TemporaryDirectory() as temporary:
    directory = Path(temporary)
    for options in (('LDR', False, False, True), ('HDR', True, True, True),
                    ('LDR', True, True, False), ('HDR', False, False, False)):
        synthetic_roundtrip(directory, *options)

addon.unregister()
print('SOURCE_BSP_BRUSH_ROUNDTRIP_OK', bpy.app.version_string)
