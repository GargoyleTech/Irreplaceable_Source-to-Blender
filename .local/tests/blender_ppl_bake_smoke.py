"""Tiny real Cycles PPL bakes, working-space changes and BSP/loose-file export.

Run --background --factory-startup --python-exit-code 1 --python this_file.py.
"""
import importlib
import io
import math
from pathlib import Path
import sys
import tempfile
import types
from unittest.mock import patch
import zipfile

import bpy
import numpy as np

ROOT = Path(__file__).resolve().parents[2] / 'addon'
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_ppl_data import map_fixture, two_lod_model

package = types.ModuleType('sbsp_ppl_test')
package.__path__ = [str(ROOT)]
sys.modules[package.__name__] = package
def module(name):
    return importlib.import_module(package.__name__ + '.' + name)

bake = module('baking.prop_lightmap_bake')
shaders = module('baking.bake_materials')
export = module('baking.prop_lightmap_export')
lighting = module('models.prop_lighting')
vertex = module('materials.vertexlit_material')
props = module('models.prop_import')
colors = module('lightmaps.color_management')
storage = module('bsp.bsp_lightmap_io')
data = module('models.prop_data')
module('baking.lightmap_bake').register()
module('ui.prop_lightmap_ui').register()
lighting.register()


def expect_error(fn, match):
    try:
        fn()
    except ValueError as error:
        assert match in str(error), error
    else:
        raise AssertionError('Expected ' + match)


with tempfile.TemporaryDirectory(prefix='sbsp_ppl_test_') as directory:
    path = Path(directory) / 'source.bsp'
    original = map_fixture(prop_count=2)
    path.write_bytes(original)
    baseline = None
    for space in ('Linear Rec.709', 'Linear Rec.2020'):
        bpy.ops.wm.read_factory_settings(use_empty=True)
        bpy.ops.wm.set_working_color_space(working_space=space, convert_colors=False)
        scene = bpy.context.scene
        scene.sbsp_bake_samples = 1
        scene.sbsp_bake_bounces = 1
        scene.sbsp_bake_device = 'CPU'
        scene.sbsp_ppl_bake_reuse_lod0 = False
        document = storage.read_document(path)
        context = dict(import_id='ppl-test', source_sha256=document.source_sha256,
                       source_path=str(path), lighting_mode=document.mode)
        parsed = module('models.mdl_mesh').parse_model(*two_lod_model())
        model = parsed.models[0]
        material = bpy.data.materials.new('prop material')
        with patch.object(shaders, 'install_bake_modes', return_value=False):
            vertex.build_vertex_material(material, parameters={})
        material['sbsp_vmt_parameters'] = '{}'
        mesh = bpy.data.meshes.new('prop mesh')
        mesh.from_pydata([v.position for v in model.vertices], [], model.faces)
        mesh.update()
        mesh.materials.append(material)
        for polygon in mesh.polygons:
            polygon.use_smooth = True
        uv = mesh.uv_layers.new(name='material')
        for loop in mesh.loops:
            u, v = model.vertices[loop.vertex_index].uv
            uv.data[loop.index].uv = (u, 1-v)
        mesh.normals_split_custom_set_from_vertices([v.normal for v in model.vertices])
        obj = bpy.data.objects.new('PPL receiver', mesh)
        scene.collection.objects.link(obj)
        obj.select_set(True)
        bpy.context.view_layer.objects.active = obj
        for key, value in context.items():
            obj['sbsp_' + key] = value
        for key, value in dict(sbsp_schema=1, sbsp_prop_index=0, sbsp_prop_model='models/props/test.mdl',
                               sbsp_prop_model_checksum='0000002a', sbsp_prop_model_part=0,
                               sbsp_prop_lightmap_status='MATCHED', sbsp_ppl_face_groups=list(model.face_groups)).items():
            obj[key] = value
        source_ppl = data.parse_ppl(bake.read_source_ppls(document)['texelslighting_0.ppl'])
        images = lighting.create_prop_lightmaps(source_ppl, {0: source_ppl.meshes[0]}, context, 0)
        lighting.assign_prop_lightmaps(obj, images, model.face_groups)
        source_image = images[0]
        source_bytes = bytes(source_image.packed_file.data)
        original_material = obj.active_material
        nodes = original_material.node_tree.nodes
        active_node = nodes.active
        assert not shaders.has_bake_modes(original_material)
        assert bpy.ops.sbsp.upgrade_bake_materials() == {'FINISHED'}
        assert obj.active_material == original_material and nodes.active == active_node
        assert shaders.has_bake_modes(original_material)
        node_count = len(nodes)
        assert bpy.ops.sbsp.upgrade_bake_materials() == {'FINISHED'} and len(nodes) == node_count
        scene.world = bpy.data.worlds.new('black')
        scene.world.node_tree.nodes['Background'].inputs['Strength'].default_value = 0
        sun = bpy.data.lights.new('colored sun', 'SUN')
        sun.energy, sun.angle = math.pi, 0
        sun.color = colors.source_color((1, .5, .25))
        scene.collection.objects.link(bpy.data.objects.new(sun.name, sun))
        bpy.context.view_layer.update()
        original_material = obj.active_material
        assert bake.bake_selected_prop_lightmaps(bpy.context) == 1
        assert scene.render.engine == 'BLENDER_EEVEE'
        assert obj.active_material != original_material
        assert bytes(source_image.packed_file.data) == source_bytes
        assert obj['sbsp_ppl_bake_groups'].to_list() == [0, 1]
        for group in (0, 1):
            image = obj[bake.IMAGE_PREFIX + str(group)]
            assert image.packed_file and image.colorspace_settings.name == space
            rgb = colors.scene_linear_pixels_to_source(image.pixels[:]).reshape(-1, 4)[:, :3]
            np.testing.assert_allclose(rgb, np.tile((1, .5, .25), (64, 1)), atol=3e-4)
        encoded = export.collect_ppl_replacements(document, 'ppl-test')['texelslighting_0.ppl']
        # Preview and export must ignore another selected prop without a PPL job.
        unbaked = obj.copy()
        unbaked.name = 'Selected prop without a PPL bake'
        unbaked['sbsp_prop_index'] = 99
        for key in list(unbaked.keys()):
            if key.startswith('sbsp_ppl_bake_'):
                del unbaked[key]
        unbaked.hide_render = True
        scene.collection.objects.link(unbaked)
        unbaked.select_set(True)
        assert bpy.ops.sbsp.preview_prop_lightmaps() == {'FINISHED'}
        if baseline is None:
            baseline = encoded
        else:
            assert encoded == baseline
        # Imported PPL colors convert after filtering/decoding, not before gamma.
        lighting.refresh_prop_lightmap_colors()
        columns = np.asarray([colors.source_color(axis) for axis in ((1, 0, 0), (0, 1, 0), (0, 0, 1))])
        nodes = obj.active_material.node_tree.nodes
        for row in range(3):
            np.testing.assert_allclose(nodes[f'Source prop lightmap Rec.709 row {row}'].inputs[1].default_value,
                                       columns[:, row], atol=1e-7)
        for mode in ('GAME', 'PPL', 'BAKED', 'BLENDER', 'PPL'):
            props.set_prop_preview(obj, mode)
            assert obj.active_material[vertex.BAKED_PROPERTY] == (mode == 'PPL')
        # Cancellation leaves the previous job, bindings and material intact.
        prior_job, prior_material = obj['sbsp_ppl_bake_job'], obj.active_material
        pending = bake.PropLightmapBakeJob(bpy.context)
        assert not pending.materials
        assert bpy.context.view_layer[shaders.BAKE_MODE_ATTRIBUTE] == shaders.RECEIVER_MODE
        pending.step()
        pending.close()
        assert shaders.BAKE_MODE_ATTRIBUTE not in bpy.context.view_layer
        assert obj['sbsp_ppl_bake_job'] == prior_job and obj.active_material == prior_material
        assert export.collect_ppl_replacements(document, 'ppl-test')['texelslighting_0.ppl'] == baseline
        obj.location.x += 1
        bpy.context.view_layer.update()
        expect_error(lambda: export.collect_ppl_replacements(document, 'ppl-test'), 'stale')
        obj.location.x -= 1
        bpy.context.view_layer.update()
        loose, count = export.export_selected_prop_lightmaps(bpy.context, str(Path(directory) / 'loose'))
        assert count == 1 and (Path(loose) / 'texelslighting_0.ppl').read_bytes() == baseline
        output, count = export.export_selected_prop_lightmaps(bpy.context, str(Path(directory) / 'copy.bsp'), bsp=True)
        copied = storage.read_document(output)
        assert copied.lighting == document.lighting
        with zipfile.ZipFile(io.BytesIO(copied.lump_bytes(40))) as archive:
            assert archive.read('texelslighting_0.ppl') == baseline
            assert archive.read('unrelated.txt') == b'keep unrelated bytes'
        assert path.read_bytes() == original
        expect_error(lambda: export.export_selected_prop_lightmaps(bpy.context, str(path), bsp=True), 'overwrite')
        # Packed EXR primaries survive saving, reopening and a working-space switch.
        blend = str(Path(directory) / 'ppl.blend')
        bpy.ops.wm.save_as_mainfile(filepath=blend)
        bpy.ops.wm.open_mainfile(filepath=blend)
        bpy.ops.wm.set_working_color_space(working_space='Linear Rec.2020' if space == 'Linear Rec.709' else 'Linear Rec.709',
                                          convert_colors=True)
        after_switch = export.collect_ppl_replacements(document, 'ppl-test')['texelslighting_0.ppl']
        assert after_switch == baseline, (space, data.parse_ppl(after_switch).meshes[0].mips[0][:4],
                                          data.parse_ppl(baseline).meshes[0].mips[0][:4])
        obj = bpy.data.objects['PPL receiver']
        pending = bake.PropLightmapBakeJob(bpy.context)
        bpy.ops.wm.set_working_color_space(working_space=space, convert_colors=True)
        expect_error(pending.step, 'Working color space changed')
        pending.close()
        print('PPL_COLOR_OK', space, flush=True)
    # An untouched block-compressed bodygroup must keep its encoded samples
    # when the file's shared format changes to BGRA8888.
    dxt_red = bytes((0, 248, 0, 0, 0, 0, 0, 0))
    mips = export._original_bgra(data.PplMesh(0, 4, 4, (dxt_red, dxt_red, dxt_red)), 'DXT1')
    assert mips == (bytes((0, 0, 255, 255))*16, bytes((0, 0, 255, 255))*4, bytes((0, 0, 255, 255)))
    # A spatially varying light exposes folded/distorted seam triangles. Whole
    # tile offsets must preserve the image; partial offsets must circularly shift it.
    scene = bpy.context.scene
    obj = bpy.data.objects['PPL receiver']
    bpy.data.lights['colored sun'].energy = 0
    point = bpy.data.lights.new('wrap gradient', 'POINT')
    point.energy, point.shadow_soft_size = 150, 0
    lamp = bpy.data.objects.new('wrap gradient', point)
    scene.collection.objects.link(lamp)
    lamp.location = (.7, .2, 1.5)
    original_uvs = np.array([loop.uv[:] for loop in obj.data.uv_layers['material'].data], np.float32)
    assert bake.bake_selected_prop_lightmaps(bpy.context) == 1
    reference = np.array(obj[bake.IMAGE_PREFIX + '0'].pixels[:]).reshape(8, 8, 4)
    assert reference[:, :, 0].max() - reference[:, :, 0].min() > .1
    for offset, count, shift in (((-3, 7), 1, (0, 0)), ((.25, -.5), 4, (-4, 2))):
        expected_uvs = original_uvs + offset
        obj.data.uv_layers['material'].data.foreach_set('uv', expected_uvs.ravel())
        job = bake.PropLightmapBakeJob(bpy.context)
        try:
            while job.step():
                pass
            assert job.bake_calls == 2 and job.atlas_calls == (count > 1)
            assert job.finish() == 1
        finally:
            job.close()
        image = obj[bake.IMAGE_PREFIX + '0']
        actual = np.array(image.pixels[:]).reshape(8, 8, 4)
        np.testing.assert_allclose(actual, np.roll(reference, shift, axis=(0, 1)), atol=2e-5)
        assert image['sbsp_ppl_uv_wrap'] and image['sbsp_ppl_uv_tile_count'] == count
        assert obj.active_material.node_tree.nodes['Source baked prop lightmap'].extension == 'REPEAT'
        np.testing.assert_allclose([loop.uv[:] for loop in obj.data.uv_layers['material'].data], expected_uvs)
        assert len(export.collect_ppl_replacements(document, 'ppl-test')) == 1
    # Two full tiles write overlapping PPL texels. Their mean must match the
    # original path even though each tile samples a different part of the prop.
    repeated = original_uvs * (2, 1)
    obj.data.uv_layers['material'].data.foreach_set('uv', repeated.ravel())
    assert bake.bake_selected_prop_lightmaps(bpy.context, batch=False) == 1
    separate = np.asarray(obj[bake.IMAGE_PREFIX + '0'].pixels[:])
    assert bake.bake_selected_prop_lightmaps(bpy.context) == 1
    np.testing.assert_allclose(obj[bake.IMAGE_PREFIX + '0'].pixels[:], separate, atol=2e-5)
    print('PPL_UV_WRAP_OK', flush=True)

    # Two transformed instances with identical UVs must keep their own
    # lighting in the atlas. Lower LODs still use individual bakes.
    obj.data.uv_layers['material'].data.foreach_set('uv', original_uvs.ravel())
    peer = bpy.data.objects['Selected prop without a PPL bake']
    peer.hide_render = False
    peer['sbsp_prop_index'] = 1
    peer.location.x = 3
    peer.rotation_euler.z = math.pi / 2
    peer.scale = (.5, .5, .5)
    assert bake.bake_selected_prop_lightmaps(bpy.context, batch=False) == 2
    individual = export.collect_ppl_replacements(document, 'ppl-test')
    assert individual['texelslighting_0.ppl'] != individual['texelslighting_1.ppl']
    job = bake.PropLightmapBakeJob(bpy.context)
    try:
        while job.step():
            pass
        assert job.atlas_calls == 1 and job.bake_calls == 3
        assert job.finish() == 2
    finally:
        job.close()
    assert export.collect_ppl_replacements(document, 'ppl-test') == individual
    print('PPL_ATLAS_OK', flush=True)

    # With denoising on, a bright prop must leave the neighboring dark
    # rectangle dark and both images must retain the original coverage.
    peer.rotation_euler.x = math.pi
    scene.sbsp_bake_samples = 64
    scene.sbsp_ppl_bake_denoise = True
    scene.cycles.use_adaptive_sampling = False
    scene.cycles.use_denoising = False
    job = bake.PropLightmapBakeJob(bpy.context)
    try:
        assert scene.cycles.use_adaptive_sampling and scene.cycles.use_denoising
        while job.step():
            pass
        assert job.atlas_calls == 1 and job.finish() == 2
    finally:
        job.close()
    assert not scene.cycles.use_adaptive_sampling and not scene.cycles.use_denoising
    bright = np.asarray(obj[bake.IMAGE_PREFIX + '0'].pixels[:]).reshape(-1, 4)
    dark = np.asarray(peer[bake.IMAGE_PREFIX + '0'].pixels[:]).reshape(-1, 4)
    assert bright[:, :3].max() > .1 and dark[:, :3].max() < .01
    assert (bright[:, 3] == 1).all() and (dark[:, 3] == 1).all()
    print('PPL_DENOISE_OK', flush=True)

    scene.sbsp_ppl_bake_denoise = False
    scene.sbsp_bake_samples = 1
    scene.sbsp_ppl_bake_reuse_lod0 = True
    job = bake.PropLightmapBakeJob(bpy.context)
    try:
        while job.step():
            pass
        assert job.bake_calls == 1 and job.finish() == 2
    finally:
        job.close()
    for owner in (obj, peer):
        assert list(owner[bake.REUSED_GROUPS]) == [1]
        assert bake.IMAGE_PREFIX + '1' not in owner
    for payload in export.collect_ppl_replacements(document, 'ppl-test').values():
        original_size, reused = data.parse_ppl(payload).meshes
        assert original_size.lod == 0 and reused.lod == 1 and original_size.mips == reused.mips
    print('PPL_LOD0_REUSE_OK', flush=True)
print('SOURCE_BSP_PPL_BAKE_OK', flush=True)
