"""Check the real embedded Lumberyard window cubemap and material."""
import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile

import bpy

from sys import path as _sys_path
from pathlib import Path as _Path
_sys_path.insert(0, str(_Path(__file__).resolve().parent))
from _support import game_path
from mathutils import Vector


ROOT = Path(__file__).resolve().parents[2] / 'addon'
if os.environ.get('SBSP_TEST_TMP'):
    tempfile.tempdir = os.environ['SBSP_TEST_TMP']
sys.path.insert(0, str(ROOT.parent))
game = Path(game_path('SFM_TF'))
spec = importlib.util.spec_from_file_location('sbsp_lumberyard_cube', ROOT / '__init__.py',
                                             submodule_search_locations=[str(ROOT)])
addon = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = addon
spec.loader.exec_module(addon)
bpy.ops.wm.read_factory_settings(use_empty=True)
document = addon.bsp.bsp_lightmap_io.read_document(game / 'maps' / 'arena_lumberyard.bsp')
assets = addon.lighting.skybox_assets.MaterialAssets(document, game)
try:
    source = assets.find('maps/arena_lumberyard/c-1552_2480_320.hdr', '.vtf')
    assert source and source.source.startswith('bsp://')
    loader = addon.assets.vtf_texture.TextureLoader()
    images = loader.load_cubemap_bytes(source.data, source.source)
    assert len(images) == 6
    assert all(tuple(image.size) == (32, 32) and image.packed_file for image in images)
    assert all(image.colorspace_settings.name == 'Linear Rec.709' for image in images)
    assert images == loader.load_cubemap_bytes(source.data, source.source)
    _, _, hdr_mips = addon.assets.texture_data.stored_vtf_cubemap_mips(source.data, 'RGBA16161616F', 6)
    import struct
    for image, mips in zip(images, hdr_mips):
        # Top-first VTF pixels become Blender's bottom-first image rows.
        expected = struct.unpack_from('<4e', mips[0], (31 * 32) * 8)
        assert all(abs(a-b) < 1e-5 for a, b in zip(image.pixels[:3], expected[:3]))
    ldr = assets.find('maps/arena_lumberyard/c-1552_2480_320', '.vtf')
    ldr_images = loader.load_cubemap_bytes(ldr.data, ldr.source)
    _, _, ldr_mips = addon.assets.texture_data.stored_vtf_cubemap_mips(ldr.data, 'DXT1', 6)
    for image, mips in zip(ldr_images, ldr_mips):
        assert bytes(image.packed_file.data) == addon.assets.texture_data.wrap_dds(32, 32, 'DXT1', mips)
        assert image.colorspace_settings.name == 'sRGB'

    mesh = bpy.data.meshes.new('Window fixture')
    mesh.from_pydata([(0, 0, 0), (1, 0, 0), (1, 1, 0)], [], [(0, 1, 2)])
    material = bpy.data.materials.new('Window fixture')
    mesh.materials.append(material)
    obj = bpy.data.objects.new('Window fixture', mesh)
    bpy.context.scene.collection.objects.link(obj)
    obj['vmt_name'] = 'maps/arena_lumberyard/glass/glasswindow001c_-1552_2480_320'
    summary = addon.assets.texture_import.assign_vmt_textures_to_objects(game, [obj], document=document)
    assert summary['objects'] == 1 and not summary['warnings'], summary
    material = obj.material_slots[0].material
    values = json.loads(material['sbsp_vmt_parameters'])
    assert values['$envmapcontrast'] == '1' and values['$envmapsaturation'] == '.5'
    assert material.node_tree.nodes['$envmap'].type == 'EMISSION'
    assert material.node_tree.nodes.get('Source cubemap')
    assert all(material[f'sbsp_vmt_texture_envmap_face{i}']['sbsp_cubemap_source'] == source.source
               for i in range(6))

    # Compare this exact window material against the old live-mirror fallback
    # under a bright World. A black base isolates the reflection contribution.
    obj.hide_render = True
    scene = bpy.context.scene
    scene.render.engine = 'CYCLES'
    scene.cycles.device = 'CPU'
    scene.cycles.samples = 64
    scene.cycles.use_denoising = False
    scene.render.resolution_x = scene.render.resolution_y = 16
    scene.render.resolution_percentage = 100
    scene.render.image_settings.file_format = 'OPEN_EXR'
    scene.world = bpy.data.worlds.new('Bright test World')
    scene.world.node_tree.nodes['Background'].inputs['Color'].default_value = (1, 1, 1, 1)
    scene.world.node_tree.nodes['Background'].inputs['Strength'].default_value = 1
    quad = bpy.data.meshes.new('Reflection test')
    quad.from_pydata([(-1, 0, -1), (-1, 0, 1), (1, 0, 1), (1, 0, -1)], [], [(0, 1, 2, 3)])
    panel = bpy.data.objects.new('Reflection test', quad)
    scene.collection.objects.link(panel)
    camera_data = bpy.data.cameras.new('Camera')
    camera_data.type = 'ORTHO'
    camera_data.ortho_scale = 2
    camera = bpy.data.objects.new('Camera', camera_data)
    camera.location = (0, 3, 0)
    camera.rotation_euler = Vector((0, -1, 0)).to_track_quat('-Z', 'Y').to_euler()
    scene.collection.objects.link(camera)
    scene.camera = camera
    base = bpy.data.images.new('Black base', width=1, height=1, alpha=True, float_buffer=True)
    base.pixels[:] = (0, 0, 0, 1)
    base.update()
    baked = bpy.data.materials.new('Baked cubemap window')
    addon.lightmaps.lightmap_preview.build_material(baked, base, parameters=values,
        textures={f'$envmap_face{i}': material[f'sbsp_vmt_texture_envmap_face{i}'] for i in range(6)})
    mirror = bpy.data.materials.new('Previous live-mirror window')
    addon.lightmaps.lightmap_preview.build_material(mirror, base, parameters=values, textures={})
    quad.materials.append(baked)
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as directory:
        scene.render.filepath = str(Path(directory) / 'window.exr')

        def brightness(selected):
            quad.materials[0] = selected
            bpy.ops.render.render(write_still=True)
            rendered = bpy.data.images.load(scene.render.filepath, check_existing=False)
            pixels = rendered.pixels[:]
            value = sum(pixels[(y * 16 + x) * 4 + channel]
                        for y in range(6, 10) for x in range(6, 10) for channel in range(3)) / 48
            bpy.data.images.remove(rendered)
            return value

        baked_value, mirror_value = brightness(baked), brightness(mirror)
        assert 0 <= baked_value < mirror_value * 0.1, (baked_value, mirror_value)
        print('LUMBERYARD_WINDOW_REFLECTION', baked_value, mirror_value, flush=True)
finally:
    assets.close()
print('SOURCE_BSP_LUMBERYARD_CUBEMAP_OK', flush=True)
