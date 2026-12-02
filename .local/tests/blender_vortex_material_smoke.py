"""Real Lakeside vortex assets, rotating UVs, additive output and saved drivers.

blender --background --factory-startup --python-exit-code 1 --python this_file.py
  -- <game/tf folder> [artifact directory]
"""
from sys import path as _sys_path
from pathlib import Path as _Path
_sys_path.insert(0, str(_Path(__file__).resolve().parent))
from _support import game_path

import hashlib
import importlib
import json
import math
from pathlib import Path
import sys
import tempfile
import types

import bpy
import numpy as np
from bpy_extras.object_utils import world_to_camera_view

ROOT = Path(__file__).resolve().parents[2] / 'addon'
sys.path.insert(0, str(ROOT.parent))
package = types.ModuleType('source_bsp_vortex_test'); package.__path__ = [str(ROOT)]
sys.modules[package.__name__] = package
props = importlib.import_module(package.__name__ + '.models.prop_import')
materials = importlib.import_module(package.__name__ + '.materials.prop_material')
proxies = importlib.import_module(package.__name__ + '.materials.texture_proxies')
arguments = sys.argv[sys.argv.index('--') + 1:] if '--' in sys.argv else []
game = Path(arguments[0] if arguments else game_path('SFM_TF'))
artifacts = Path(arguments[1]) if len(arguments) > 1 else None
bpy.ops.wm.read_factory_settings(use_empty=True)
scene = bpy.context.scene
scene.render.engine = 'CYCLES'; scene.cycles.device = 'CPU'
scene.cycles.samples = 1; scene.cycles.use_denoising = False
scene.cycles.use_adaptive_sampling = False
scene.render.resolution_x = 800; scene.render.resolution_y = 400
scene.render.resolution_percentage = 100
scene.render.fps = 20; scene.render.fps_base = 1
paths = [*(game / 'materials/models/props_lakeside_event').glob('vortex*'),
         *(game / 'models/props_lakeside_event').glob('*vortex*')]
digests = {path: hashlib.sha256(path.read_bytes()).hexdigest() for path in paths if path.is_file()}
models = props._Models(game, True)
try:
    for name in ('vortex_lakeside', 'vortex_lakeside2'):
        record = models.model(f'models/props_lakeside_event/{name}.mdl')
        assert record['container'].objects, name
        for obj, plan in zip(record['container'].objects, record['plans']):
            assert obj.data.uv_layers.get('material'), name
            assert len(obj.material_slots) == len(plan[2]), name
        print('VORTEX_MODEL_OK', name)
    loaded = {}
    for name in ('vortex_lakeside', 'vortex_lakeside_b', 'vortex_lakeside2', 'wof_spiral'):
        material = models.material('models/props_lakeside_event/' + name, True)
        assert material.get('sbsp_prop_unlit') and material.get('sbsp_base_image'), models.warnings
        assert material['sbsp_base_image'].packed_file
        if name != 'vortex_lakeside2':
            assert material.node_tree.nodes.get('$basetexturetransform TextureTransform')
            assert len(material.node_tree.animation_data.drivers) == 1
        loaded[name] = material
    assert not models.warnings, models.warnings
finally:
    models.cleanup()

objects = []
for index, name in enumerate(('vortex_lakeside', 'vortex_lakeside_b')):
    bpy.ops.mesh.primitive_plane_add(size=2, location=(-1.2 + 2.4 * index, 0, 0))
    obj = bpy.context.object; obj.data.uv_layers[0].name = 'material'
    obj.data.materials.append(loaded[name])
    obj['sbsp_schema'] = 1; obj['sbsp_prop_index'] = index
    for attribute in ('SourcePropLighting', 'SourcePropBakedLighting'):
        layer = obj.data.color_attributes.new(name=attribute, type='FLOAT_COLOR', domain='POINT')
        layer.data.foreach_set('color', [0, 0, 0, 1] * len(layer.data))
    for mode in ('GAME', 'BAKED', 'BLENDER'):
        props.set_prop_preview(obj, mode)
        assert not obj.active_material.get('sbsp_use_game_lightmaps')
        assert not obj.active_material.get('sbsp_use_baked_vertex_lighting')
        assert obj.active_material.node_tree.nodes.get('Source additive blending')
    objects.append(obj)
bpy.ops.object.camera_add(location=(0, 0, 5))
camera = bpy.context.object; camera.data.type = 'ORTHO'; camera.data.ortho_scale = 5
scene.camera = camera
bpy.context.view_layer.update()


def render(path):
    scene.render.filepath = str(path)
    bpy.ops.render.render(write_still=True)
    result = bpy.data.images.load(str(path), check_existing=False)
    width, height = result.size
    pixels = np.empty(width * height * 4, dtype=np.float32)
    result.pixels.foreach_get(pixels)
    bpy.data.images.remove(result)
    return pixels.reshape(height, width, 4)


with tempfile.TemporaryDirectory(dir=ROOT) as directory:
    target = artifacts if artifacts else Path(directory)
    target.mkdir(parents=True, exist_ok=True)
    scene.render.image_settings.file_format = 'PNG'
    scene.frame_set(1)
    first = render(target / 'vortex-frame-001.png')
    scene.frame_set(181)
    second = render(target / 'vortex-frame-181.png')
    assert np.mean(np.abs(first[:, :, :3] - second[:, :, :3])) > 0.01
    if artifacts:
        bpy.ops.wm.save_as_mainfile(filepath=str(target / 'vortex-preview.blend'))

    # Probe actual shader UVs at a fixed point, independently of image sampling.
    probe = objects[0]
    for loop in probe.data.uv_layers['material'].data:
        loop.uv = (0.8, 0.65)
    material = loaded['vortex_lakeside']
    original_values = json.loads(material['sbsp_vmt_parameters'])
    base = material['sbsp_base_image']
    cases = [(1, 20, 1, {}), (451, 20, 1, {}), (-99, 20, 1, {}), (451, 40, 1.001, {}),
             (151, 20, 1, {'$center': '[0.2 0.7]', '$scale': '[1.5 0.6]',
                          '$translate': '[0.15 -0.05]'})]
    scene.render.image_settings.file_format = 'OPEN_EXR'; scene.render.image_settings.color_depth = '32'
    for frame, fps, fps_base, overrides in cases:
        values = {**original_values, **overrides}
        if '$scale' in overrides:
            values = json.loads(json.dumps(values))
            values['proxies'][1][1]['scalevar'] = '$scale'
        for _ in range(2):  # Rebuilds must remove their old clock driver.
            materials.build_prop_material(material, base, shader='unlitgeneric', parameters=values)
        assert not materials.material_warnings('unlitgeneric', values)
        assert len(material.node_tree.animation_data.drivers) == 1
        nodes, links = material.node_tree.nodes, material.node_tree.links
        emission = nodes['Source unlit surface']
        uv = nodes['$basetexture'].inputs['Vector'].links[0].from_socket
        positive = nodes.new('ShaderNodeVectorMath'); positive.operation = 'ADD'
        links.new(uv, positive.inputs[0]); positive.inputs[1].default_value = (2, 2, 1)
        links.new(positive.outputs[0], emission.inputs['Color'])
        output = next(node for node in nodes if node.type == 'OUTPUT_MATERIAL')
        links.new(emission.outputs[0], output.inputs['Surface'])
        scene.render.fps = fps; scene.render.fps_base = fps_base; scene.frame_set(frame)
        pixels = render(Path(directory) / 'vortex-uv.exr')
        center = (0.2, 0.7) if overrides else (0.5, 0.5)
        scale = (1.5, 0.6) if overrides else (1, 1)
        shift = (0.15, -0.05) if overrides else (0, 0)
        seconds = (frame - 1) * fps_base / fps
        angle = math.radians(-4 * seconds)
        x, y = ((0.8 - center[0]) * scale[0], (0.35 - center[1]) * scale[1])
        u = math.cos(angle) * x - math.sin(angle) * y + center[0] + shift[0]
        v = math.sin(angle) * x + math.cos(angle) * y + center[1] + shift[1]
        expected = (u + 2, 1 - v + 2, 1)
        point = world_to_camera_view(scene, camera, probe.location)
        actual = pixels[int(point.y * pixels.shape[0]), int(point.x * pixels.shape[1]), :3]
        np.testing.assert_allclose(actual, expected, rtol=0, atol=3e-6)

    # Restore the real shader before verifying persistence of the proxy chain.
    materials.build_prop_material(material, base, shader='unlitgeneric', parameters=original_values)
    scene.render.fps = 20; scene.render.fps_base = 1; scene.frame_set(1)
    name = material.name
    scene_path = Path(directory) / 'vortex-reload.blend'
    bpy.ops.wm.save_as_mainfile(filepath=str(scene_path))
    bpy.ops.wm.open_mainfile(filepath=str(scene_path))
    scene = bpy.context.scene; material = bpy.data.materials[name]
    scene.render.fps = 40; scene.frame_set(11)
    assert abs(material.node_tree.nodes[proxies.TIME_NODE].outputs[0].default_value - 0.25) < 1e-6
    assert material.node_tree.nodes.get('$basetexturetransform TextureTransform')
    assert len(material.node_tree.animation_data.drivers) == 1
    assert material['sbsp_base_image'].packed_file
    assert len(list(proxies.proxy_entries(json.loads(material['sbsp_vmt_parameters'])))) == 2
assert all(hashlib.sha256(path.read_bytes()).hexdigest() == digest for path, digest in digests.items())
print('SOURCE_BSP_VORTEX_MATERIAL_OK', '2 models; 4 materials; rendered UVs, motion and save/reload')
