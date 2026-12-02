"""Move an imported skybox away from sunlit geometry and render its portal."""
import importlib.util
import math
import os
from pathlib import Path
import struct
import sys
import tempfile

import bpy
from mathutils import Vector

ROOT = Path(__file__).resolve().parents[2] / 'addon'
sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_skybox_data import document

spec = importlib.util.spec_from_file_location('sbsp_movable_sky_test', ROOT / '__init__.py',
                                             submodule_search_locations=[str(ROOT)])
addon = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = addon
spec.loader.exec_module(addon)
addon.register()


def plane(name, location, size):
    bpy.ops.mesh.primitive_plane_add(size=size, location=location)
    obj = bpy.context.object
    obj.name = name
    return obj


def emission(name, color):
    material = bpy.data.materials.new(name)
    material.node_tree.nodes.clear()
    node = material.node_tree.nodes.new('ShaderNodeEmission')
    node.inputs['Color'].default_value = (*color, 1)
    output = material.node_tree.nodes.new('ShaderNodeOutputMaterial')
    material.node_tree.links.new(node.outputs[0], output.inputs['Surface'])
    return material


def sample(scene, directory):
    scene.render.filepath = str(Path(directory) / 'skybox.exr')
    bpy.ops.render.render(write_still=True)
    image = bpy.data.images.load(scene.render.filepath, check_existing=False)
    offset = (8 * 16 + 8) * 4
    value = tuple(image.pixels[offset:offset + 3])
    bpy.data.images.remove(image)
    return value


def move_camera(camera, root, local_position):
    bpy.context.view_layer.update()
    if root:
        camera.location = root.matrix_world @ Vector(local_position)
        camera.rotation_euler = root.matrix_world.to_quaternion().to_euler()
        camera.data.ortho_scale = .3 * root.matrix_world.to_scale().x
    else:
        camera.location = local_position
        camera.rotation_euler = (0, 0, 0)
        camera.data.ortho_scale = .3


with tempfile.TemporaryDirectory(dir=os.environ.get('SBSP_TEST_TMP'), ignore_cleanup_errors=True) as temp:
    for meters in (False, True):
        bpy.ops.wm.read_factory_settings(use_empty=True)
        scene = bpy.context.scene
        scene.render.engine = 'CYCLES'; scene.cycles.device = 'CPU'; scene.cycles.samples = 32
        scene.cycles.use_denoising = False
        scene.render.resolution_x = scene.render.resolution_y = 16
        scene.render.resolution_percentage = 100
        scene.render.image_settings.file_format = 'OPEN_EXR'
        scene.render.image_settings.color_mode = 'RGBA'; scene.render.image_settings.color_depth = '32'
        scene.world = bpy.data.worlds.new('No ambient')
        scene.world.node_tree.nodes['Background'].inputs['Strength'].default_value = 0
        meta = dict(import_id='movable', source_path='fixture.bsp', source_sha256='fixture', lighting_mode='LDR')

        sky = plane('Playable sky portal', (0, 0, 0), 2)
        sky['sbsp_schema'], sky['sbsp_sky'], sky['sbsp_face_index'] = 1, True, 0
        sky['sbsp_import_id'] = meta['import_id']
        sky.visible_shadow = False
        roof = plane('Stacked skybox shadow caster', (3, 0, 5), 2)
        roof['sbsp_schema'], roof['sbsp_face_index'], roof['sbsp_import_id'] = 1, 1, meta['import_id']
        overlay = plane('Skybox decal', (3, 10, 5), .2)
        overlay['sbsp_overlay'], overlay['sbsp_import_id'] = True, meta['import_id']
        overlay.parent = roof
        target = plane('Skybox prop', (100, 0, 2), 2)
        target['sbsp_prop_index'], target['sbsp_import_id'] = 1, meta['import_id']
        target.data.materials.append(emission('Red skybox prop', (1, 0, 0)))
        target.visible_shadow = False
        world_prop = plane('Playable map prop', (-20, 0, 1), 1)
        world_prop['sbsp_prop_index'], world_prop['sbsp_import_id'] = 2, meta['import_id']
        foreign = plane('Another map', (100, 50, 0), 1)
        foreign['sbsp_prop_index'], foreign['sbsp_import_id'] = 3, 'foreign'
        entity = bpy.data.objects.new('Sky entity', None)
        scene.collection.objects.link(entity)
        entity.location = (100, 25, 0)
        entity['sbsp_import_id'], entity['sbsp_kind'] = meta['import_id'], 'entity'
        child = plane('Sky entity child', (100, 25, 1), 1)
        child['sbsp_import_id'] = meta['import_id']
        child.parent = entity
        floor = plane('Sunlit map floor', (3, 0, 0), 2)
        floor['sbsp_import_id'], floor['sbsp_face_index'] = meta['import_id'], 0
        material = bpy.data.materials.new('White floor')
        material.node_tree.nodes.clear()
        diffuse = material.node_tree.nodes.new('ShaderNodeBsdfDiffuse')
        diffuse.inputs['Color'].default_value = (1, 1, 1, 1)
        output = material.node_tree.nodes.new('ShaderNodeOutputMaterial')
        material.node_tree.links.new(diffuse.outputs[0], output.inputs['Surface'])
        floor.data.materials.append(material)
        light = bpy.data.lights.new('Sun', 'SUN'); light.energy = 1; light.angle = 0
        sun = bpy.data.objects.new('Sun', light); scene.collection.objects.link(sun)
        sun['sbsp_import_id'] = meta['import_id']
        point_data = bpy.data.lights.new('Skybox point light', 'POINT'); point_data.energy = 0
        sky_light = bpy.data.objects.new('Skybox point light', point_data)
        scene.collection.objects.link(sky_light)
        sky_light.location = (100, 40, 1)
        sky_light['sbsp_import_id'] = meta['import_id']
        camera_data = bpy.data.cameras.new('Camera'); camera_data.type = 'ORTHO'
        camera_data.clip_start = .0001; camera_data.clip_end = 10000
        camera = bpy.data.objects.new('Camera', camera_data); scene.collection.objects.link(camera)
        scene.camera = camera
        doc = document(b'{"classname" "sky_camera" "origin" "100 0 0" "scale" "2"}')
        doc.faces = [{'flags': 4}, {'flags': 0}, {'flags': 0}]
        # The playable face is exclusive to its own area.
        leaves = bytearray(doc.blobs[10]); struct.pack_into('<HH', leaves, 32 + 20, 1, 2)
        doc.blobs[10] = bytes(leaves)
        # A mixed foliage import must split batches by area before grouping.
        sprite = addon.bsp.detail_data.DetailSprite((-1, 2), (1, 0), (0, 0), (1, 1))
        def detail(index, x, leaf):
            return addon.bsp.detail_data.DetailObject(index, (x, 50, 0), (0, 0, 0), 0, leaf,
                                                  (128, 128, 128, 0), 0, 0, 0, 0, 0, 0, 1, 1)
        read_details = addon.bsp.detail_import.detail_props
        try:
            addon.bsp.detail_import.detail_props = lambda _: ([], [sprite], [detail(0, -20, 0), detail(1, 100, 1)])
            addon.bsp.detail_import.import_detail_props(bpy.context, doc, meta, '', load_textures=False,
                                      load_models=False, separate_skybox=True)
        finally:
            addon.bsp.detail_import.detail_props = read_details
        batches = [obj for obj in scene.objects if obj.get('sbsp_detail_foliage')]
        assert len(batches) == 2
        sky_foliage = next(obj for obj in batches if obj.get('sbsp_skybox_detail'))
        world_foliage = next(obj for obj in batches if not obj.get('sbsp_skybox_detail'))
        bpy.context.view_layer.update()
        roof_before, target_before = roof.matrix_world.copy(), target.matrix_world.copy()
        result = addon.lighting.skybox_import.setup_skybox(bpy.context, doc, meta, root_space=meters)
        control = result['control']
        assert result['portals'] == 1 and result['grouped'] >= 3, result
        assert roof.parent == target.parent == entity.parent == sky_light.parent == control
        assert sky_foliage.parent == control and world_foliage.parent is None
        assert child.parent == entity and overlay.parent == roof
        assert world_prop.parent is None and foreign.parent is None and sun.parent is None
        bpy.context.view_layer.update()
        assert roof.matrix_world == roof_before and target.matrix_world == target_before
        portal = sky.material_slots[0].material
        offset = portal.node_tree.nodes['Sky camera origin'].inputs[1]
        assert len(portal.node_tree.animation_data.drivers) == 3

        root = None
        if meters:
            root = addon.bsp.scene_setup.parent_import_to_meter_root(bpy.context, meta)
            root.location, root.rotation_euler, root.scale = (4, -2, 3), (.2, -.3, .4), (.08, .08, .08)
            bpy.context.view_layer.update()
            assert control.parent == root and roof.parent == control and sky.parent == root
        move_camera(camera, root, (0, 0, 10))
        red_before = sample(scene, temp)
        assert red_before[0] > .9 and red_before[1] < .03 and red_before[2] < .03, red_before
        move_camera(camera, root, (3, 0, 1))
        shadowed = sample(scene, temp)
        assert max(shadowed) < .03, shadowed

        control.location += Vector((50, 10, 0))
        bpy.context.view_layer.update()
        assert all(abs(offset.default_value[i] - value) < 1e-4 for i, value in enumerate((150, 10, 0))), (
            tuple(offset.default_value), tuple(control.location), tuple(control.matrix_world.translation))
        move_camera(camera, root, (0, 0, 10))
        red_after = sample(scene, temp)
        assert red_after[0] > .9 and red_after[1] < .03 and red_after[2] < .03, red_after
        move_camera(camera, root, (3, 0, 1))
        lit = sample(scene, temp)
        assert min(lit) > .25, lit

        if meters:
            path = str(Path(temp) / 'movable-sky.blend')
            control_name = control.name
            bpy.ops.wm.save_as_mainfile(filepath=path)
            bpy.ops.wm.open_mainfile(filepath=path)
            scene = bpy.context.scene
            control = bpy.data.objects[control_name]
            root = control.parent
            camera = scene.camera
            control.location += Vector((25, 0, 0))
            bpy.context.view_layer.update()
            move_camera(camera, root, (0, 0, 10))
            restored = sample(scene, temp)
            assert restored[0] > .9 and restored[1] < .03 and restored[2] < .03, restored
        print('SOURCE_BSP_MOVABLE_SKY_OK', 'meters' if meters else 'hammer',
              'grouped', result['grouped'], 'shadow', shadowed, 'lit', lit, flush=True)

# A sky area containing gameplay must not take the playable map with it.
bpy.ops.wm.read_factory_settings(use_empty=True)
meta = dict(import_id='guard', source_path='fixture.bsp', source_sha256='fixture', lighting_mode='LDR')
sky = plane('Guard portal', (0, 0, 0), 2)
sky['sbsp_import_id'], sky['sbsp_sky'], sky['sbsp_face_index'] = 'guard', True, 0
roof = plane('Guard surface', (100, 0, 1), 2)
roof['sbsp_import_id'], roof['sbsp_face_index'] = 'guard', 1
doc = document(b'{"classname" "sky_camera" "origin" "100 0 0" "scale" "2"}'
               b'{"classname" "info_player_start" "origin" "100 0 0"}')
doc.faces = [{'flags': 4}, {'flags': 0}, {'flags': 0}]
result = addon.lighting.skybox_import.setup_skybox(bpy.context, doc, meta)
assert result['portals'] == 1 and result['grouped'] == 0 and roof.parent is None
assert any('player spawn' in warning for warning in result['warnings'])

# A face referenced by both areas remains in place while exclusive sky faces move.
bpy.ops.wm.read_factory_settings(use_empty=True)
sky = plane('Shared-face portal', (0, 0, 0), 2)
sky['sbsp_import_id'], sky['sbsp_sky'], sky['sbsp_face_index'] = 'guard', True, 0
shared = plane('Shared face', (100, 0, 1), 2)
shared['sbsp_import_id'], shared['sbsp_face_index'] = 'guard', 1
exclusive = plane('Exclusive sky face', (100, 3, 1), 2)
exclusive['sbsp_import_id'], exclusive['sbsp_face_index'] = 'guard', 2
shared_prop = plane('Shared-area prop', (100, 30, 0), 2)
shared_prop['sbsp_import_id'], shared_prop['sbsp_prop_index'] = 'guard', 12
shared_prop['sbsp_prop_leaves'] = [0, 1]
leaf_prop = plane('Sky prop with origin outside', (-100, 30, 0), 2)
leaf_prop['sbsp_import_id'], leaf_prop['sbsp_prop_index'] = 'guard', 13
leaf_prop['sbsp_prop_leaves'] = [1]
doc = document(b'{"classname" "sky_camera" "origin" "100 0 0" "scale" "2"}')
doc.faces = [{'flags': 4}, {'flags': 0}, {'flags': 0}]
leaves = bytearray(doc.blobs[10]); struct.pack_into('<HH', leaves, 20, 0, 2)
doc.blobs[10] = bytes(leaves)
result = addon.lighting.skybox_import.setup_skybox(bpy.context, doc, meta)
assert shared.parent is None and exclusive.parent == result['control']
assert shared_prop.parent is None and leaf_prop.parent == result['control']
assert any('shared with another BSP area' in warning for warning in result['warnings'])
assert any('prop objects span another BSP area' in warning for warning in result['warnings'])
print('SOURCE_BSP_SKY_GROUP_SAFETY_OK', flush=True)
addon.unregister()
