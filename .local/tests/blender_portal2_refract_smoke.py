"""Check installed Portal 2 glass materials and their spotlight transmission."""
import importlib.util
from dataclasses import replace
import math
import os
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
arguments = sys.argv[sys.argv.index('--') + 1:] if '--' in sys.argv else []
install = Path(arguments[0] if arguments else game_path('PORTAL2_INSTALL'))
spec = importlib.util.spec_from_file_location('sbsp_refract_test', ROOT / '__init__.py',
                                             submodule_search_locations=[str(ROOT)])
addon = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = addon
spec.loader.exec_module(addon)
addon.register()
bpy.ops.wm.read_factory_settings(use_empty=True)
scene = bpy.context.scene
scene.render.engine = os.environ.get('SBSP_TEST_ENGINE', 'CYCLES')
scene.cycles.device = 'CPU'
scene.cycles.samples = 32
scene.cycles.use_denoising = False
scene.cycles.use_adaptive_sampling = False
if scene.render.engine == 'BLENDER_EEVEE':
    scene.eevee.taa_render_samples = 32
scene.render.resolution_x = scene.render.resolution_y = 16
scene.render.resolution_percentage = 100
scene.render.image_settings.file_format = 'OPEN_EXR'
scene.render.image_settings.color_depth = '32'
scene.world = None

mount = addon.assets.game_mount.GameMount(install)
document = addon.bsp.bsp_lightmap_io.parse_document(
    mount.find('maps/sp_a2_triple_laser.bsp').data, 'sp_a2_triple_laser.bsp')
names = ('/models/props_lab/glasswindow_observation', '/GLASS/GLASSWINDOW_REFRACT01')
models = addon.models.prop_import._Models(install, True, document, mount)
prop_materials = [models.material(name, True) for name in names]
assert not models.warnings, models.warnings


def pane(name, material_name):
    mesh = bpy.data.meshes.new(name)
    mesh.from_pydata([(-.5, -.5, 0), (.5, -.5, 0), (.5, .5, 0), (-.5, .5, 0)], [], [(0, 1, 2, 3)])
    mesh.uv_layers.new(name='material')
    material = bpy.data.materials.new(name)
    mesh.materials.append(material)
    obj = bpy.data.objects.new(name, mesh)
    scene.collection.objects.link(obj)
    obj['vmt_name'] = material_name
    obj['sbsp_schema'] = 1
    obj['sbsp_face_index'] = 0
    obj.location = (1, 0, 1.5)
    return obj


panes = [pane('Portal glass ' + str(i), name) for i, name in enumerate(names)]
result = addon.assets.texture_import.assign_vmt_textures_to_objects(install, panes, document=document, mount=mount)
assert result['objects'] == 2 and not result['warnings'], result
brush_materials = [obj.material_slots[0].material for obj in panes]
for material in prop_materials + brush_materials:
    assert material.get('sbsp_refract_material') and material['sbsp_vmt_shader'] == 'refract'
    assert material['sbsp_normal_image'].colorspace_settings.name == 'Non-Color'
    assert material.node_tree.nodes.get('Source refract transmission')
    assert material.node_tree.nodes.get('Source refract shadow pass')
    assert not material.use_backface_culling
assert prop_materials[0].get('sbsp_base_image') is None
assert prop_materials[1].get('sbsp_base_image') is not None
assert brush_materials[0].get('sbsp_base_image') is None
assert brush_materials[1].get('sbsp_base_image') is not None
for mode in ('GAME', 'BLENDER'):
    addon.lightmaps.lightmap_preview.set_scene_lighting(scene, mode)
    assert all(obj.material_slots[0].material.node_tree.nodes.get('Source refract transmission') for obj in panes)

# The camera looks straight down at a diffuse receiver. The spotlight is offset,
# so a pane intersects its shadow ray without intersecting the camera ray.
bpy.ops.mesh.primitive_plane_add(size=4)
receiver = bpy.context.object
white = bpy.data.materials.new('White receiver')
bsdf = white.node_tree.nodes.get('Principled BSDF')
bsdf.inputs['Base Color'].default_value = (1, 1, 1, 1)
bsdf.inputs['Roughness'].default_value = 1
receiver.data.materials.append(white)
lamp_data = bpy.data.lights.new('Spot through glass', 'SPOT')
lamp_data.energy = 500; lamp_data.spot_size = 1.2; lamp_data.shadow_soft_size = 0
lamp = bpy.data.objects.new('Spot through glass', lamp_data)
scene.collection.objects.link(lamp); lamp.location = (2, 0, 3)
lamp.rotation_euler = (Vector((0, 0, 0)) - lamp.location).to_track_quat('-Z', 'Y').to_euler()
camera_data = bpy.data.cameras.new('Camera'); camera_data.type = 'ORTHO'; camera_data.ortho_scale = 1
camera = bpy.data.objects.new('Camera', camera_data); camera.location = (0, 0, 5)
scene.collection.objects.link(camera); scene.camera = camera
blocker = panes[0]
panes[1].hide_render = True

with tempfile.TemporaryDirectory(dir=ROOT, ignore_cleanup_errors=True) as directory:
    scene.render.filepath = str(Path(directory) / 'refract.exr')
    def sample():
        bpy.ops.render.render(write_still=True)
        image = bpy.data.images.load(scene.render.filepath, check_existing=False)
        pixel = tuple(image.pixels[(8 * 16 + 8) * 4: (8 * 16 + 8) * 4 + 3])
        bpy.data.images.remove(image)
        return sum(pixel) / 3

    blocker.hide_render = True
    clear = sample()
    blocker.hide_render = False
    opaque = bpy.data.materials.new('Opaque control')
    opaque.node_tree.nodes.get('Principled BSDF').inputs['Base Color'].default_value = (0, 0, 0, 1)
    opaque.node_tree.nodes.get('Principled BSDF').inputs['Specular IOR Level'].default_value = 0
    blocker.data.materials[0] = opaque
    blocked = sample()
    assert clear > .01 and blocked < clear * .05, (clear, blocked)
    for material in prop_materials + brush_materials:
        blocker.data.materials[0] = material
        transmitted = sample()
        assert transmitted > clear * .9, (material.name, clear, transmitted)
        print('PORTAL2_REFRACT_SPOT_OK', material.name, clear, transmitted, flush=True)

    # The camera must also see the scene through both material variants.
    white.node_tree.nodes.clear()
    emission = white.node_tree.nodes.new('ShaderNodeEmission')
    emission.inputs['Color'].default_value = (.2, .4, .8, 1)
    output = white.node_tree.nodes.new('ShaderNodeOutputMaterial')
    white.node_tree.links.new(emission.outputs[0], output.inputs['Surface'])
    lamp.hide_render = True
    blocker.location = (0, 0, 1.5)
    blocker.hide_render = True
    clear = sample()
    blocker.hide_render = False
    for material in (prop_materials[0], brush_materials[1]):
        blocker.data.materials[0] = material
        through = sample()
        assert through > clear * .7, (material.name, clear, through)
        print('PORTAL2_REFRACT_VISIBLE_OK', material.name, clear, through, flush=True)

    # Measure the map's actual static Spot 24 at a known distance, with no
    # blockers or ambient light. The separate runtime projector is not imported.
    white.node_tree.nodes.clear()
    diffuse = white.node_tree.nodes.new('ShaderNodeBsdfDiffuse')
    diffuse.inputs['Color'].default_value = (1, 1, 1, 1)
    output = white.node_tree.nodes.new('ShaderNodeOutputMaterial')
    white.node_tree.links.new(diffuse.outputs[0], output.inputs['Surface'])
    blocker.hide_render = True
    receiver.scale = (100, 100, 100)
    camera.location = (0, 0, 500); camera_data.ortho_scale = 100
    lights, _ = addon.lighting.light_data.lights_from_document(document)
    spot = next(item for item in lights if item.kind == 'SPOT' and item.index == 24)
    distance = math.hypot(200, 300)
    spot = replace(spot, origin=(200, 0, 300), direction=(-200/distance, 0, -300/distance))
    addon.lighting.light_import.create_source_light(spot, scene.collection, {'import_id': 'spot-probe'})
    measured = sample()
    expected = sum(spot.intensity) / 3 * addon.lighting.light_data.distance_response(spot, distance) * 300 / distance
    print('PORTAL2_STATIC_SPOT_RESPONSE', scene.render.engine, measured, expected, flush=True)
    if scene.render.engine == 'CYCLES':
        assert abs(measured - expected) < expected * .12, (measured, expected)

models.cleanup()
addon.unregister()
print('SOURCE_BSP_PORTAL2_REFRACT_OK', flush=True)
