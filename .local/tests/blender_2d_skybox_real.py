"""Load and render real map skies in both available lighting modes.

Pass -- <game directory> <BSP> [<BSP> ...].
"""
import importlib.util
import os
from pathlib import Path
import sys
import tempfile

import bpy
import numpy as np
from mathutils import Vector

ROOT = Path(__file__).resolve().parents[2] / 'addon'
sys.path.insert(0, str(ROOT.parent))
spec = importlib.util.spec_from_file_location('sbsp_2d_real', ROOT / '__init__.py',
                                             submodule_search_locations=[str(ROOT)])
addon = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = addon
spec.loader.exec_module(addon)
bpy.ops.wm.read_factory_settings(use_empty=True)
scene = bpy.context.scene
scene.render.engine = 'CYCLES'
scene.cycles.samples = 4
scene.cycles.use_denoising = False
scene.render.resolution_x = scene.render.resolution_y = 1
scene.render.resolution_percentage = 100
scene.view_settings.view_transform = 'Standard'
camera_data = bpy.data.cameras.new('Sky test camera')
camera_data.type = 'ORTHO'
camera_data.ortho_scale = 0.001
camera = bpy.data.objects.new('Sky test camera', camera_data)
scene.collection.objects.link(camera)
scene.camera = camera
camera.rotation_euler = Vector((0, 0, 1)).to_track_quat('-Z', 'Y').to_euler()
args = sys.argv[sys.argv.index('--') + 1:]
game, paths = Path(args[0]), [Path(arg) for arg in args[1:]]
assert paths

with tempfile.TemporaryDirectory(dir=os.environ.get('SBSP_TEST_TMP'), ignore_cleanup_errors=True) as temporary:
    for path in paths:
        for mode in ('HDR', 'LDR'):
            try:
                document = addon.bsp.bsp_lightmap_io.read_document(path, mode)
            except ValueError:
                continue  # Some BSPs only have one compiled lighting mode.
            sky = addon.lighting.skybox_assets.sky_faces(document, game)
            assert sky['name'] and len(sky['faces']) == 6 and not sky['warnings'], (path, mode, sky['warnings'])
            group, warnings = addon.lighting.skybox_nodes.create_sky_group(sky, path.stem + mode)
            assert group and not warnings, (path, mode, warnings)
            for side in ('rt', 'lf', 'bk', 'ft', 'up', 'dn'):
                node = next(node for node in group.nodes if node.name.startswith('Sky ' + side.upper()))
                assert node.image and node.image.packed_file, (path, mode, side)
            addon.lighting.skybox_nodes.install_sky_world(bpy.context, group, {'import_id': 'real-sky-test'})
            scene.render.filepath = str(Path(temporary) / 'real-sky.exr')
            scene.render.image_settings.file_format = 'OPEN_EXR'
            scene.render.image_settings.color_mode = 'RGBA'
            scene.render.image_settings.color_depth = '32'
            bpy.ops.render.render(write_still=True)
            result = bpy.data.images.load(scene.render.filepath, check_existing=False)
            actual = np.asarray(result.pixels[:3])
            bpy.data.images.remove(result)
            assert np.isfinite(actual).all() and max(actual) > 0.001, (path, mode, actual)
            up = group.nodes['Sky UP'].image
            if up.get('sbsp_texture_encoding') == 'DECODED_SOURCE_RGBS' and not sky['faces']['up']['values'].get('$basetexturetransform'):
                width, height = up.size
                pixels = np.empty(width * height * 4, dtype=np.float32)
                up.pixels.foreach_get(pixels)
                pixels = pixels.reshape(height, width, 4)
                expected = pixels[height // 2 - 1:height // 2 + 1,
                                  width // 2 - 1:width // 2 + 1, :3].mean(axis=(0, 1))
                assert np.max(np.abs(actual - expected)) < 0.04, (actual, expected)
            print('REAL_2D_SKY_OK', path.name, mode, sky['name'],
                  {record['parameter'] for record in sky['faces'].values()}, tuple(actual), flush=True)

print('SOURCE_BSP_2D_SKY_REAL_OK', bpy.app.version_string, flush=True)
