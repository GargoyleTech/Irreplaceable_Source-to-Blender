"""Cycles response, BSP import and save/reload checks; no user scene changes.

Run in background with --factory-startup --python-exit-code 1.
Optional: -- <real BSP> <artifact directory>.
"""
import importlib.util
import math
from pathlib import Path
import sys
import tempfile

import bpy
from mathutils import Vector


ROOT = Path(__file__).resolve().parents[2] / 'addon'
spec = importlib.util.spec_from_file_location('sbsp_lights_test', ROOT / '__init__.py',
                                            submodule_search_locations=[str(ROOT)])
addon = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = addon
spec.loader.exec_module(addon)
from sbsp_lights_test.lighting.light_data import SourceLight, distance_response, angular_response
from sbsp_lights_test.lighting.light_import import create_source_light, import_source_lights


addon.register()
bpy.ops.object.select_all(action='SELECT')
bpy.ops.object.delete(use_global=False)
scene = bpy.context.scene
scene.render.engine = 'CYCLES'
scene.cycles.device = 'CPU'
scene.cycles.samples = 16
scene.cycles.use_denoising = False
scene.cycles.max_bounces = 0
scene.render.resolution_x = scene.render.resolution_y = 16
scene.render.resolution_percentage = 100
scene.world.node_tree.nodes['Background'].inputs['Strength'].default_value = 0
scene.view_settings.view_transform = 'Standard'

bpy.ops.mesh.primitive_plane_add(size=0.01)
receiver = bpy.context.object
material = bpy.data.materials.new('White Lambertian receiver')
material.node_tree.nodes.clear()
diffuse = material.node_tree.nodes.new('ShaderNodeBsdfDiffuse')
diffuse.inputs['Color'].default_value = (1, 1, 1, 1)
output = material.node_tree.nodes.new('ShaderNodeOutputMaterial')
material.node_tree.links.new(diffuse.outputs[0], output.inputs['Surface'])
receiver.data.materials.append(material)
camera_data = bpy.data.cameras.new('Measurement camera')
camera = bpy.data.objects.new('Measurement camera', camera_data)
scene.collection.objects.link(camera)
camera.location = (0, 0, 1)
camera_data.type = 'ORTHO'
camera_data.ortho_scale = 0.005
scene.camera = camera
collection = bpy.data.collections.new('Test lights')
scene.collection.children.link(collection)
meta = dict(import_id='light-smoke', lighting_mode='HDR', source_path='test.bsp', source_sha256='fixture')
light = SourceLight('POINT', origin=(0, 0, 10), intensity=(1, 0.5, 0.25), constant=1)
obj = create_source_light(light, collection, meta)
# These measurements compare against the ideal point-light equations.
obj.data.shadow_soft_size = 0.0
node = obj.data.node_tree.nodes['Source Light']


def measure():
    # Load a temporary linear EXR: background renders need not retain Render
    # Result pixel buffers in all Blender builds.
    with tempfile.TemporaryDirectory() as temporary:
        path = str(Path(temporary) / 'measurement.exr')
        scene.render.image_settings.file_format = 'OPEN_EXR'
        scene.render.image_settings.color_mode = 'RGBA'
        scene.render.image_settings.color_depth = '32'
        scene.render.filepath = path
        bpy.ops.render.render(write_still=True)
        image = bpy.data.images.load(path, check_existing=False)
        pixels = list(image.pixels[:])
        center = (8 * 16 + 8) * 4
        result = tuple(pixels[center:center + 3])
        bpy.data.images.remove(image)
        return result


for distance in (10, 20, 0.25):
    obj.location.z = distance
    measured = measure()
    print('POINT_RESPONSE', distance, measured)
    assert abs(measured[0] - 1) < 0.02, measured
    assert abs(measured[1] - 0.5) < 0.02, measured

# A local -Z light axis should remain correct after object rotation. Receiver
# points directly toward the light, isolating the emitter's angular response.
obj.location.z = 20
node.inputs['Spot'].default_value = 1
node.inputs['Inner Cone (degrees)'].default_value = 10
node.inputs['Outer Cone (degrees)'].default_value = 40
node.inputs['Exponent'].default_value = 2
light.kind, light.inner_cos, light.outer_cos, light.exponent = 'SPOT', math.cos(math.radians(10)), math.cos(math.radians(40)), 2
for angle in (0, 25, 45):
    obj.rotation_euler.y = math.radians(angle)
    measured = measure()[0]
    expected = angular_response(light, math.cos(math.radians(angle)))
    print('SPOT_RESPONSE', angle, measured, expected)
    assert abs(measured - expected) < 0.025, (angle, measured, expected)

for exponent in (0, 0.25, 1):
    obj.rotation_euler.y = math.radians(25)
    node.inputs['Exponent'].default_value = light.exponent = exponent
    assert abs(measure()[0] - angular_response(light, math.cos(math.radians(25)))) < 0.025

obj.rotation_euler.y = 0
node.inputs['Spot'].default_value = 0
node.inputs['Constant'].default_value = 0
node.inputs['Linear'].default_value = 0.01
obj.location.z = 20
assert abs(measure()[0] - 5.0) < 0.05
node.inputs['Linear'].default_value = 0
node.inputs['Quadratic'].default_value = 0.01
assert abs(measure()[0] - 0.25) < 0.01

# Compiled surface emitters add their own emitter cosine, independent of the
# receiver's Lambert cosine.
node.inputs['Quadratic'].default_value = 0
node.inputs['Surface Emitter'].default_value = 1
node.inputs['Source Intensity'].default_value = 400
obj.rotation_euler.y = math.radians(60)
assert abs(measure()[0] - 0.5) < 0.02
obj.location.z = 0.25
obj.rotation_euler.y = 0
node.inputs['Source Intensity'].default_value = 0.0625
assert abs(measure()[0] - 1) < 0.02
node.inputs['Surface Emitter'].default_value = 0
node.inputs['Source Intensity'].default_value = 1
obj.rotation_euler.y = 0
obj.location.z = 20

node.inputs['Constant'].default_value = 1
node.inputs['Quadratic'].default_value = 0
node.inputs['Fade Start'].default_value = 10
node.inputs['Fade End'].default_value = 30
assert abs(measure()[0] - 0.5) < 0.02
obj.location.z = 31
assert measure()[0] < 0.001

node.inputs['Constant'].default_value = 10
node.inputs['Linear'].default_value = 0.2
node.inputs['Quadratic'].default_value = -0.01
node.inputs['Falloff Cap Distance'].default_value = 10
node.inputs['Fade End'].default_value = 100
obj.location.z = 20
t = 8 / 9
expected = (t ** 3 * (t * (6 * t - 15) + 10)) / 11
assert abs(measure()[0] - expected) < 0.002

# Unit scale changes geometry distance without changing Source-unit response.
node.inputs['Fade End'].default_value = -1
node.inputs['Falloff Cap Distance'].default_value = 1.0e22
node.inputs['Linear'].default_value = 0.01
node.inputs['Quadratic'].default_value = 0
node.inputs['Constant'].default_value = 0
node.inputs['Source Units per Blender Unit'].default_value = 10
obj.location.z = 2
assert abs(measure()[0] - 5) < 0.05
bpy.data.objects.remove(obj, do_unlink=True)

sun = create_source_light(SourceLight('SUN', intensity=(1, 1, 1)), collection, meta)
assert abs(measure()[0] - 1) < 0.02

# Imported sky geometry must pass sunlight, while an unrelated opaque face
# still casts a shadow.
bpy.ops.mesh.primitive_plane_add(size=10, location=(0, 0, 2))
sky = bpy.context.object
sky.data.materials.append(material)
sky['sbsp_sky'], sky['sbsp_import_id'] = True, meta['import_id']
assert measure()[0] < 0.001
from types import SimpleNamespace
dummy_document = SimpleNamespace(path='sky-test.bsp')
import_source_lights(bpy.context, dummy_document, meta, parsed=([], []))
assert sky.visible_camera and not sky.visible_shadow
assert abs(measure()[0] - 1) < 0.02
bpy.data.objects.remove(sky, do_unlink=True)
bpy.data.objects.remove(sun, do_unlink=True)

# Sky ambient is an independently editable World group and preserves the old
# World datablock. Its white diffuse result should equal Source ambient.
from sbsp_lights_test.lighting.light_import import _ambient_world
old_world = scene.world
_ambient_world(bpy.context, [SourceLight('AMBIENT', intensity=(0.5, 0.25, 0.125))], meta)
ambient_result = measure()
assert abs(ambient_result[0] - 0.5) < 0.025, ambient_result
assert abs(ambient_result[1] - 0.25) < 0.025, ambient_result
scene.world = old_world

args = sys.argv[sys.argv.index('--') + 1:] if '--' in sys.argv else []
if args:
    document = addon.bsp.bsp_lightmap_io.read_document(args[0])
    original_world = scene.world
    summary = import_source_lights(bpy.context, document, meta)
    assert summary['objects']
    assert len(summary['objects']) == sum(obj.type == 'LIGHT' and obj.get('sbsp_light_engine') == 'CYCLES'
                                         for obj in scene.objects)
    assert len(summary['eevee_objects']) == len(summary['objects'])
    assert all(obj.data.node_tree.nodes.get('Source Light') or obj.data.node_tree.nodes.get('Source Projector')
               for obj in summary['objects'])
    assert all(obj.get('sbsp_light_source') == 'worldlight' or obj.get('sbsp_light_type') == 'PROJECTED'
               for obj in summary['objects'])
    if summary['ambient']:
        assert scene.world != original_world
        assert original_world.node_tree.nodes['Background'].inputs['Strength'].default_value == 0
    print('REAL_BSP_LIGHTS', len(summary['objects']), summary['ambient'], summary['warnings'])
    if len(args) > 1:
        artifact = Path(args[1])
        artifact.mkdir(parents=True, exist_ok=True)
        target = artifact / 'source_lights.blend'
        bpy.ops.wm.save_as_mainfile(filepath=str(target))
        count = len(summary['objects']) + len(summary['eevee_objects'])
        bpy.ops.wm.open_mainfile(filepath=str(target))
        assert sum(obj.type == 'LIGHT' for obj in bpy.context.scene.objects) == count
        assert all((obj.data.node_tree.nodes.get('Source Light') or
                    obj.data.node_tree.nodes.get('Source Projector')).node_tree
                   for obj in bpy.context.scene.objects
                   if obj.type == 'LIGHT' and obj.get('sbsp_light_engine') == 'CYCLES')

    previous_world = bpy.context.scene.world
    previous_count = sum(obj.type == 'LIGHT' for obj in bpy.context.scene.objects)
    result = bpy.ops.import_scene.tf2_bsp_faces_lightmaps(
        filepath=args[0], auto_load_textures=False, import_lights=False, load_static_props=False,
        import_2d_skybox=False)
    assert result == {'FINISHED'}
    assert bpy.context.scene.world == previous_world
    assert sum(obj.type == 'LIGHT' for obj in bpy.context.scene.objects) == previous_count
    imported_id = bpy.context.scene['sbsp_import_id']
    assert all(obj.visible_shadow for obj in bpy.context.scene.objects
               if obj.get('sbsp_import_id') == imported_id and obj.get('sbsp_sky'))

addon.unregister()
print('SOURCE_BSP_LIGHTS_SMOKE_OK', bpy.app.version_string)
