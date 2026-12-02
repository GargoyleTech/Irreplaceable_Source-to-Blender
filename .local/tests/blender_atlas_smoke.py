"""Real render, four-pass bake, save/reload and byte-preserving atlas export."""
import importlib.util
import math
from pathlib import Path
import struct
import sys
import tempfile

import bpy
from bpy_extras.object_utils import world_to_camera_view
from mathutils import Vector

root = Path(__file__).resolve().parents[2] / 'addon'
sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_bsp_lightmap_io import fixture, face_bytes
spec = importlib.util.spec_from_file_location('sbsp_atlas_test', root / '__init__.py', submodule_search_locations=[str(root)])
addon = importlib.util.module_from_spec(spec); sys.modules[spec.name] = addon; spec.loader.exec_module(addon)
addon.register()
from sbsp_atlas_test.lightmaps import lightmap_atlas as atlas
from sbsp_atlas_test.lightmaps import lightmap_import as imp
from sbsp_atlas_test.bsp import bsp_lightmap_io as storage
from sbsp_atlas_test.lightmaps import lightmap_export as export
from sbsp_atlas_test.baking import lightmap_bake as bake

bpy.ops.wm.read_factory_settings(use_empty=True)
with tempfile.TemporaryDirectory() as tmp:
    directory = Path(tmp)
    # Two static bump-lit faces, separated by their original summary prefixes.
    raw = bytearray(fixture(bump=True, compressed=True))
    initial = storage.parse_document(raw)
    faces_blob = initial.lump_bytes(7) + face_bytes(lightofs=80)
    lighting = initial.lighting[:8] + bytes((255, 0, 0, 0))*16 + b'TAIL' + bytes(4) + bytes((0, 0, 255, 0))*16
    for index, payload in ((7, faces_blob), (8, lighting)):
        raw.extend(bytes((-len(raw)) % 4))
        encoded = storage.compress_lump(payload)
        struct.pack_into('<iiiI', raw, 8+16*index, len(raw), len(encoded), 1, len(payload))
        raw.extend(encoded)
    source = directory / 'atlas.bsp'; source.write_bytes(raw)
    doc = storage.read_document(source)
    meta = dict(import_id='atlas_fixture', source_sha256=doc.source_sha256,
                source_path=str(source), lighting_mode=doc.mode)
    faces = []
    for index, face in enumerate(doc.faces):
        x = index*1.2
        faces.append(dict(face, verts=[Vector((x-.5, -.5, 0)), Vector((x+.5, -.5, 0)),
                                       Vector((x+.5, .5, 0)), Vector((x-.5, .5, 0))],
                          lm_group=doc.layout[face['lightofs']], normal=(0, 0, 1), tex_name='fixture'))
    cache = {}
    entries = [(f['lm_group'], imp.face_metadata(f, doc.texinfos, meta)) for f in faces]
    atlas.create_atlases(entries, doc.lighting, cache, meta, page_size=32)
    texinfos = [dict(ti, **{k: Vector(ti[k]) for k in ('texU', 'texV', 'lmU', 'lmV')}) for ti in doc.texinfos]
    imp.create_face_objects_with_lightmaps(bpy.context, faces, texinfos, doc.lighting, cache, import_context=meta)
    scene = bpy.context.scene
    scene['sbsp_import_id'] = meta['import_id']; scene['sbsp_job_id'] = ''
    objects = sorted((o for o in scene.objects if o.type == 'MESH'), key=lambda o: o.name)
    assert objects[0].active_material == objects[1].active_material
    assert len(list(atlas.original_images())) == 8
    assert len([i for i in bpy.data.images if i.get('sbsp_kind') == atlas.ATLAS_KIND]) == 4
    for view in atlas.original_images():
        start, length = doc.layout[view['sbsp_lightofs']].range_for(view['sbsp_style_slot'], view['sbsp_role'])
        expected = imp.decode_rgbexp32_block(doc.lighting, start, *view.size)
        assert list(view.pixels[:]) == expected
    assert export.collect_replacements(doc, meta['import_id'], 'ORIGINAL') == ({}, 2)

    # Edit one face's ordinary samples. The other face and all directional
    # blocks must remain byte-identical on export.
    base = cache['images'][(8, 0, 'base')]
    x, y, w, h = cache['atlas_rects'][(8, 0)]
    pixels = list(base.pixels[:]); at = (y*32+x)*4
    pixels[at] = 2.0; base.pixels.foreach_set(pixels)
    patches, _ = export.collect_replacements(doc, meta['import_id'], 'ORIGINAL')
    assert set(patches) == {(8, 0, 'base')}
    changed = addon.lightmaps.lightmap_data.patch_lightmap_blocks(doc.lighting, doc.layout, patches)
    assert changed[24:] == doc.lighting[24:]
    pixels[at] = 1.0; base.pixels.foreach_set(pixels)

    # Paint unused texels bright green; deliberately extrapolate face UVs far
    # outside 0..1. Shader clamping must still sample only the face's tile.
    import numpy as np
    mask = np.ones((32, 32), bool)
    for rx, ry, rw, rh in cache['atlas_rects'].values():
        mask[ry-2:ry+rh+2, rx-2:rx+rw+2] = False
    page_pixels = np.asarray(base.pixels[:], np.float32).reshape(32, 32, 4)
    page_pixels[mask] = (0, 10, 0, 1)
    base.pixels.foreach_set(page_pixels.ravel())
    saved_uvs = {}
    for obj in objects:
        uv = obj.data.uv_layers['lightmap_display']
        saved_uvs[obj.name] = [tuple(loop.uv) for loop in uv.data]
        uv.data.foreach_set('uv', [-20, -20, 20, -20, 20, 20, -20, 20])
    scene.sbsp_lighting_preview = 'GAME'
    scene.render.engine = 'CYCLES'; scene.cycles.device = 'CPU'; scene.cycles.samples = 1
    scene.cycles.use_denoising = False; scene.cycles.use_adaptive_sampling = False
    scene.world = bpy.data.worlds.new('Black')
    scene.world.node_tree.nodes['Background'].inputs['Strength'].default_value = 0
    bpy.ops.object.camera_add(location=(.6, 0, 4))
    scene.camera = bpy.context.object; scene.camera.data.type = 'ORTHO'; scene.camera.data.ortho_scale = 2.5
    scene.render.resolution_x = 256; scene.render.resolution_y = 128; scene.render.resolution_percentage = 100
    scene.render.image_settings.file_format = 'OPEN_EXR'; scene.render.image_settings.color_depth = '32'
    scene.render.filepath = str(directory / 'clamp.exr')
    bpy.ops.render.render(write_still=True)
    rendered = bpy.data.images.load(scene.render.filepath)
    rgba = rendered.pixels[:]; width, height = rendered.size
    for index, obj in enumerate(objects):
        expected = (1, 0, 0) if index == 0 else (0, 0, 1)
        for dx, dy in ((0, 0), (-.4, -.4), (.4, .4), (-.4, .4), (.4, -.4)):
            pos = world_to_camera_view(scene, scene.camera, Vector((index*1.2+dx, dy, 0)))
            start = (int(pos.y*height)*width+int(pos.x*width))*4
            assert max(abs(a-b) for a, b in zip(rgba[start:start+3], expected)) < 2e-4
    for obj in objects:
        obj.data.uv_layers['lightmap_display'].data.foreach_set('uv', [v for uv in saved_uvs[obj.name] for v in uv])
    # Gutters/background are display storage, never source samples.
    assert export.collect_replacements(doc, meta['import_id'], 'ORIGINAL') == ({}, 2)
    for image in bpy.data.images:
        if image.get('sbsp_kind') == atlas.ATLAS_KIND:
            image.name = 'Renamed original atlas ' + image['sbsp_role']
            image.pack()
    bpy.ops.wm.save_as_mainfile(filepath=str(directory / 'atlas.blend'))
    bpy.ops.wm.open_mainfile(filepath=str(directory / 'atlas.blend'))
    assert export.collect_replacements(doc, meta['import_id'], 'ORIGINAL') == ({}, 2)
    for obj in bpy.context.selected_objects:
        obj.select_set(False)
    receiver = bpy.data.objects['face_00000']
    receiver.select_set(True); bpy.context.view_layer.objects.active = receiver
    assert bake.preview(bpy.context, 'ORIGINAL') == 1
    sun = bpy.data.lights.new('Bake sun', 'SUN'); sun.energy = 1
    bpy.context.scene.collection.objects.link(bpy.data.objects.new('Bake sun', sun))
    bpy.context.scene.sbsp_bake_samples = 1; bpy.context.scene.sbsp_bake_bounces = 1
    baked = bake.run_bake(bpy.context, directional=True)
    assert len(baked) == 4 and all(tuple(i.size) == (2, 2) for i in baked)
    assert all(math.isfinite(v) and v >= 0 for i in baked for v in i.pixels[:])
    assert any(v > .01 for v in baked[0].pixels[:3])
    assert export.collect_replacements(doc, meta['import_id'], 'ORIGINAL') == ({}, 2)
    replacements, count = export.collect_replacements(doc, meta['import_id'], 'BAKED', 'RAW_RNM', bpy.context.scene['sbsp_job_id'])
    assert count == 4 and len(replacements) == 4
    final = addon.lightmaps.lightmap_data.patch_lightmap_blocks(doc.lighting, doc.layout, replacements)
    assert final[72:] == doc.lighting[72:]
    output = storage.write_bsp_copy(doc, final)
    assert storage.read_document(output).lighting == final
    assert source.read_bytes() == bytes(raw)

    # Baked pages retain independent tiles and aligned RNM rectangles. Preview
    # must map face UVs into the new layout and clamp away painted background.
    objects = [bpy.data.objects[f'face_{index:05d}'] for index in range(2)]
    for obj in objects:
        obj.select_set(True)
    baked = bake.run_bake(bpy.context, directional=True)
    pages = {atlas.display_image(image) for image in baked}
    assert len(baked) == 8 and len(pages) == 4
    white = bpy.data.images.new('Baked preview white', width=1, height=1, float_buffer=True, is_data=True)
    white.pixels[:] = (1, 1, 1, 1)
    normal = bpy.data.images.new('Baked preview normal', width=1, height=1, float_buffer=True, is_data=True)
    normal.pixels[:] = (.5, .5, 1, 1)
    colors = ((1, 0, 0), (0, 0, 1))
    rects = {image['sbsp_face_index']: image.rect for image in baked if image['sbsp_role'] == 'base'}
    for page in pages:
        aw, ah = page.size
        values = np.empty((ah, aw, 4), np.float32)
        values[:] = (0, 10, 0, 1)
        for image in baked:
            if image.image != page:
                continue
            assert image.rect == rects[image['sbsp_face_index']]
            x, y, w, h = image.rect
            color = colors[image['sbsp_face_index']] if image['sbsp_role'] == 'base' else (.5, .5, .5)
            values[y:y+h, x:x+w] = (*color, 1)
        page.pixels.foreach_set(values.ravel())
        page.pack()
    saved_uvs = {}
    for obj in objects:
        obj.active_material['sbsp_base_image'] = white
        obj.active_material['sbsp_normal_image'] = normal
        uv = obj.data.uv_layers['lightmap_atlas']
        saved_uvs[obj.name] = [tuple(loop.uv) for loop in uv.data]
        uv.data.foreach_set('uv', [-20, -20, 20, -20, 20, 20, -20, 20])
    assert bake.preview(bpy.context, 'BAKED') == 2
    assert all(obj.active_material['sbsp_game_lightmap_path'] == 'RNM' for obj in objects)
    scene = bpy.context.scene
    scene.render.filepath = str(directory / 'baked_clamp.exr')
    bpy.ops.render.render(write_still=True)
    rendered = bpy.data.images.load(scene.render.filepath)
    rgba = rendered.pixels[:]; width, height = rendered.size
    for index, obj in enumerate(objects):
        for dx, dy in ((0, 0), (-.4, -.4), (.4, .4), (-.4, .4), (.4, -.4)):
            pos = world_to_camera_view(scene, scene.camera, Vector((index*1.2+dx, dy, 0)))
            start = (int(pos.y*height)*width+int(pos.x*width))*4
            assert max(abs(a-b) for a, b in zip(rgba[start:start+3], colors[index])) < 2e-4
        obj.data.uv_layers['lightmap_atlas'].data.foreach_set('uv', [v for uv in saved_uvs[obj.name] for v in uv])
    patches, count = export.collect_replacements(doc, meta['import_id'], 'BAKED', 'RAW_RNM', scene['sbsp_job_id'])
    assert count == 8
    for image in atlas.baked_images(job_id=scene['sbsp_job_id']):
        color = colors[image['sbsp_face_index']] if image['sbsp_role'] == 'base' else (.5, .5, .5)
        expected = addon.lightmaps.lightmap_data.encode_rgbexp32([*color, 1] * 4, 2, 2)
        assert patches[(image['sbsp_lightofs'], 0, image['sbsp_role'])] == expected
    bpy.ops.wm.save_as_mainfile(filepath=str(directory / 'baked_atlas.blend'))
    bpy.ops.wm.open_mainfile(filepath=str(directory / 'baked_atlas.blend'))
    assert export.collect_replacements(doc, meta['import_id'], 'BAKED', 'RAW_RNM', bpy.context.scene['sbsp_job_id'])[0] == patches

    # Animated styles keep their independent role blocks, including HDR and
    # signed exponents. Their edits remain prohibited by the export contract.
    from dataclasses import replace
    from sbsp_atlas_test.lightmaps.lightmap_data import LightmapGroup
    group = LightmapGroup(8, 2, 3, (0, 7), 4, (0,))
    multi_blob = bytes(8) + b''.join(bytes((20+b, 40+p, 100, 3 if p%2 else 254))
                                    for b in range(8) for p in range(6))
    multi_face = dict(doc.faces[0], lm_size=(1, 2), styles=(0, 7, 255, 255), lm_group=group, normal=(0, 0, 1))
    multi_meta = dict(meta, import_id='animated_atlas')
    props = imp.face_metadata(multi_face, doc.texinfos, multi_meta, flip_v=True)
    multi_cache = {}
    atlas.create_atlases([(group, props)], multi_blob, multi_cache, multi_meta, page_size=16)
    multi_doc = replace(doc, lighting=multi_blob, layout={8: group}, faces=[multi_face])
    views = list(atlas.original_images(import_id='animated_atlas'))
    assert len(views) == 8
    for view in views:
        start, _ = group.range_for(view['sbsp_style_slot'], view['sbsp_role'])
        expected = imp.decode_rgbexp32_block(multi_blob, start, 2, 3)
        assert list(view.pixels[:]) == list(np.asarray(expected, np.float32))
        assert view['sbsp_pixel_digest'] == imp.pixel_digest(view.pixels[:])
    assert export.collect_replacements(multi_doc, 'animated_atlas', 'ORIGINAL') == ({}, 2)
    edited = multi_cache['images'][(8, 1, 'base')]
    ex, ey, _, _ = multi_cache['atlas_rects'][(8, 1)]
    values = list(edited.pixels[:]); values[(ey*16+ex)*4] = 2
    edited.pixels.foreach_set(values)
    try:
        export.collect_replacements(multi_doc, 'animated_atlas', 'ORIGINAL')
    except ValueError as error:
        assert 'multiple light styles' in str(error)
    else:
        raise AssertionError('Animated atlas edits must be rejected')
addon.unregister()
print('SOURCE_BSP_ATLAS_SMOKE_OK', bpy.app.version_string)
