"""Small generated Cycles bakes across Rec.709, Rec.2020 and ACEScg.

Run with --background --factory-startup --python-exit-code 1 --python this_file.py.
Checks individual/atlas storage, original byte preservation, packed reload,
working-space changes, Source gamut clipping and prop vertex measurements.
"""
import importlib
import math
from pathlib import Path
import struct
import sys
import tempfile
import types

import bpy
import numpy as np

ROOT = Path(__file__).resolve().parents[2] / 'addon'
sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_bsp_lightmap_io import fixture

package = types.ModuleType('sbsp_bake_color_test')
package.__path__ = [str(ROOT)]
sys.modules[package.__name__] = package


def module(name):
    return importlib.import_module(package.__name__ + '.' + name)


bake = module('baking.lightmap_bake')
vertex_bake = module('baking.vertex_light_bake')
storage = module('bsp.bsp_lightmap_io')
data = module('lightmaps.lightmap_data')
atlas = module('lightmaps.lightmap_atlas')
imp = module('lightmaps.lightmap_import')
export = module('lightmaps.lightmap_export')
colors = module('lightmaps.color_management')
textures = module('assets.vtf_texture')
sky = module('lighting.skybox_nodes')
preview = module('lightmaps.lightmap_preview')
bake_panels = importlib.import_module(package.__name__ + '.ui.bake_panels')
bake_panels.register()

SPACES = ('Linear Rec.709', 'Linear Rec.2020', 'ACEScg')
REFERENCE = {'Linear Rec.709': (1, .5, .25),
             'Linear Rec.2020': (.8028732, .5317076, .2842969),
             'ACEScg': (.7947034, .5317336, .2928542)}


def expect_error(function, message):
    try:
        function()
    except ValueError as error:
        assert message in str(error), error
    else:
        raise AssertionError('Expected rejection: ' + message)


with tempfile.TemporaryDirectory() as temporary:
    directory = Path(temporary)
    path = directory / 'colors.bsp'
    path.write_bytes(fixture(bump=True, size=(3, 3)))
    document = storage.read_document(path)
    for space in SPACES:
        for mode in ('atlas', 'individual', 'fallback'):
            if mode == 'fallback' and space != 'Linear Rec.2020':
                continue
            bpy.ops.wm.read_factory_settings(use_empty=True)
            bpy.ops.wm.set_working_color_space(working_space=space, convert_colors=False)
            scene = bpy.context.scene
            scene.sbsp_bake_samples = 1
            scene.sbsp_bake_denoise = False
            scene.sbsp_bake_bounces = 1
            scene.sbsp_bake_device = 'CPU'
            if mode == 'atlas':
                header = bytearray(80)
                header[:4] = b'VTF\0'
                struct.pack_into('<3I', header, 4, 7, 2, 80)
                struct.pack_into('<HHIH', header, 16, 4, 4, 0, 1)
                struct.pack_into('<i', header, 52, 24)
                header[56] = 1
                struct.pack_into('<i', header, 57, -1)
                struct.pack_into('<H', header, 63, 1)
                payload = bytes(header) + struct.pack('<4e', 8, 4, 2, .5) * 16
                hdr = textures.TextureLoader().load_bytes(payload, 'wide-hdr.vtf', 'base')
                hdr.use_fake_user = True
                np.testing.assert_allclose(hdr.pixels[:3], np.asarray(REFERENCE[space]) * 8,
                                           rtol=2e-6, atol=2e-6)
                assert hdr.pixels[3] == .5
                assert textures.TextureLoader().load_bytes(payload, 'wide-hdr.vtf', 'base') == hdr
                encoded = bpy.data.images.new('RGB-scale data', width=1, height=1,
                                              float_buffer=True, is_data=True)
                encoded.pixels[:] = (.25, .125, .0625, .5)
                rgbm = sky._decode_rgbm(encoded)
                np.testing.assert_allclose(rgbm.pixels[:3], REFERENCE[space], rtol=2e-6, atol=2e-6)
                rgbm.use_fake_user = True
                hdr_names = hdr.name, rgbm.name
                # Different directional RGB ratios expose correction performed
                # in the wrong gamut; a neutral/identical-direction fixture cannot.
                samples = np.asarray(((.8, .3, .2, 1), (.7, .1, .2, 1),
                                      (.1, .8, .3, 1), (.3, .2, .9, 1)), np.float32)
                inputs = []
                for rgba in samples:
                    image = bpy.data.images.new('RNM color probe', width=1, height=1, float_buffer=True)
                    colors.set_scene_linear_image(image)
                    image.pixels.foreach_set(colors.source_pixels_to_scene_linear(rgba))
                    inputs.append(image)
                corrected = preview.corrected_coefficients(inputs[0], inputs[1:])
                expected = samples[1:, :3] * samples[0, :3] / samples[1:, :3].mean(axis=0)
                for image, rgb in zip(corrected, expected):
                    np.testing.assert_allclose(colors.scene_linear_pixels_to_source(image.pixels[:])[:3],
                                               rgb, rtol=3e-6, atol=1e-6)
            meta = dict(import_id='fixture', source_sha256=document.source_sha256,
                        source_path=str(path), lighting_mode=document.mode)
            face = dict(document.faces[0], lm_group=document.layout[8], normal=(0, 0, 1))
            metadata = imp.face_metadata(face, document.texinfos, meta)
            cache = {}
            if mode != 'individual':
                atlas.create_atlases([(face['lm_group'], metadata)], document.lighting,
                                     cache, meta, page_size=16)
            original, material = imp.get_or_create_lightmap_material(
                face, document.lighting, cache, metadata)
            bpy.ops.mesh.primitive_plane_add(size=2)
            obj = bpy.context.object
            obj.name = 'color receiver'
            obj.data.uv_layers.active.name = 'lightmap_atlas'
            if mode == 'fallback':
                obj.data.uv_layers.active.data[0].uv.x = -.01
            for key, value in metadata.items():
                obj['sbsp_' + key] = value
            obj.data.materials.append(material)
            scene.world = bpy.data.worlds.new('black')
            scene.world.node_tree.nodes['Background'].inputs['Strength'].default_value = 0
            sun = bpy.data.lights.new('colored sun', 'SUN')
            sun.energy, sun.angle = 8, 0
            sun.color = colors.source_color((1, .5, .25))
            scene.collection.objects.link(bpy.data.objects.new(sun.name, sun))

            # Independent primaries reference, HDR, alpha and signed conversions.
            rgba = np.asarray((8, 4, 2, .37), np.float32)
            converted = colors.source_pixels_to_scene_linear(rgba)
            np.testing.assert_allclose(converted[:3], np.asarray(REFERENCE[space]) * 8,
                                       rtol=2e-6, atol=2e-6)
            assert converted[3] == rgba[3]
            np.testing.assert_allclose(colors.scene_linear_pixels_to_source(converted),
                                       rgba, rtol=2e-6, atol=2e-6)
            signed = (-1, .5, 2, .37)
            np.testing.assert_allclose(colors.scene_linear_pixels_to_source(
                colors.source_pixels_to_scene_linear(signed)), signed, rtol=2e-6, atol=2e-6)
            assert export.collect_replacements(document, 'fixture', 'ORIGINAL') == ({}, 1)
            for view in atlas.original_images(import_id='fixture'):
                start, _ = document.layout[8].range_for(0, view['sbsp_role'])
                np.testing.assert_allclose(export._export_pixels(view, *view.size),
                    data.decode_rgbexp32_block(document.lighting, start, *view.size),
                    rtol=2e-6, atol=1e-7)

            images = bake.run_bake(bpy.context, directional=True, batch=mode != 'individual')
            job_id = scene['sbsp_job_id']
            patches, count = export.collect_replacements(document, 'fixture', 'BAKED',
                                                          'RAW_RNM', job_id)
            assert count == 4
            by_role = {image['sbsp_role']: atlas.display_image(image) for image in images}
            coefficients = preview.corrected_coefficients(by_role['base'],
                tuple(by_role[role] for role in ('rnm0', 'rnm1', 'rnm2')))
            coefficient_pixels = {}
            for coefficient in coefficients:
                coefficient.use_fake_user = True
                assert coefficient.colorspace_settings.name == space
                coefficient_pixels[coefficient.name] = colors.scene_linear_pixels_to_source(
                    coefficient.pixels[:])
            for image in images:
                cosine = 1 if image['sbsp_role'] == 'base' else 1 / math.sqrt(3)
                expected = np.asarray((8, 4, 2)) * cosine / math.pi
                actual = np.asarray(export._export_pixels(image, *image.size)).reshape(-1, 4)
                np.testing.assert_allclose(actual[:, :3], np.tile(expected, (len(actual), 1)),
                                           rtol=3e-4, atol=2e-5)
                assert atlas.display_image(image).colorspace_settings.name == space

            # Packed EXRs must keep the same Source RGB after reloading and
            # after Blender changes its float-buffer working-space primaries.
            saved = directory / 'completed.blend'
            bpy.ops.wm.save_as_mainfile(filepath=str(saved))
            bpy.ops.wm.open_mainfile(filepath=str(saved))
            for next_space in (*SPACES, space):
                bpy.ops.wm.set_working_color_space(working_space=next_space, convert_colors=True)
                assert export.collect_replacements(document, 'fixture', 'BAKED',
                                                    'RAW_RNM', job_id) == (patches, 4)
                assert export.collect_replacements(document, 'fixture', 'ORIGINAL') == ({}, 1)
                for name, expected in coefficient_pixels.items():
                    np.testing.assert_allclose(colors.scene_linear_pixels_to_source(
                        bpy.data.images[name].pixels[:]), expected, rtol=3e-6, atol=1e-6)
                if mode == 'atlas':
                    for name, scale in zip(hdr_names, (8, 1)):
                        np.testing.assert_allclose(bpy.data.images[name].pixels[:3],
                            np.asarray(REFERENCE[next_space]) * scale, rtol=3e-6, atol=2e-6)
                    assert textures.TextureLoader().load_bytes(payload, 'wide-hdr.vtf', 'base').name == hdr_names[0]

            # A wide-gamut red produces negative Rec.709 green/blue. Only export
            # clips those channels; HDR red and the stored working-space pixels survive.
            if space == 'Linear Rec.2020' and mode == 'individual':
                image = next(i for i in atlas.baked_images(job_id=job_id) if i['sbsp_role'] == 'base')
                del image['sbsp_color_encoding']
                expect_error(lambda: export._export_pixels(image, 4, 4), 'encoding')
                image['sbsp_color_encoding'] = colors.SCENE_LINEAR_ENCODING
                image.pixels[:] = [4, 0, 0, 1] * 16
                clipped, _ = export.collect_replacements(document, 'fixture', 'BAKED', 'BASE', job_id)
                decoded = data.decode_rgbexp32_block(clipped[(8, 0, 'base')], 0, 4, 4)
                assert decoded[0] > 4 and decoded[1:3] == [0, 0]
                assert tuple(image.pixels[:4]) == (4, 0, 0, 1)
                image.pack()

            # Vertex bakes remain scene linear, without a Source export transform.
            obj = bpy.data.objects['color receiver']
            obj['sbsp_prop_index'] = 0
            bpy.context.view_layer.objects.active = obj
            obj.select_set(True)
            bpy.data.lights['colored sun'].color = colors.source_color((1, .5, .25))
            vertex_job = vertex_bake.VertexBakeJob(bpy.context)
            try:
                while vertex_job.step():
                    pass
                values = vertex_job.staged[0][2].reshape(-1, 4)
                np.testing.assert_allclose(values[:, :3],
                    np.tile(np.asarray(REFERENCE[space]) * 8 / math.pi, (len(values), 1)),
                    rtol=3e-4, atol=2e-5)
            finally:
                vertex_job.close()

            # Reject working-space changes while results are still pending.
            for job_type in (bake.BakeJob, vertex_bake.VertexBakeJob):
                job = job_type(bpy.context)
                try:
                    target = 'ACEScg' if colors.working_space() != 'ACEScg' else 'Linear Rec.2020'
                    bpy.ops.wm.set_working_color_space(working_space=target, convert_colors=False)
                    expect_error(job.step, 'Working color space changed')
                finally:
                    job.close()
            print('SOURCE_BSP_BAKE_WORKING_SPACE_OK', space, mode, flush=True)

print('SOURCE_BSP_BAKE_WORKING_SPACES_OK', bpy.app.version_string)
