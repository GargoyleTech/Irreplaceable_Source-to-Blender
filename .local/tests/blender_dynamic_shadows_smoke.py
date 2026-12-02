"""Import/render regression for lightmap shadow compositing (Blender 5.x)."""

import importlib.util
from pathlib import Path
import struct
import sys
import tempfile

import bpy
from mathutils import Vector
import numpy as np


ROOT = Path(__file__).resolve().parents[2] / 'addon'
sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_bsp_lightmap_io import fixture

spec = importlib.util.spec_from_file_location('sbsp_shadows', ROOT / '__init__.py',
                                             submodule_search_locations=[str(ROOT)])
addon = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = addon
spec.loader.exec_module(addon)
addon.register()
from sbsp_shadows.lighting import dynamic_shadows as shadows


def map_bytes():
    raw = bytearray(fixture())
    payloads = {
        1: struct.pack('<4fi', 0, 0, 1, 0, 2),
        3: struct.pack('<12f', -5, -5, 0, 5, -5, 0, 5, 5, 0, -5, 5, 0),
        12: struct.pack('<8H', 0, 1, 1, 2, 2, 3, 3, 0),
        13: struct.pack('<4i', 0, 1, 2, 3),
    }
    for index, payload in payloads.items():
        struct.pack_into('<iiiI', raw, 8 + index * 16, len(raw), len(payload), 0, 0)
        raw.extend(payload)
    return bytes(raw)


def import_map(path, **options):
    settings = dict(filepath=str(path), auto_load_textures=False, load_static_props=False,
                    import_lights=False, import_2d_skybox=False, import_3d_skybox=False)
    settings.update(options)
    assert bpy.ops.import_scene.tf2_bsp_faces_lightmaps(**settings) == {'FINISHED'}


def render(scene, directory, name):
    scene.render.filepath = str(directory / (name + '.exr'))
    bpy.context.view_layer.update()
    bpy.ops.render.render(write_still=True)
    image = bpy.data.images.load(scene.render.filepath, check_existing=False)
    pixels = np.array(image.pixels[:], dtype=np.float32).reshape(64, 64, 4)
    bpy.data.images.remove(image)
    return pixels


with tempfile.TemporaryDirectory(prefix='sbsp-shadows-') as temporary:
    directory = Path(temporary)
    path = directory / 'floor.bsp'
    path.write_bytes(map_bytes())
    bpy.ops.wm.read_factory_settings(use_empty=True)
    scene = bpy.context.scene
    scene.sbsp_lighting_preview = 'GAME'
    import_map(path, setup_lightmap_shadows=True)
    assert scene.get('sbsp_shadow_setup_version') == shadows.VERSION
    assert scene.render.engine == 'CYCLES'
    assert len(scene.view_layers) == 2
    base = scene.view_layers[scene['sbsp_shadow_base_layer']]
    shadow = scene.view_layers[scene['sbsp_shadow_layer']]
    catchers = next(c for c in scene.collection.children if c.get(shadows.ROLE) == 'catchers')
    assert len(catchers.objects) == 1
    proxy = catchers.objects[0]
    source = proxy[shadows.SOURCE]
    assert proxy.data == source.data and proxy.is_shadow_catcher
    assert not proxy.get('sbsp_schema') and not proxy.get('sbsp_import_id')
    assert proxy.constraints[0].target == source
    assert proxy.material_slots[0].link == 'OBJECT'
    assert proxy.material_slots[0].material != source.material_slots[0].material
    assert shadows._layer_collection(base.layer_collection, catchers).exclude
    assert not shadows._layer_collection(shadow.layer_collection, catchers).exclude
    assert shadow.cycles.use_pass_shadow_catcher
    assert source.material_slots[0].material['sbsp_use_game_lightmaps']

    # Repeated setup and map imports reuse the layer/nodes without duplicating
    # existing proxies. Export identities remain exclusive to real map meshes.
    nodes_before = len(scene.compositing_node_group.nodes)
    assert shadows.setup_dynamic_shadows(bpy.context) == 1
    assert len(catchers.objects) == 1 and len(scene.view_layers) == 2
    assert len(scene.compositing_node_group.nodes) == nodes_before
    foreign = bpy.data.objects.new('Unrelated object', None)
    scene.collection.objects.link(foreign)

    # Existing static geometry belongs to the catcher's reference lighting,
    # including surfaces that themselves fall back to live lighting.
    bpy.ops.mesh.primitive_cube_add(size=1, location=(2, 1.5, 0.5))
    static = bpy.context.object
    static['sbsp_schema'] = 1
    static.name = 'Existing static prop'
    static_material = bpy.data.materials.new('Existing static material')
    static.data.materials.append(static_material)
    assert shadows.setup_dynamic_shadows(bpy.context) == 2
    assert len(catchers.objects) == 2

    camera = bpy.data.objects.new('Camera', bpy.data.cameras.new('Camera'))
    scene.collection.objects.link(camera)
    camera.location = (0, 0, 12)
    camera.data.type = 'ORTHO'
    camera.data.ortho_scale = 8
    scene.camera = camera
    sun = bpy.data.objects.new('Test sun', bpy.data.lights.new('Test sun', 'SUN'))
    sun.data.energy = 2
    sun.data.angle = 0
    sun.rotation_euler = Vector((-1, 0, 2)).to_track_quat('Z', 'Y').to_euler()
    scene.collection.objects.link(sun)
    scene.world = bpy.data.worlds.new('Ambient')
    scene.world.node_tree.nodes['Background'].inputs['Strength'].default_value = 0.15
    scene.cycles.samples = 64
    scene.cycles.use_denoising = False
    scene.cycles.use_adaptive_sampling = False
    scene.cycles.seed = 0
    scene.cycles.device = 'CPU'
    scene.render.resolution_x = scene.render.resolution_y = 64
    scene.render.resolution_percentage = 100
    scene.render.image_settings.file_format = 'OPEN_EXR'
    scene.render.image_settings.color_depth = '32'
    scene.render.image_settings.color_mode = 'RGBA'

    scene.sbsp_dynamic_shadows = False
    plain = render(scene, directory, 'plain')
    scene.sbsp_dynamic_shadows = True
    empty = render(scene, directory, 'no_models')
    print('EMPTY_DIFFERENCE', np.max(np.abs(empty - plain)), flush=True)
    assert np.max(np.abs(empty - plain)) < 0.01

    # Added objects need no special collection, linking or material setup.
    bpy.ops.mesh.primitive_cube_add(size=1, location=(-0.7, 0, 0.5))
    model = bpy.context.object
    material = bpy.data.materials.new('New model')
    material.diffuse_color = (0.7, 0.3, 0.1, 1)
    model.data.materials.append(material)
    scene.sbsp_dynamic_shadows = False
    unshadowed = render(scene, directory, 'model_without_shadows')
    scene.sbsp_dynamic_shadows = True
    result = render(scene, directory, 'model_with_shadows')
    delta = unshadowed[:, :, :3] - result[:, :, :3]
    print('SHADOW_DELTA', float(np.max(delta)), 'MODEL_DELTA',
          float(np.max(np.abs(result[30:34, 24:28] - unshadowed[30:34, 24:28]))), flush=True)
    assert np.max(delta[27:37, 30:38]) > 0.08, 'New model did not shadow the lightmap'
    assert np.max(np.abs(result[30:34, 24:28] - unshadowed[30:34, 24:28])) < 0.01
    assert np.max(np.abs(result[5:15, 5:15] - unshadowed[5:15, 5:15])) < 0.01

    # A single surface can opt out of stored lighting while its scene remains
    # in Game mode. Its live Cycles shadow must not be multiplied a second time.
    source_material = source.material_slots[0].material
    source_material['sbsp_use_game_lightmaps'] = False
    source_material.update_tag()
    live = render(scene, directory, 'live_material')
    scene.sbsp_dynamic_shadows = False
    live_reference = render(scene, directory, 'live_material_reference')
    assert np.max(np.abs(live - live_reference)) < 0.01
    source_material['sbsp_use_game_lightmaps'] = True
    source_material.update_tag()
    scene.sbsp_dynamic_shadows = True

    # Disable automatically in Blender-lit mode, then restore after save/reload.
    scene.sbsp_lighting_preview = 'BLENDER'
    assert not scene[shadows.ACTIVE] and not shadow.use
    scene.sbsp_lighting_preview = 'GAME'
    assert scene[shadows.ACTIVE] and shadow.use
    saved_reference = render(scene, directory, 'before_save')
    blend_path = directory / 'shadows.blend'
    bpy.ops.wm.save_as_mainfile(filepath=str(blend_path))
    bpy.ops.wm.open_mainfile(filepath=str(blend_path))
    scene = bpy.context.scene
    restored = render(scene, directory, 'restored')
    assert np.max(np.abs(restored - saved_reference)) < 0.01
    import_map(path, convert_to_meters=True, setup_lightmap_shadows=True)
    assert len(scene.view_layers) == 2
    assert len(scene.compositing_node_group.nodes) == nodes_before
    assert len(next(c for c in scene.collection.children
                    if c.get(shadows.ROLE) == 'catchers').objects) == 3
    assert bpy.data.objects.get('Unrelated object') is not None
    bpy.context.view_layer.update()
    with bpy.context.temp_override(view_layer=scene.view_layers[scene['sbsp_shadow_layer']]):
        depsgraph = bpy.context.evaluated_depsgraph_get()
        for proxy in next(c for c in scene.collection.children
                          if c.get(shadows.ROLE) == 'catchers').objects:
            assert np.max(np.abs(np.array(proxy.evaluated_get(depsgraph).matrix_world) -
                                 np.array(proxy[shadows.SOURCE].evaluated_get(depsgraph).matrix_world))) < 1e-6

    # Insert before existing effects, preserving their nodes and output wiring.
    tree = scene.compositing_node_group
    render_node = next(n for n in tree.nodes if n.bl_idname == 'CompositorNodeRLayers'
                       and not n.get(shadows.ROLE))
    output = next(n for n in tree.nodes if n.bl_idname == 'NodeGroupOutput')
    effect = tree.nodes.new('ShaderNodeGamma')
    effect.inputs['Gamma'].default_value = 1.7
    tree.links.new(render_node.outputs['Image'], effect.inputs['Color'])
    tree.links.new(effect.outputs['Color'], output.inputs['Image'])
    shadows.setup_dynamic_shadows(bpy.context)
    assert effect.inputs['Color'].links[0].from_node.get(shadows.ROLE) == 'multiply'
    assert output.inputs['Image'].links[0].from_node == effect
    assert effect.inputs['Gamma'].default_value == np.float32(1.7)

    # Default imports, explicit opt-out and missing lightmaps skip the setup.
    for options in ({}, {'setup_lightmap_shadows': False},
                    {'setup_lightmap_shadows': True, 'load_lightmap_images': False}):
        bpy.ops.wm.read_factory_settings(use_empty=True)
        import_map(path, **options)
        assert not bpy.context.scene.get('sbsp_shadow_setup_version')
        assert bpy.context.scene.compositing_node_group is None

addon.unregister()
assert not any(getattr(h, 'sbsp_dynamic_shadow_handler', False)
               for handlers in (bpy.app.handlers.load_post, bpy.app.handlers.render_pre)
               for h in handlers)
print('SOURCE_BSP_DYNAMIC_SHADOWS_OK', bpy.app.version_string, flush=True)
