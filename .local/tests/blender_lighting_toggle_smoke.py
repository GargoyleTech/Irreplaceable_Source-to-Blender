"""Render known RNM/SSBump responses and exercise the scene-wide sidebar property."""
import hashlib
import importlib.util
import json
from pathlib import Path
import os
import sys
import tempfile

import bpy
from bpy_extras.object_utils import world_to_camera_view
from mathutils import Vector

ROOT = Path(os.environ.get('SBSP_ADDON_ROOT', Path(__file__).resolve().parents[2] / 'addon'))
spec = importlib.util.spec_from_file_location('source_bsp_lighting_test', ROOT / '__init__.py', submodule_search_locations=[str(ROOT)])
addon = importlib.util.module_from_spec(spec); sys.modules[spec.name] = addon; spec.loader.exec_module(addon)
addon.register()
from source_bsp_lighting_test.lightmaps import lightmap_preview as preview
from source_bsp_lighting_test.lightmaps import lightmap_data as data

bpy.ops.wm.read_factory_settings(use_empty=True)
scene = bpy.context.scene
raw = ((0.7, 0.1, 0.2), (0.2, 0.6, 0.1), (0.1, 0.3, 0.7))
base_light = (0.2, 0.3, 0.4)
cases = [('flat', (0, 0, 1), False, False),
         *[(f'basis{i}', basis, False, False) for i, basis in enumerate(data.RNM_BASIS)],
         ('ssbump', (0.15, 0.6, 0.25), True, False),
         ('missing_direction', (0, 0, 1), False, True),
         ('black_directions', (0, 0, 1), False, False)]
objects, originals, predictions = [], [], {}


def metadata(item, number, role='base'):
    for key, value in dict(schema=1, import_id='toggle_fixture', source_sha256='fixture', lighting_mode='HDR',
                            lightofs=number*256+4, style_slot=0, style_id=0, role=role,
                            kind='original', flip_v=False, width=2, height=2,
                            units='rgbexp32_normalized_255').items():
        item['sbsp_' + key] = value


def image(name, rgb):
    item = bpy.data.images.new(name, width=2, height=2, alpha=True, float_buffer=True)
    item.colorspace_settings.name = 'Non-Color'
    item.pixels[:] = [*rgb, 1.0] * 4
    item.pack()
    return item


white = image('white albedo', (1, 1, 1))
for number, (name, normal, ssbump, partial) in enumerate(cases):
    bpy.ops.mesh.primitive_plane_add(size=1, location=(number*1.2, 0, 0))
    obj = bpy.context.object; obj.name = name; metadata(obj, number)
    obj.data.uv_layers.active.name = 'material'
    obj.data.uv_layers.new(name='lightmap_atlas', do_init=True)
    base = image('renamed ordinary image ' + name, base_light); metadata(base, number)
    originals.append(base)
    responses = ((0, 0, 0),)*3 if name == 'black_directions' else raw
    for role, rgb in enumerate(responses):
        if partial and role == 2:
            continue
        item = image('anonymous directional data ' + name + str(role), rgb)
        metadata(item, number, f'rnm{role}'); originals.append(item)
    normal_rgb = normal if ssbump else tuple((v+1)/2 for v in normal)
    bump = image(name + ' bump input', normal_rgb)
    material = bpy.data.materials.new(name + ' material')
    preview.build_material(material, white, None if ssbump else bump, base,
                           ssbump=bump if ssbump else None)
    obj.data.materials.append(material); objects.append(obj)
    coefficients = [tuple(3*base_light[c]*rgb[c] for c in range(3)) for rgb in responses]
    if partial:
        predicted = base_light
    elif ssbump:
        predicted = tuple(sum(normal[i]*coefficients[i][c] for i in range(3)) for c in range(3))
    else:
        predicted = data.evaluate_rnm(normal, coefficients)
    predictions[name] = predicted

# Incomplete sets from another import must never fill the missing role.
foreign = image('foreign coefficient', (100, 100, 100)); metadata(foreign, 5, 'rnm2')
foreign['sbsp_import_id'] = 'unrelated_map'
assert preview.directional_images(objects[5].material_slots[0].material['sbsp_preview_lightmap']) is None
unrelated = bpy.data.materials.new('User material')
unrelated_nodes = len(unrelated.node_tree.nodes)
snapshot = {item.name: tuple(item.pixels[:]) for item in originals}
node_counts = {obj.name: len(obj.material_slots[0].material.node_tree.nodes) for obj in objects}
image_count = len(bpy.data.images)
# A material from the previous version already has both shader branches but
# lacks the property/driver. Upgrade it without replacing its graph.
old_material = objects[1].material_slots[0].material
old_switch = old_material.node_tree.nodes['Use lightmap preview']
old_switch.outputs[0].driver_remove('default_value')
del old_material[preview.LIGHTING_PROPERTY]
old_switch.outputs[0].default_value = 1.0


def assert_control(material, use_game, switch_name='Use lightmap preview'):
    assert material[preview.LIGHTING_PROPERTY] is bool(use_game)
    switch = material.node_tree.nodes[switch_name]
    drivers = material.node_tree.animation_data.drivers
    assert len(drivers) == 1
    curve = drivers.find(switch.outputs[0].path_from_id('default_value'))
    assert curve is not None and curve.driver.type == 'AVERAGE'
    assert len(curve.driver.variables) == 1
    variable = curve.driver.variables[0]
    assert variable.type == 'SINGLE_PROP'
    assert variable.targets[0].id == material
    assert variable.targets[0].data_path == f'["{preview.LIGHTING_PROPERTY}"]'


for obj in objects:
    obj.select_set(False)
bpy.context.view_layer.objects.active = None
for mode in ('GAME', 'BLENDER', 'GAME'):
    scene.sbsp_lighting_preview = mode
    bpy.context.view_layer.update()
    for obj in objects:
        material = obj.material_slots[0].material
        assert_control(material, mode == 'GAME')
        assert material.node_tree.nodes['Use lightmap preview'].outputs[0].default_value == float(mode == 'GAME')
        assert len(material.node_tree.nodes) == node_counts[obj.name]
assert len(bpy.data.images) == image_count
assert len(unrelated.node_tree.nodes) == unrelated_nodes
assert objects[5].material_slots[0].material['sbsp_game_lightmap_path'] == 'BASE'
assert objects[4].material_slots[0].material['sbsp_game_lightmap_path'] == 'SSBUMP'
assert '6 directional / 1 ordinary' in scene['sbsp_lighting_status']
assert snapshot == {item.name: tuple(item.pixels[:]) for item in originals}

scene.render.engine = 'CYCLES'; scene.cycles.device = 'CPU'; scene.cycles.samples = 1
scene.cycles.use_denoising = False
scene.cycles.use_adaptive_sampling = False
scene.render.resolution_x = len(cases)*96; scene.render.resolution_y = 96; scene.render.resolution_percentage = 100
scene.render.image_settings.file_format = 'OPEN_EXR'; scene.render.image_settings.color_depth = '32'
scene.world = bpy.data.worlds.new('Black world')
scene.world.node_tree.nodes['Background'].inputs['Strength'].default_value = 0
bpy.ops.object.camera_add(location=((len(cases)-1)*0.6, 0, 5))
camera = bpy.context.object; camera.data.type = 'ORTHO'; camera.data.ortho_scale = len(cases)*1.2
scene.camera = camera
bpy.ops.object.light_add(type='SUN'); sun = bpy.context.object; sun.data.energy = 0


def render(directory, name):
    scene.render.filepath = str(Path(directory) / (name + '.exr'))
    bpy.ops.render.render(write_still=True)
    rendered = bpy.data.images.load(scene.render.filepath, check_existing=False)
    try:
        pixels = rendered.pixels[:]; width, height = rendered.size
        result = {}
        for obj in objects:
            uv = world_to_camera_view(scene, camera, obj.location)
            start = (min(height-1, int(uv.y*height))*width+min(width-1, int(uv.x*width)))*4
            result[obj.name] = tuple(pixels[start:start+3])
        return result
    finally:
        bpy.data.images.remove(rendered)


with tempfile.TemporaryDirectory() as directory:
    game = render(directory, 'game')
    for name, expected in predictions.items():
        assert max(abs(a-b) for a, b in zip(game[name], expected)) < 2e-4, (name, game[name], expected)
    sun.data.energy = 50
    game_bright_sun = render(directory, 'game_bright_sun')
    assert all(max(abs(a-b) for a, b in zip(game[name], game_bright_sun[name])) < 2e-4 for name in predictions)
    # Direct material-property edits drive the shader independently of the
    # sidebar's scene setting and leave the other surfaces in game mode.
    controlled = objects[0].material_slots[0].material
    preview.build_material(controlled, controlled.get('sbsp_base_image'), controlled.get('sbsp_normal_image'),
                           controlled.get('sbsp_preview_lightmap'), 'ORIGINAL')
    assert_control(controlled, True)
    controlled.node_tree.nodes['Use lightmap preview'].name = 'Renamed material lighting switch'
    controlled[preview.LIGHTING_PROPERTY] = False
    controlled.update_tag()
    material_blender = render(directory, 'material_property_blender')
    assert scene.sbsp_lighting_preview == 'GAME'
    assert max(material_blender['flat']) > max(game['flat']) + 1
    assert all(max(abs(a-b) for a, b in zip(game[name], material_blender[name])) < 2e-4
               for name in predictions if name != 'flat')
    controlled[preview.LIGHTING_PROPERTY] = True
    controlled.update_tag()
    material_game = render(directory, 'material_property_game')
    assert max(abs(a-b) for a, b in zip(game['flat'], material_game['flat'])) < 2e-4
    scene.sbsp_lighting_preview = 'BLENDER'
    blender = render(directory, 'blender')
    assert max(blender['flat']) > max(game['flat']) + 1
    # Migrate an existing imported emission material on the first toggle.
    from source_bsp_lighting_test.baking.bake_materials import preview_material
    legacy = bpy.data.objects.new('Older imported face', bpy.data.meshes.new('Legacy mesh'))
    scene.collection.objects.link(legacy); metadata(legacy, 99)
    legacy_base = image('Legacy lightmap', base_light); metadata(legacy_base, 99)
    legacy_material = preview_material(legacy_base)
    legacy_material['sbsp_base_image'] = white
    legacy.data.materials.append(legacy_material)
    original = objects[0].material_slots[0].material['sbsp_preview_lightmap']
    original.pixels[:] = [*(2*v for v in base_light), 1.0] * 4
    scene.sbsp_lighting_preview = 'GAME'
    assert legacy_material['sbsp_game_lightmap_path'] == 'BASE'
    assert_control(legacy_material, True)
    edited = render(directory, 'edited_original')
    assert max(abs(a-2*b) for a, b in zip(edited['flat'], game['flat'])) < 2e-4
    saved_name = objects[0].material_slots[0].material.name
    bpy.ops.wm.save_as_mainfile(filepath=str(Path(directory) / 'lighting.blend'))
    bpy.ops.wm.open_mainfile(filepath=str(Path(directory) / 'lighting.blend'))
    assert bpy.context.scene.sbsp_lighting_preview == 'GAME'
    restored_material = bpy.data.materials[saved_name]
    assert_control(restored_material, True, 'Renamed material lighting switch')
    # The saved driver still follows its material after reopening the file.
    scene = bpy.context.scene
    camera = scene.camera
    objects = [scene.objects[name] for name, *_ in cases]
    restored_material[preview.LIGHTING_PROPERTY] = False
    restored_material.update_tag()
    restored_blender = render(directory, 'restored_material_property')
    assert max(restored_blender['flat']) > max(edited['flat']) + 1
    assert scene.sbsp_lighting_preview == 'GAME'
    assert all(item.packed_file for item in bpy.data.images if item.get('sbsp_kind') == 'preview_rnm')
print('SOURCE_BSP_LIGHTING_TOGGLE_OK', bpy.app.version_string, json.dumps(game))
addon.unregister()
