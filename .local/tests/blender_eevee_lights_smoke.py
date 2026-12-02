"""Check renderer-specific light collections and a real Portal 2 spotlight."""
from dataclasses import replace
import importlib.util
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace

import bpy

from sys import path as _sys_path
from pathlib import Path as _Path
_sys_path.insert(0, str(_Path(__file__).resolve().parent))
from _support import game_path


ROOT = Path(__file__).resolve().parents[2] / 'addon'
tempfile.tempdir = str(ROOT)
spec = importlib.util.spec_from_file_location('sbsp_eevee_test', ROOT / '__init__.py',
                                             submodule_search_locations=[str(ROOT)])
addon = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = addon
spec.loader.exec_module(addon)
addon.register()
install = game_path('PORTAL2_INSTALL')
mount = addon.assets.game_mount.GameMount(install)
document = addon.bsp.bsp_lightmap_io.parse_document(
    mount.find('maps/sp_a2_triple_laser.bsp').data, 'sp_a2_triple_laser.bsp')
lights, _ = addon.lighting.light_data.lights_from_document(document)
spot = next(light for light in lights if light.kind == 'SPOT' and light.index == 24)
spot = replace(spot, origin=(0, 0, 256), direction=(0, 0, -1))
other_lights = [addon.lighting.light_data.SourceLight(kind, intensity=(1, 0.5, 0.25), index=100 + i)
                for i, kind in enumerate(('POINT', 'SURFACE', 'SUN'))]


def layer_for(view_layer, collection):
    return addon.lighting.light_import._layer_collection(view_layer.layer_collection, collection)


for engine in ('CYCLES', 'BLENDER_EEVEE'):
    bpy.ops.wm.read_factory_settings(use_empty=True)
    scene = bpy.context.scene
    scene.render.engine = engine
    scene.view_layers.new('Another view layer')
    summary = addon.lighting.light_import.import_source_lights(
        bpy.context, SimpleNamespace(path='spot.bsp'),
        {'import_id': 'spot-test', 'source_path': 'spot.bsp'}, parsed=([spot, *other_lights], []))
    cycles, eevee = summary['cycles_collection'], summary['eevee_collection']
    assert len(summary['objects']) == len(summary['eevee_objects']) == 4
    for layer in scene.view_layers:
        assert layer_for(layer, cycles).exclude == (engine == 'BLENDER_EEVEE')
        assert layer_for(layer, eevee).exclude == (engine == 'CYCLES')
    assert all(obj.data.node_tree.nodes.get('Source Light') for obj in summary['objects'])
    native = next(obj for obj in summary['eevee_objects'] if obj['sbsp_worldlight_index'] == 24)
    assert not native.data.node_tree.nodes.get('Source Light') and native.data.energy > 1
    assert native['sbsp_worldlight_index'] == 24
    assert {obj['sbsp_light_type']: obj.data.type for obj in summary['eevee_objects']} == {
        'SPOT': 'SPOT', 'POINT': 'POINT', 'SURFACE': 'SPOT', 'SUN': 'SUN'}
    # Changing the engine later must not override the user's collection choice.
    scene.render.engine = 'CYCLES' if engine == 'BLENDER_EEVEE' else 'BLENDER_EEVEE'
    assert layer_for(bpy.context.view_layer, cycles).exclude == (engine == 'BLENDER_EEVEE')
    assert layer_for(bpy.context.view_layer, eevee).exclude == (engine == 'CYCLES')

# Compare Eevee and Cycles on the same white receiver at the Eevee reference
# distance, then check that conversion to meters retains Eevee brightness.
scene.render.engine = 'BLENDER_EEVEE'
addon.lighting.light_import.set_light_collection_defaults(scene, cycles, eevee)
# Bake jobs temporarily use Cycles without losing the Eevee selections.
state = addon.baking.scene_state.BakeSceneState(bpy.context)
state.set(scene.render, 'engine', 'CYCLES')
state.use_cycles_lights()
assert not layer_for(bpy.context.view_layer, cycles).exclude
assert layer_for(bpy.context.view_layer, eevee).exclude
state.restore()
assert scene.render.engine == 'BLENDER_EEVEE'
assert layer_for(bpy.context.view_layer, cycles).exclude
assert not layer_for(bpy.context.view_layer, eevee).exclude
for obj in summary['eevee_objects']:
    if obj != native:
        obj.hide_render = True
for obj in summary['objects']:
    if obj['sbsp_worldlight_index'] != 24:
        obj.hide_render = True
scene.world = None
scene.eevee.taa_render_samples = 16
scene.render.resolution_x = scene.render.resolution_y = 16
scene.render.resolution_percentage = 100
scene.render.image_settings.file_format = 'OPEN_EXR'
scene.render.image_settings.color_depth = '32'
bpy.ops.mesh.primitive_plane_add(size=4)
receiver = bpy.context.object
receiver['sbsp_import_id'] = 'spot-test'
white = bpy.data.materials.new('White receiver')
white.node_tree.nodes.clear()
diffuse = white.node_tree.nodes.new('ShaderNodeBsdfDiffuse')
diffuse.inputs['Color'].default_value = (1, 1, 1, 1)
out = white.node_tree.nodes.new('ShaderNodeOutputMaterial')
white.node_tree.links.new(diffuse.outputs[0], out.inputs['Surface'])
receiver.data.materials.append(white)
camera_data = bpy.data.cameras.new('Camera'); camera_data.type = 'ORTHO'; camera_data.ortho_scale = 1
camera = bpy.data.objects.new('Camera', camera_data); camera.location = (0, 0, 500)
scene.collection.objects.link(camera); scene.camera = camera

with tempfile.TemporaryDirectory(dir=ROOT, ignore_cleanup_errors=True) as temporary:
    scene.render.filepath = str(Path(temporary) / 'spot.exr')
    def sample():
        bpy.ops.render.render(write_still=True)
        image = bpy.data.images.load(scene.render.filepath, check_existing=False)
        pixels = image.pixels[(8 * 16 + 8) * 4: (8 * 16 + 8) * 4 + 3]
        result = sum(pixels) / 3
        bpy.data.images.remove(image)
        return result

    native_value = sample()
    expected = sum(spot.intensity) / 3 * addon.lighting.light_data.distance_response(spot, 256)
    print('EEVEE_SOURCE_SPOT', native_value, expected, native.data.energy, flush=True)
    assert abs(native_value - expected) < expected * .2, (native_value, expected)
    root = addon.bsp.scene_setup.parent_import_to_meter_root(bpy.context, {'import_id': 'spot-test', 'source_path': 'spot.bsp'})
    root.scale = (.0254,) * 3
    camera_data.ortho_scale = .02
    bpy.context.view_layer.update()
    scaled_value = sample()
    print('EEVEE_SOURCE_SPOT_SCALED', scaled_value, native_value, flush=True)
    assert abs(scaled_value - native_value) < native_value * .2, (scaled_value, native_value)

    scene.render.engine = 'CYCLES'
    scene.cycles.device = 'CPU'; scene.cycles.samples = 16
    scene.cycles.use_denoising = False
    addon.lighting.light_import.set_light_collection_defaults(scene, cycles, eevee)
    cycles_value = sample()
    print('CYCLES_SOURCE_SPOT', cycles_value, expected, flush=True)
    assert abs(cycles_value - expected) < expected * .2, (cycles_value, expected)

addon.unregister()
print('SOURCE_BSP_EEVEE_LIGHTS_OK', flush=True)
