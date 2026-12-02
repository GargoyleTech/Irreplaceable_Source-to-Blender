"""Merged atlas receivers must keep textured, colored secondary transport."""
import importlib.util
import json
from pathlib import Path
import sys
from unittest.mock import patch

import bpy
from mathutils import Vector

ROOT = Path(__file__).resolve().parents[2] / 'addon'
spec = importlib.util.spec_from_file_location('sbsp_batch_test', ROOT / '__init__.py',
                                             submodule_search_locations=[str(ROOT)])
addon = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = addon
spec.loader.exec_module(addon)
addon.register()
from sbsp_batch_test.baking import lightmap_bake as bake
from sbsp_batch_test.lightmaps import lightmap_preview as preview

bpy.ops.wm.read_factory_settings(use_empty=True)
scene = bpy.context.scene
scene.sbsp_bake_samples = 512
scene.sbsp_bake_denoise = False
scene.sbsp_bake_bounces = 3


def metadata(item, index, role='base'):
    values = dict(schema=1, source_sha256='batch-fixture', import_id='batch-fixture',
                  source_path='batch-fixture.bsp', lighting_mode='LDR', face_index=index,
                  lightofs=4 + index * 1028, width=8, height=8, style_id=0,
                  style_slot=0, style_count=1, role=role, kind='original',
                  units='rgbexp32_normalized_255', flip_v=False, bump_lit=True)
    for key, value in values.items():
        item['sbsp_' + key] = value


def texture(name, colors):
    image = bpy.data.images.new(name, width=len(colors), height=1, float_buffer=True, is_data=True)
    image.pixels[:] = [v for rgb in colors for v in (*rgb, 1)]
    return image


objects, source_materials, originals = [], [], []
for index, (vertices, normal, u_axis, v_axis, colors) in enumerate((
    ([(-1, -1, 0), (1, -1, 0), (1, 1, 0), (-1, 1, 0)], (0, 0, 1), (1, 0, 0), (0, 1, 0), [(0, 0, 1)]),
    ([(1, -2, 0), (1, -2, 3), (1, 2, 3), (1, 2, 0)], (-1, 0, 0), (0, 1, 0), (0, 0, 1), [(1, 0, 0), (0, 0, 1)]),
)):
    mesh = bpy.data.meshes.new(f'Receiver {index}')
    mesh.from_pydata(vertices, [], [(0, 1, 2, 3)])
    material_uv = mesh.uv_layers.new(name='material')
    material_uv.data.foreach_set('uv', [.25, .5] * 4)
    bake_uv = mesh.uv_layers.new(name='lightmap_atlas')
    bake_uv.data.foreach_set('uv', [0, 0, 1, 0, 1, 1, 0, 1])
    material_uv.active_render = True
    obj = bpy.data.objects.new(mesh.name, mesh)
    scene.collection.objects.link(obj)
    metadata(obj, index)
    obj['sbsp_normal'], obj['sbsp_tex_u'], obj['sbsp_tex_v'] = normal, u_axis, v_axis
    images = []
    for role in bake.ROLES:
        image = bpy.data.images.new(f'Original {index} {role}', width=8, height=8, float_buffer=True, is_data=True)
        image.pixels[:] = [1000, 1000, 1000, 1] * 64
        metadata(image, index, role)
        images.append(image)
        originals.append(image)
    material = bpy.data.materials.new(f'Textured surface {index}')
    albedo = texture(f'Albedo {index}', colors)
    preview.build_material(material, base=albedo, lightmap=images[0], mode='ORIGINAL')
    # Deliberately use implicit UVs for the albedo. Baking must not change the
    # render UV layer to lightmap space and turn the red wall half blue.
    node = next(n for n in material.node_tree.nodes if n.type == 'TEX_IMAGE' and n.image == albedo)
    for link in list(node.inputs['Vector'].links):
        material.node_tree.links.remove(link)
    node.interpolation = 'Closest'
    mesh.materials.append(material)
    source_materials.append(material)
    objects.append(obj)
    obj.select_set(True)
bpy.context.view_layer.objects.active = objects[0]
scene.sbsp_lighting_preview = 'GAME'
scene['sbsp_import_id'] = 'batch-fixture'
sun = bpy.data.lights.new('White sun', 'SUN'); sun.energy = 1; sun.angle = 0
light = bpy.data.objects.new(sun.name, sun)
scene.collection.objects.link(light)
light.rotation_euler = Vector((-.8, 0, .6)).to_track_quat('Z', 'Y').to_euler()


def mean(image):
    pixels = image.pixels[:]
    return tuple(float(sum(pixels[4 * (8*y+x) + c] for y in range(2, 6) for x in range(2, 6)) / 16) for c in range(3))


def results(images):
    return {(i['sbsp_face_index'], i['sbsp_role']): mean(i) for i in images}


calls = []
native = bake.BakeJob._native_bake


def observed_native(job, records, uv_layer='lightmap_atlas'):
    assert len(records) == 1
    assert len(records[0]['obj'].data.polygons) == len(objects)
    assert all(obj.hide_render for obj in objects)
    native(job, records, uv_layer)
    assert set(bpy.context.selected_objects) == {r['obj'] for r in records}
    calls.append((records[0]['role'], len(records)))


with patch.object(bake.BakeJob, '_native_bake', observed_native):
    batched = bake.run_bake(bpy.context, directional=True)
assert calls == [(role, 1) for role in bake.ROLES], calls
assert scene['sbsp_bake_calls'] == 4
combined = results(batched)
floor, wall = combined[(0, 'base')], combined[(1, 'base')]
# Each surface must be white at its own primary interaction, while receiving
# the other selected surface's actual color at secondary interactions.
assert floor[0] > floor[1] + .03, floor
assert wall[2] > wall[1] + .01, wall
assert min(floor) > .15 and min(wall) > .2, (floor, wall)
reference = results(bake.run_bake(bpy.context, directional=True, batch=False))
assert scene['sbsp_bake_calls'] == 8
reference_error = max(abs(a-b) for key in combined for a, b in zip(combined[key], reference[key]))
assert reference_error < .015, (reference_error, combined, reference)

# The shared shader receives world-space RNM vectors per face. A rotated map
# root must give the same results as constant per-object normal overrides.
root = bpy.data.objects.new('Rotated map root', None)
scene.collection.objects.link(root)
for obj in objects + [light]:
    obj.parent = root
root.rotation_euler.z = .4
rotated = results(bake.run_bake(bpy.context, directional=True))
rotated_reference = results(bake.run_bake(bpy.context, directional=True, batch=False))
rotation_error = max(abs(a-b) for key in rotated for a, b in zip(rotated[key], rotated_reference[key]))
assert rotation_error < .015, (rotation_error, rotated, rotated_reference)
for obj, material in zip(objects, source_materials):
    assert obj.active_material == material
    assert obj.data.uv_layers['material'].active_render
    assert material['sbsp_use_game_lightmaps'] is True
    assert len(material.node_tree.animation_data.drivers) == 1
assert all(list(i.pixels[:4]) == [1000, 1000, 1000, 1] for i in originals)

# Keep the explicit neutral mode for calibration, and verify that surface
# texture color is the cause of the bounce difference above.
scene.sbsp_bake_transport = 'NEUTRAL'
neutral = results(bake.run_bake(bpy.context, directional=True))
assert max(neutral[(0, 'base')]) - min(neutral[(0, 'base')]) < 1e-5, neutral
scene.sbsp_bake_transport = 'MATERIALS'

# Cancelling a whole queued pass or failing the following native call must
# restore every material/selection and leave no partial job images behind.
last_job, image_count = scene['sbsp_job_id'], len(bpy.data.images)
job = bake.BakeJob(bpy.context, directional=True)
try:
    assert job.step() and len(job.images) == 2
    with patch.object(job, '_native_bake', side_effect=RuntimeError('injected queue failure')):
        try:
            job.step()
        except RuntimeError as error:
            assert 'injected queue failure' in str(error)
        else:
            raise AssertionError('Expected native queue failure')
finally:
    job.close()
assert scene['sbsp_job_id'] == last_job and len(bpy.data.images) == image_count
assert set(bpy.context.selected_objects) == set(objects)
assert all(obj.active_material == mat for obj, mat in zip(objects, source_materials))
assert all(not obj.hide_render for obj in objects)
assert not any(obj.name.startswith('Source LM temporary') for obj in bpy.data.objects)
assert not any(mesh.name.startswith('Source LM temporary') for mesh in bpy.data.meshes)
assert not any(m.name.startswith('Source LM temporary') for m in bpy.data.materials)
assert all(not any(layer.name.startswith('SourceBakeUV_') for layer in obj.data.uv_layers) for obj in objects)
assert all(not any(attr.name.startswith('SourceBakeNormal_') for attr in obj.data.attributes) for obj in objects)
print('SOURCE_BSP_BATCH_MATERIALS_OK', json.dumps(dict(blender=bpy.app.version_string,
    calls=calls, floor=floor, wall=wall, max_reference_error=reference_error, rotation_error=rotation_error)))
addon.unregister()
