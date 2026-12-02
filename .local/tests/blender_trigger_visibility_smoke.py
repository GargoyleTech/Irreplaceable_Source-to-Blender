"""Trigger faces start hidden and remain isolated from Cycles light transport."""
import contextlib
import importlib.util
import io
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
from unittest.mock import patch

import bpy
from mathutils import Vector


ROOT = Path(__file__).resolve().parents[2] / 'addon'
if os.environ.get('SBSP_TEST_TMP'):
    tempfile.tempdir = os.environ['SBSP_TEST_TMP']
spec = importlib.util.spec_from_file_location('sbsp_trigger_test', ROOT / '__init__.py',
                                             submodule_search_locations=[str(ROOT)])
addon = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = addon
spec.loader.exec_module(addon)

NON_CAMERA = ('visible_diffuse', 'visible_glossy', 'visible_transmission',
              'visible_volume_scatter', 'visible_shadow')


def legacy_object(name, material_name, *, imported=True, displacement=False):
    mesh = bpy.data.meshes.new(name + ' mesh')
    obj = bpy.data.objects.new(name, mesh)
    bpy.context.scene.collection.objects.link(obj)
    obj['vmt_name'] = material_name
    if imported:
        obj['sbsp_schema'] = 1
        obj['sbsp_face_index'] = 1
        obj['sbsp_is_displacement'] = displacement
    return obj


def assert_camera_only(obj):
    assert obj.visible_camera
    assert all(not getattr(obj, ray) for ray in NON_CAMERA)
    assert obj['sbsp_trigger_visibility_version'] == 1


bpy.ops.wm.read_factory_settings(use_empty=True)
legacy = legacy_object('Legacy trigger', r'MATERIALS\ToOlS\ToOlStRiGgEr.VMT')
unrelated = legacy_object('Unrelated user object', 'tools/toolstrigger', imported=False)
lookalike = legacy_object('Different material', 'tools/toolstrigger_extra')
displacement = legacy_object('Displacement', 'tools/toolstrigger', displacement=True)
addon.register()
assert_camera_only(legacy)
for obj in (unrelated, lookalike, displacement):
    assert all(getattr(obj, ray) for ray in NON_CAMERA)
    assert 'sbsp_trigger_visibility_version' not in obj

# Migrating happens once; intentional later edits survive both a repeated
# upgrade and opening a saved file. Previously unmarked faces still upgrade.
legacy.visible_shadow = True
addon.lightmaps.lightmap_import.upgrade_trigger_visibility()
assert legacy.visible_shadow
late_legacy = legacy_object('Loaded legacy trigger', 'TOOLS/TOOLSTRIGGER')
with tempfile.TemporaryDirectory(dir=os.environ.get('SBSP_TEST_TMP'), ignore_cleanup_errors=True) as temporary:
    filename = str(Path(temporary) / 'legacy.blend')
    bpy.ops.wm.save_as_mainfile(filepath=filename)
    bpy.ops.wm.open_mainfile(filepath=filename)
    legacy = bpy.data.objects['Legacy trigger']
    late_legacy = bpy.data.objects['Loaded legacy trigger']
    assert legacy.visible_shadow
    assert_camera_only(late_legacy)
    assert all(getattr(bpy.data.objects['Different material'], ray) for ray in NON_CAMERA)


def face(index, name, x):
    return {'index': index, 'tex_name': name, 'texinfo': -1, 'lightofs': -1,
            'lm_mins': (0, 0), 'lm_size': (0, 0), 'normal': (0, 0, 1),
            'verts': [Vector((x - .4, -.4, 1)), Vector((x + .4, -.4, 1)),
                      Vector((x + .4, .4, 1)), Vector((x - .4, .4, 1))]}


scene = bpy.context.scene
# A similarly named user collection under the faces must not be reused or hidden.
face_collection = bpy.data.collections.new('TF2_Faces_Lightmapped')
scene.collection.children.link(face_collection)
unrelated_collection = bpy.data.collections.new('Source BSP Triggers')
face_collection.children.link(unrelated_collection)
scene.view_layers.new('Another layer')
faces = [face(0, 'TOOLS/TOOLSTRIGGER', 1), face(1, r'tools\toolstrigger', 20),
         face(2, 'tools/toolstrigger_extra', 30), face(3, 'brick/toolstrigger', 40)]
faces[1]['model_index'] = 5
with contextlib.redirect_stdout(io.StringIO()):
    addon.lightmaps.lightmap_import.create_face_objects_with_lightmaps(
        bpy.context, faces, [], b'', {'load_lightmap_images': False},
        import_context={'import_id': 'trigger-smoke'})
objects = {obj['sbsp_face_index']: obj for obj in bpy.context.scene.objects
           if obj.get('sbsp_import_id') == 'trigger-smoke'}
assert len(objects) == 4
face_collection = bpy.data.collections['TF2_Faces_Lightmapped']
trigger_collection = next(child for child in face_collection.children
                          if child.get('sbsp_collection_role') == 'trigger_faces')
assert trigger_collection != unrelated_collection
assert trigger_collection.hide_viewport and trigger_collection.hide_render
assert not unrelated_collection.hide_viewport and not unrelated_collection.hide_render
for index in (0, 1):
    assert_camera_only(objects[index])
    assert tuple(objects[index].users_collection) == (trigger_collection,)
for index in (2, 3):
    assert objects[index].visible_camera
    assert all(getattr(objects[index], ray) for ray in NON_CAMERA)
    assert tuple(objects[index].users_collection) == (face_collection,)
trigger_material = objects[0].data.materials[0]
ordinary_material = objects[2].data.materials[0]
assert trigger_material == objects[1].data.materials[0]
assert trigger_material.name.startswith('Source trigger')
assert ordinary_material.name == 'tools/toolstrigger_extra'
assert objects[3].data.materials[0].name == 'brick/toolstrigger'
assert objects[3].data.materials[0] != ordinary_material
assert ordinary_material != trigger_material
scene.view_layers.new('New layer after import')
for layer in scene.view_layers:
    assert not objects[0].visible_get(view_layer=layer)

# The fast path also chooses the trigger material for faces that carry lightmaps;
# normal lightmap imports retain their own descriptive material and image.
lightmapped = face(4, 'tools/toolstrigger', 60)
lightmapped['lightofs'] = 4
lightmapped['lm_group'] = addon.lightmaps.lightmap_data.LightmapGroup(4, 1, 1, (0,), 1, (4,))
metadata = addon.lightmaps.lightmap_import.face_metadata(lightmapped, [], {})
lighting = bytes((0, 0, 0, 0, 255, 255, 255, 0))
image, material = addon.lightmaps.lightmap_import.get_or_create_lightmap_material(
    lightmapped, lighting, {'load_lightmap_images': False}, metadata, lightmapped['tex_name'])
assert image is None and material.name.startswith('Source trigger')
image, material = addon.lightmaps.lightmap_import.get_or_create_lightmap_material(
    lightmapped, lighting, {'load_lightmap_images': True}, metadata, lightmapped['tex_name'])
assert image is not None and material.name.startswith('tools/toolstrigger:LM_4')

# Texture assignment must find hidden objects, keep a descriptive trigger name,
# and leave the ordinary material untouched.
image = bpy.data.images.new('Trigger texture fixture', width=1, height=1)
assets = SimpleNamespace(material=lambda name: ('unlitgeneric', {'$basetexture': 'fixture/trigger'}))
loader = SimpleNamespace(dds_count=0, fallback_count=0)
with patch.object(addon.assets.texture_import, 'TextureLoader', return_value=loader), \
        patch.object(addon.assets.texture_import, '_load_texture', return_value=image):
    summary = addon.assets.texture_import._assign_vmt_textures_to_objects(
        Path('fixture'), assets, [objects[0], objects[1]])
assert summary['objects'] == 2 and not summary['warnings']
assert objects[0].data.materials[0] == objects[1].data.materials[0]
assert objects[0].data.materials[0].name.startswith('Source trigger')
assert addon.assets.texture_import.object_textures(objects[0])[0] == image
assert objects[2].data.materials[0] == ordinary_material
assert ordinary_material['sbsp_vmt_name'] == 'tools/toolstrigger_extra'
assert addon.assets.texture_import.object_textures(objects[2]) == (None, None)

# Hidden trigger brushes are still attached to brush entities at the same world
# coordinates. Reusing the collection does not override a user's visibility.
document = SimpleNamespace(lump_bytes=lambda index: (
    b'{"classname" "trigger_capture_area" "model" "*5" "origin" "10 20 30" "angles" "15 45 10"}\0'
    if index == 0 else b''))
result = addon.bsp.entity_import.import_entities(
    bpy.context, document, {'import_id': 'trigger-smoke'}, '', load_models=False)
assert result['entities'] == 1 and objects[1].parent.get('sbsp_entity_class') == 'trigger_capture_area'
trigger_collection.hide_viewport = False
trigger_collection.hide_render = False
bpy.context.view_layer.update()
assert all(abs(objects[1].matrix_world[row][col] - (row == col)) < 1e-5
           for row in range(4) for col in range(4)), objects[1].matrix_world[:]
with contextlib.redirect_stdout(io.StringIO()):
    addon.lightmaps.lightmap_import.create_face_objects_with_lightmaps(
        bpy.context, [lightmapped], [], lighting,
        {'load_lightmap_images': False}, import_context={'import_id': 'second-import'})
assert not trigger_collection.hide_viewport and not trigger_collection.hide_render
assert len([child for child in face_collection.children
            if child.get('sbsp_collection_role') == 'trigger_faces']) == 1
second_trigger = next(obj for obj in scene.objects if obj.get('sbsp_import_id') == 'second-import')
assert second_trigger in trigger_collection.objects[:]
assert second_trigger.data.materials[0].name.startswith('Source trigger')
trigger_collection.hide_viewport = True
trigger_collection.hide_render = True
root = addon.bsp.scene_setup.parent_import_to_meter_root(
    bpy.context, {'import_id': 'second-import', 'source_path': 'fixture.bsp'})
assert second_trigger.parent == root
trigger_collection.hide_viewport = False
bpy.context.view_layer.update()
assert abs(second_trigger.matrix_world[0][0] - root.scale.x) < 1e-6
trigger_collection.hide_viewport = True

# Visibility and collection membership survive saving and reopening.
with tempfile.TemporaryDirectory(dir=os.environ.get('SBSP_TEST_TMP'), ignore_cleanup_errors=True) as temporary:
    filename = str(Path(temporary) / 'hidden-triggers.blend')
    bpy.ops.wm.save_as_mainfile(filepath=filename)
    bpy.ops.wm.open_mainfile(filepath=filename)
    scene = bpy.context.scene
    face_collection = bpy.data.collections['TF2_Faces_Lightmapped']
    trigger_collection = next(child for child in face_collection.children
                              if child.get('sbsp_collection_role') == 'trigger_faces')
    objects = {obj['sbsp_face_index']: obj for obj in scene.objects
               if obj.get('sbsp_import_id') == 'trigger-smoke' and 'sbsp_face_index' in obj}
    assert trigger_collection.hide_viewport and trigger_collection.hide_render
    assert tuple(objects[0].users_collection) == (trigger_collection,)
    assert objects[1].parent.get('sbsp_entity_class') == 'trigger_capture_area'

# Put a colored transparent trigger between a white light and a white surface.
# It should be visible to a camera looking at it, but should not tint or block
# the light received by the surface.
scene.render.engine = 'CYCLES'
scene.cycles.device = 'CPU'
scene.cycles.samples = 32
scene.cycles.use_denoising = False
scene.cycles.max_bounces = 2
scene.cycles.diffuse_bounces = 0
scene.render.resolution_x = scene.render.resolution_y = 12
scene.render.resolution_percentage = 100
scene.render.image_settings.file_format = 'OPEN_EXR'
scene.render.image_settings.color_mode = 'RGBA'
scene.render.image_settings.color_depth = '32'
scene.world = bpy.data.worlds.new('Trigger test world')
background = scene.world.node_tree.nodes['Background']
background.inputs['Color'].default_value = (1, 1, 1, 1)
background.inputs['Strength'].default_value = 0

trigger = objects[0]
material = bpy.data.materials.new('Orange transparent trigger')
material.node_tree.nodes.clear()
transparent = material.node_tree.nodes.new('ShaderNodeBsdfTransparent')
transparent.inputs['Color'].default_value = (1, .1, .02, 1)
output = material.node_tree.nodes.new('ShaderNodeOutputMaterial')
material.node_tree.links.new(transparent.outputs[0], output.inputs['Surface'])
trigger.data.materials.clear()
trigger.data.materials.append(material)

bpy.ops.mesh.primitive_plane_add(size=.2)
receiver = bpy.context.object
material = bpy.data.materials.new('White receiver')
material.node_tree.nodes.clear()
diffuse = material.node_tree.nodes.new('ShaderNodeBsdfDiffuse')
diffuse.inputs['Color'].default_value = (1, 1, 1, 1)
output = material.node_tree.nodes.new('ShaderNodeOutputMaterial')
material.node_tree.links.new(diffuse.outputs[0], output.inputs['Surface'])
receiver.data.materials.append(material)

camera_data = bpy.data.cameras.new('Trigger test camera')
camera = bpy.data.objects.new('Trigger test camera', camera_data)
scene.collection.objects.link(camera)
camera_data.type = 'ORTHO'
camera_data.ortho_scale = .1
camera.location = (0, 0, 3)
scene.camera = camera
light_data = bpy.data.lights.new('White light', 'POINT')
light_data.energy = 1000
light_data.shadow_soft_size = 0
light = bpy.data.objects.new('White light', light_data)
scene.collection.objects.link(light)
light.location = (2, 0, 2)

with tempfile.TemporaryDirectory(dir=os.environ.get('SBSP_TEST_TMP'), ignore_cleanup_errors=True) as temporary:
    scene.render.filepath = str(Path(temporary) / 'render.exr')

    def measure():
        bpy.ops.render.render(write_still=True)
        image = bpy.data.images.load(scene.render.filepath, check_existing=False)
        offset = (6 * 12 + 6) * 4
        color = tuple(image.pixels[offset:offset + 3])
        bpy.data.images.remove(image)
        return color

    camera.location.x = 1
    background.inputs['Strength'].default_value = 1
    hidden = measure()
    assert min(hidden) > .5 and max(hidden) - min(hidden) < .03, hidden
    trigger_collection.hide_render = False
    visible = measure()
    assert visible[0] > .5 and visible[1] < visible[0] * .2 and visible[2] < visible[0] * .05, visible
    camera.location.x = 0
    background.inputs['Strength'].default_value = 0
    trigger.hide_render = True
    baseline = measure()
    trigger.hide_render = False
    passed = measure()
    trigger.visible_shadow = True
    tinted = measure()
    trigger.visible_shadow = False
    assert min(baseline) > .1, baseline
    assert all(abs(a - b) < .03 * max(a, 1) for a, b in zip(baseline, passed)), (baseline, passed)
    assert tinted[1] < baseline[1] * .25 and tinted[2] < baseline[2] * .1, (baseline, tinted)

    camera.location.x = 1
    background.inputs['Strength'].default_value = 1
    visible = measure()
    assert visible[0] > .5 and visible[1] < visible[0] * .2 and visible[2] < visible[0] * .05, visible

if '--' in sys.argv:
    args = sys.argv[sys.argv.index('--') + 1:]
    bsp_path = args[0]
    trigger_collection.hide_viewport = True
    trigger_collection.hide_render = True
    settings = [dict(auto_load_textures=False, import_lights=False,
                     import_2d_skybox=False, import_3d_skybox=False)]
    if len(args) > 1:
        settings.append(dict(auto_load_textures=True, tf_materials_dir=args[1],
                             import_lights=True, import_2d_skybox=True, import_3d_skybox=True))
    for options in settings:
        import_output = io.StringIO()
        with contextlib.redirect_stdout(import_output):
            result = bpy.ops.import_scene.tf2_bsp_faces_lightmaps(
                filepath=bsp_path, load_lightmap_images=False, load_static_props=False, **options)
        assert result == {'FINISHED'}
        import_id = scene['sbsp_import_id']
        imported = [obj for obj in scene.objects if obj.get('sbsp_import_id') == import_id]
        triggers = [obj for obj in imported if addon.lightmaps.lightmap_import._is_trigger_material(obj.get('vmt_name'))]
        ordinary = [obj for obj in imported if obj.type == 'MESH' and obj.get('sbsp_schema') == 1
                    and 'sbsp_face_index' in obj and obj not in triggers]
        assert triggers and ordinary
        for obj in triggers:
            assert_camera_only(obj)
            assert tuple(obj.users_collection) == (trigger_collection,)
            assert obj.data.materials[0].name.startswith('Source trigger')
        assert trigger_collection.hide_viewport and trigger_collection.hide_render
        assert all(obj.visible_shadow for obj in ordinary if not obj.get('sbsp_sky'))
        if options['auto_load_textures']:
            missing = [obj.name for obj in triggers if not addon.assets.texture_import.object_textures(obj)[0]]
            assert not missing, (missing, [line for line in import_output.getvalue().splitlines()
                                          if 'toolstrigger' in line.lower()])
        print('REAL_BSP_TRIGGER_FACES', len(triggers), 'OTHER_FACES', len(ordinary),
              'TEXTURED', options['auto_load_textures'])

addon.unregister()
print('SOURCE_BSP_TRIGGER_VISIBILITY_OK', bpy.app.version_string)
