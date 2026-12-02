"""Run with Blender --background --factory-startup --python this_file.py.

Uses generated data only. Exercises a real CPU Cycles bake and transactional
cleanup; no game assets or interactive Blender session are touched.
"""
import importlib
import json
import math
from pathlib import Path
import sys
import types

import bpy
from mathutils import Vector

ROOT = Path(__file__).resolve().parents[2] / 'addon'
package = types.ModuleType("source_bsp_test")
package.__path__ = [str(ROOT)]
sys.modules[package.__name__] = package
bake = importlib.import_module("source_bsp_test.baking.lightmap_bake")
data = importlib.import_module("source_bsp_test.lightmaps.lightmap_data")


def metadata(item, role="base"):
    values = {"sbsp_schema": 1, "sbsp_source_sha256": "fixture", "sbsp_import_id": "fixture",
              "sbsp_source_path": "fixture.bsp", "sbsp_lighting_mode": "LDR", "sbsp_face_index": 0,
              "sbsp_lightofs": 4, "sbsp_width": 8, "sbsp_height": 8, "sbsp_style_id": 0,
              "sbsp_style_slot": 0, "sbsp_style_count": 1, "sbsp_role": role,
              "sbsp_kind": "original", "sbsp_units": "rgbexp32_normalized_255", "sbsp_flip_v": False}
    for key, value in values.items():
        item[key] = value


def average(image):
    pixels = list(image.pixels)
    # Interior only: imported BSP UV half-luxel borders are separate validation.
    values = [pixels[4 * (8*y+x)] for y in range(2, 6) for x in range(2, 6)]
    return float(sum(values) / len(values))


bpy.ops.wm.read_factory_settings(use_empty=True)
bake_panels = importlib.import_module(package.__name__ + '.ui.bake_panels')
bake_panels.register()
scene = bpy.context.scene
scene.sbsp_bake_samples = 32
scene.sbsp_bake_denoise = False
scene.sbsp_bake_bounces = 2
scene.render.engine = 'BLENDER_EEVEE'
scene.cycles.samples = 7
scene.render.bake.margin = 13
bpy.ops.mesh.primitive_plane_add(size=2)
obj = bpy.context.object
obj.name = "Source fixture receiver"
metadata(obj)
obj["sbsp_bump_lit"] = True
obj["sbsp_normal"] = (0.0, 0.0, 1.0)
obj["sbsp_tex_u"] = (1.0, 0.0, 0.0)
obj["sbsp_tex_v"] = (0.0, 1.0, 0.0)
obj.data.uv_layers.active.name = "lightmap_atlas"
originals = []
for role in bake.ROLES:
    image = bpy.data.images.new(role, width=8, height=8, float_buffer=True, alpha=True)
    image.pixels[:] = [100.0, 50.0, 25.0, 1.0] * 64
    metadata(image, role)
    originals.append(image)
preview = bake.preview_material(originals[0])
obj.data.materials.append(preview)
original_pixels = tuple(originals[0].pixels)
sun = bpy.data.lights.new("Sun", 'SUN')
sun.energy = 1.0
sun.angle = 0.0
light = bpy.data.objects.new("Sun", sun)
scene.collection.objects.link(light)
light.rotation_euler = Vector((0.8, 0.0, 0.6)).to_track_quat('Z', 'Y').to_euler()

irrelevant = bpy.data.objects.new('Unrelated selected object', None)
scene.collection.objects.link(irrelevant)
irrelevant.select_set(True)
images = bake.run_bake(bpy.context, directional=True)
assert len(images) == 4
assert all(image.get("sbsp_job_state") == "complete" for image in images)
assert tuple(originals[0].pixels) == original_pixels
assert scene.render.engine == 'BLENDER_EEVEE'
assert scene.cycles.samples == 7
assert scene.render.bake.margin == 13
assert obj.material_slots[0].material == preview
assert bpy.context.object == obj and set(bpy.context.selected_objects) == {obj, irrelevant}
assert '1 skipped' in scene['sbsp_bake_summary'], scene['sbsp_bake_summary']
assert json.loads(scene['sbsp_bake_skipped']) == {'other objects': 1}
bpy.data.objects.remove(irrelevant, do_unlink=True)
responses = {image["sbsp_role"]: average(image) for image in images}
assert responses["base"] > 0.1, responses
assert responses["rnm0"] > responses["rnm1"] * 1.5, responses
assert abs(responses["rnm1"] - responses["rnm2"]) < 0.03, responses
assert not [m for m in bpy.data.materials if m.name.startswith("Source LM temporary")]

# Changing imported preview energy cannot change transport lighting.
originals[0].pixels[:] = [0.001, 0.001, 0.001, 1.0] * 64
base_only = bake.run_bake(bpy.context)[0]
assert abs(average(base_only) - responses["base"]) < 1e-6

# Cancelling after preparation restores state and publishes no partial results.
last_job = scene["sbsp_job_id"]
image_count = len(bpy.data.images)
job = bake.BakeJob(bpy.context, directional=True)
assert bake.is_bake_active(scene)
assert job.step()
assert len(bpy.data.images) == image_count + 1
transport = obj.material_slots[0].material
scene.sbsp_lighting_preview = 'GAME'
assert obj.material_slots[0].material == transport
job.close()
assert not bake.is_bake_active(scene)
assert scene["sbsp_job_id"] == last_job
assert len(bpy.data.images) == image_count
assert obj.material_slots[0].material == preview
assert scene.render.engine == 'BLENDER_EEVEE'
assert obj.material_slots[0].material['sbsp_use_game_lightmaps'] is True

# Preview remains metadata-based after arbitrary names change.
bake.display_image(base_only).name = "renamed lightmap"
unbaked = obj.copy()
unbaked.name = 'Selected brush without applicable lightmaps'
unbaked['sbsp_lightofs'] = 123456
unbaked.hide_render = True
scene.collection.objects.link(unbaked)
unbaked.select_set(True)
assert bake.preview(bpy.context, 'BAKED') == 1
assert bake.preview(bpy.context, 'ORIGINAL') == 1
assert obj.material_slots[0].material['sbsp_use_game_lightmaps'] is True
assert len(obj.material_slots[0].material.node_tree.animation_data.drivers) == 1
bpy.data.objects.remove(unbaked, do_unlink=True)

# Check absolute cosine responses, colored light, rotated/mirrored texture axes,
# grazing incidence and geometric-hemisphere clipping on the actual Cycles build.
def average_rgb(image):
    pixels = list(image.pixels)
    return tuple(float(sum(pixels[4 * (8*y+x) + channel] for y in range(2, 6) for x in range(2, 6)) / 16)
                 for channel in range(3))


sun.color = (0.8, 0.4, 0.2)
calibration_errors = []
for tex_u, tex_v, directions in (
    ((1, 0, 0), (0, 1, 0), ((.8, 0, .6), (.999, 0, .01), (.8, 0, -.6))),
    ((0, 1, 0), (-1, 0, 0), ((.2, .9, .4),)),
    ((1, 0, 0), (0, -1, 0), ((-.3, .8, .5),)),
):
    obj['sbsp_tex_u'], obj['sbsp_tex_v'] = tex_u, tex_v
    normals = [Vector((0, 0, 1))] + [Vector(tex_u)*b[0] + Vector(tex_v)*b[1] + Vector((0, 0, b[2]))
                                     for b in data.RNM_BASIS]
    for incoming in directions:
        direction = Vector(incoming).normalized()
        light.rotation_euler = direction.to_track_quat('Z', 'Y').to_euler()
        measured = bake.run_bake(bpy.context, directional=True)
        for image, normal in zip(measured, normals):
            expected = tuple(max(normal.dot(direction), 0) / math.pi * color
                             if direction.z > 0 else 0 for color in sun.color)
            actual = average_rgb(image)
            error = max(abs(a-b) for a, b in zip(actual, expected))
            assert error < .003, (incoming, image['sbsp_role'], actual, expected)
            calibration_errors.append(error)
obj['sbsp_tex_u'], obj['sbsp_tex_v'] = (1, 0, 0), (0, 1, 0)
print('FOUR_PASS_COSINE_MAX_ERROR', max(calibration_errors))

# Colored secondary transport must reach all passes without the primary white
# receiver override bleaching the bounce surface. Custom transport colors must
# also remain independent when neutral materials are shared by the job.
sun.color = (1, 1, 1)
light.rotation_euler = Vector((-.8, 0, .6)).to_track_quat('Z', 'Y').to_euler()
wall_mesh = bpy.data.meshes.new('Colored bounce wall')
wall_mesh.from_pydata([(1, -2, 0), (1, -2, 3), (1, 2, 3), (1, 2, 0)], [], [(0, 1, 2, 3)])
wall = bpy.data.objects.new('Colored bounce wall', wall_mesh)
scene.collection.objects.link(wall)
wall['sbsp_schema'], wall['sbsp_kind'], wall['sbsp_lightofs'] = 1, 'occluder', -1
wall.sbsp_bake_use_reflectance = True
scene.sbsp_bake_samples = 256
scene.sbsp_bake_bounces = 3
wall.sbsp_bake_reflectance = (1, 0, 0)
red_bounce = {i['sbsp_role']: average_rgb(i) for i in bake.run_bake(bpy.context, directional=True)}
wall.sbsp_bake_reflectance = (0, 0, 1)
blue_bounce = {i['sbsp_role']: average_rgb(i) for i in bake.run_bake(bpy.context, directional=True)}
for role in ('base', 'rnm0'):
    assert red_bounce[role][0] > blue_bounce[role][0] + .01, (role, red_bounce, blue_bounce)
    assert blue_bounce[role][2] > red_bounce[role][2] + .01, (role, red_bounce, blue_bounce)
assert (red_bounce['rnm0'][0] - blue_bounce['rnm0'][0]
        > red_bounce['rnm1'][0] - blue_bounce['rnm1'][0]), (red_bounce, blue_bounce)
bpy.data.objects.remove(wall, do_unlink=True)
bpy.data.meshes.remove(wall_mesh)
scene.sbsp_bake_samples = 32
scene.sbsp_bake_bounces = 2
print('FOUR_PASS_COLORED_BOUNCE', json.dumps({'red': red_bounce, 'blue': blue_bounce}))

# Source's custom distance graph must also evaluate correctly along Cycles
# bake shadow rays, not only in camera renders.
source_lights = importlib.import_module('source_bsp_test.lighting.light_import')
source_data = importlib.import_module('source_bsp_test.lighting.light_data')
light.hide_render = True
source = source_data.SourceLight('POINT', origin=(0, 0, 10), intensity=(1, 1, 1))
custom = source_lights.create_source_light(source, scene.collection, {'import_id': 'bake-light'})
# Keep this comparison focused on the ideal point-light response.
custom.data.shadow_soft_size = 0.0
source_result = bake.run_bake(bpy.context)[0]
assert abs(average(source_result) - 1) < 0.02, average(source_result)
print('SOURCE_LIGHT_BAKE_RESPONSE', average(source_result))

# A receiver edit between passes aborts transactionally and leaves the previous
# completed job intact, instead of mixing measurements of different geometry.
last_job, image_count = scene['sbsp_job_id'], len(bpy.data.images)
job = bake.BakeJob(bpy.context, directional=True)
before = tuple(obj.data.vertices[0].co)
try:
    assert job.step()
    obj.data.vertices[0].co.x += .1
    try:
        job.step()
    except ValueError as error:
        assert 'changed during the bake' in str(error), error
    else:
        raise AssertionError('Changed receiver must abort the bake')
finally:
    obj.data.vertices[0].co = before
    job.close()
assert scene['sbsp_job_id'] == last_job and len(bpy.data.images) == image_count
assert not bake.is_bake_active(scene)

print("SOURCE_BSP_BAKE_SMOKE_OK " + json.dumps({"blender": bpy.app.version_string, "responses": responses}))
bake_panels.unregister()
