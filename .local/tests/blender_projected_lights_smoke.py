"""Exercise a real Portal 2 projector and its Cycles/Eevee lighting."""
from dataclasses import replace
import importlib.util
import math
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
tempfile.tempdir = str(ROOT)
spec = importlib.util.spec_from_file_location('sbsp_projector_test', ROOT / '__init__.py',
                                             submodule_search_locations=[str(ROOT)])
addon = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = addon
spec.loader.exec_module(addon)
addon.register()
mount = addon.assets.game_mount.GameMount(game_path('PORTAL2_INSTALL'))
document = addon.bsp.bsp_lightmap_io.parse_document(
    mount.find('maps/sp_a2_triple_laser.bsp').data, 'sp_a2_triple_laser.bsp')
projectors = addon.lighting.light_data.parse_projected_lights(addon.lighting.light_data.entities_from_blob(document.lump_bytes(0)))
reference = next(light for light in projectors if light.name == 'light_shadowed_01')

bpy.ops.wm.read_factory_settings(use_empty=True)
scene = bpy.context.scene
scene.render.engine = 'CYCLES'
meta = {'import_id': 'projector-test', 'source_path': 'sp_a2_triple_laser.bsp'}
summary = addon.lighting.light_import.import_source_lights(
    bpy.context, document, meta, parsed=([], []), mount=mount)
assert len(summary['objects']) == len(summary['eevee_objects']) == len(projectors)
cycles = next(obj for obj in summary['objects'] if obj.name == reference.name)
eevee = next(obj for obj in summary['eevee_objects'] if obj['sbsp_entity_index'] == reference.entity_index)
disabled = next(obj for obj in summary['objects'] if obj['sbsp_entity_index'] != reference.entity_index)
assert disabled.data.node_tree.nodes['Source Projector'].inputs['Enabled'].default_value == 0
assert cycles.data.use_shadow and eevee.data.use_shadow
node = cycles.data.node_tree.nodes['Source Projector']
texture = node.node_tree.nodes['Projection texture'].image
assert texture and 'flashlight002.vtf' in texture['sbsp_texture_path'].lower()
assert node.inputs['FOV (degrees)'].default_value == 80
actual_forward = cycles.rotation_euler.to_matrix() @ Vector((0, 0, -1))
pitch, yaw, _ = map(math.radians, reference.angles)
expected_forward = Vector((math.cos(pitch) * math.cos(yaw), math.cos(pitch) * math.sin(yaw), -math.sin(pitch)))
assert (actual_forward - expected_forward).length < 1e-5

# Isolate this projector, point it at a white receiver, and temporarily remove
# its texture to compare Source's mathematical response without cookie shading.
for obj in summary['objects'] + summary['eevee_objects']:
    if obj not in (cycles, eevee):
        obj.hide_render = True
down = replace(reference, angles=(90, 0, 0), origin=(0, 0, 256))
for obj in (cycles, eevee):
    obj.location = down.origin
    obj.rotation_euler = addon.lighting.light_import._projector_rotation(down, {})
node.node_tree = addon.lighting.light_nodes.projector_group(None)
scene.world = None
scene.render.resolution_x = scene.render.resolution_y = 16
scene.render.resolution_percentage = 100
scene.render.image_settings.file_format = 'OPEN_EXR'
scene.render.image_settings.color_depth = '32'
scene.cycles.device = 'CPU'; scene.cycles.samples = 32; scene.cycles.use_denoising = False
scene.eevee.taa_render_samples = 16
bpy.ops.mesh.primitive_plane_add(size=600)
receiver = bpy.context.object
receiver['sbsp_import_id'] = meta['import_id']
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

with tempfile.TemporaryDirectory(dir=ROOT, ignore_cleanup_errors=True) as directory:
    scene.render.filepath = str(Path(directory) / 'projector.exr')
    def sample():
        bpy.ops.render.render(write_still=True)
        image = bpy.data.images.load(scene.render.filepath, check_existing=False)
        value = tuple(image.pixels[(8 * 16 + 8) * 4:(8 * 16 + 8) * 4 + 3])
        bpy.data.images.remove(image)
        return value

    expected = tuple(v * addon.lighting.light_data.projector_response(256, reference.far) for v in reference.intensity)
    result = sample()
    print('PROJECTOR_CYCLES', result, expected, flush=True)
    assert all(abs(a - b) < b * 0.2 for a, b in zip(result, expected))

    scene.render.engine = 'BLENDER_EEVEE'
    addon.lighting.light_import.set_light_collection_defaults(scene, summary['cycles_collection'], summary['eevee_collection'])
    result = sample()
    print('PROJECTOR_EEVEE', result, expected, flush=True)
    assert all(abs(a - b) < b * 0.25 for a, b in zip(result, expected))

    root = addon.bsp.scene_setup.parent_import_to_meter_root(bpy.context, meta)
    root.scale = (.0254,) * 3
    camera_data.ortho_scale = .0254
    bpy.context.view_layer.update()
    result_scaled = sample()
    print('PROJECTOR_EEVEE_SCALED', result_scaled, result, flush=True)
    assert all(abs(a - b) < b * 0.25 for a, b in zip(result_scaled, result))

    scene.render.engine = 'CYCLES'
    addon.lighting.light_import.set_light_collection_defaults(scene, summary['cycles_collection'], summary['eevee_collection'])
    result_scaled = sample()
    print('PROJECTOR_CYCLES_SCALED', result_scaled, expected, flush=True)
    assert all(abs(a - b) < b * 0.2 for a, b in zip(result_scaled, expected))
    cycles.location.z = 960
    faded = sample()
    expected_faded = tuple(v * addon.lighting.light_data.projector_response(960, reference.far)
                           for v in reference.intensity)
    print('PROJECTOR_FAR_FADE', faded, expected_faded, flush=True)
    assert all(abs(a - b) < b * 0.2 for a, b in zip(faded, expected_faded))
    cycles.location.z = 1201
    assert max(sample()) < 1.0e-6
    cycles.location.z = 8
    assert max(sample()) < 1.0e-6
    cycles.location.z = 256
    node.inputs['FOV (degrees)'].default_value = 60
    bpy.context.view_layer.update()
    expected_carrier = 2 * math.atan(math.sqrt(2) * math.tan(math.radians(30))) + math.radians(2)
    assert abs(cycles.data.spot_size - expected_carrier) < 1.0e-5
    node.inputs['FOV (degrees)'].default_value = 80
    bpy.context.view_layer.update()
    node.node_tree = addon.lighting.light_nodes.projector_group(texture)
    result_cookie = sample()
    print('PROJECTOR_COOKIE', result_cookie, flush=True)
    assert max(result_cookie) > 0

    # An unambiguous gray cookie verifies that the image actually modulates
    # illumination, even when the real flashlight image has a white center.
    gray = bpy.data.images.new('Projector test cookie', width=2, height=2, float_buffer=True)
    gray.colorspace_settings.name = 'Linear Rec.709'
    gray.pixels[:] = (0.25, 0.25, 0.25, 1) * 4
    gray.update()
    node.node_tree = addon.lighting.light_nodes.projector_group(gray)
    result_gray = sample()
    print('PROJECTOR_GRAY_COOKIE', result_gray, flush=True)
    assert all(abs(a - 0.25 * b) < b * 0.03 for a, b in zip(result_gray, expected))

    # This receiver lies inside the square but outside a circular 80-degree
    # spotlight. The larger carrier must not clip the square's corners.
    node.node_tree = addon.lighting.light_nodes.projector_group(None)
    camera.location.x = camera.location.y = 190 * .0254
    corner = sample()
    print('PROJECTOR_SQUARE_CORNER', corner, flush=True)
    assert max(corner) > 0.005
    camera.location.x, camera.location.y = 230 * .0254, 0
    outside = sample()
    print('PROJECTOR_OUTSIDE', outside, flush=True)
    assert max(outside) < 1.0e-6

    # Put the camera below an occluder to see the receiver's dynamic shadow.
    camera.location = (0, 0, 50 * .0254)
    bpy.ops.mesh.primitive_plane_add(size=100 * .0254, location=(0, 0, 128 * .0254))
    blocker = bpy.context.object
    shadow = sample()
    print('PROJECTOR_CYCLES_SHADOW', shadow, flush=True)
    assert max(shadow) < max(expected) * 0.05
    scene.render.engine = 'BLENDER_EEVEE'
    addon.lighting.light_import.set_light_collection_defaults(scene, summary['cycles_collection'], summary['eevee_collection'])
    shadow = sample()
    print('PROJECTOR_EEVEE_SHADOW', shadow, flush=True)
    assert max(shadow) < max(expected) * 0.1

# Exercise the normal map import too, with common entities and material import
# disabled: runtime lights and the cookie still need to be loaded from the map.
bpy.ops.wm.read_factory_settings(use_empty=True)
result = bpy.ops.import_scene.tf2_bsp_faces_lightmaps(
    mounted_map='maps/sp_a2_triple_laser.bsp',
    tf_materials_dir=game_path('PORTAL2_INSTALL'),
    auto_load_textures=False, load_lightmap_images=False, load_static_props=False,
    import_lights=True, import_2d_skybox=False, import_3d_skybox=False,
    import_entities=False, import_decals=False, import_foliage=False, convert_to_meters=True)
assert result == {'FINISHED'}, result
projected_objects = [obj for obj in bpy.context.scene.objects if obj.get('sbsp_light_type') == 'PROJECTED']
assert len(projected_objects) == 2 * len(projectors)
imported = next(obj for obj in projected_objects
                if obj['sbsp_light_engine'] == 'CYCLES' and obj['sbsp_entity_index'] == reference.entity_index)
assert imported.parent and imported.parent.get('sbsp_kind') == 'map_root'
assert imported.data.node_tree.nodes['Source Projector'].node_tree.nodes['Projection texture'].image
assert any(obj.get('sbsp_worldlight_index') == 24 and obj.get('sbsp_light_type') == 'SPOT'
           for obj in bpy.context.scene.objects)
print('SOURCE_BSP_PROJECTED_MAP_IMPORT_OK', flush=True)

addon.unregister()
print('SOURCE_BSP_PROJECTED_LIGHTS_OK', flush=True)
