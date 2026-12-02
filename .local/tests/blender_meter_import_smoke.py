"""Check meter parenting, Source light falloff, and 3D sky portals in Blender.

Run with --background --factory-startup --python-exit-code 1 --python this_file.py.
Optionally pass -- <BSP path> [--props] to compare real imports with and without scaling.
"""
import importlib.util
import math
import os
from pathlib import Path
import sys
import tempfile

import bpy
from mathutils import Vector


ROOT = Path(__file__).resolve().parents[2] / 'addon'
TEST_TMP = Path(os.environ.get('SBSP_TEST_TMP', Path(__file__).resolve().parents[1] / 'tmp'))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_skybox_data import document

spec = importlib.util.spec_from_file_location('sbsp_meter_test', ROOT / '__init__.py',
                                             submodule_search_locations=[str(ROOT)])
addon = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = addon
spec.loader.exec_module(addon)
addon.register()
from sbsp_meter_test.lighting.light_data import SourceLight, angular_response
from sbsp_meter_test.lighting.light_import import create_source_light
assert not bpy.ops.import_scene.tf2_bsp_faces_lightmaps.get_rna_type().properties['convert_to_meters'].default


def close(actual, expected, tolerance=1e-5):
    assert abs(actual - expected) <= tolerance, (actual, expected)


def plane(name, center, size):
    x, y, z = center
    r = size / 2
    mesh = bpy.data.meshes.new(name)
    mesh.from_pydata([(x-r, y-r, z), (x+r, y-r, z),
                      (x+r, y+r, z), (x-r, y+r, z)], [], [(0, 1, 2, 3)])
    obj = bpy.data.objects.new(name, mesh)
    bpy.context.scene.collection.objects.link(obj)
    return obj


def prepare_render():
    scene = bpy.context.scene
    scene.render.engine = 'CYCLES'
    scene.cycles.device = 'CPU'
    scene.cycles.samples = 16
    scene.cycles.use_denoising = False
    scene.render.resolution_x = scene.render.resolution_y = 16
    scene.render.resolution_percentage = 100
    scene.view_settings.view_transform = 'Standard'
    scene.world = bpy.data.worlds.new('Test World')
    scene.world.node_tree.nodes['Background'].inputs['Strength'].default_value = 0
    camera_data = bpy.data.cameras.new('Test camera')
    camera_data.type = 'ORTHO'
    camera_data.clip_start = 0.0001
    camera = bpy.data.objects.new('Test camera', camera_data)
    scene.collection.objects.link(camera)
    scene.camera = camera
    return scene, camera


def measure(scene):
    with tempfile.TemporaryDirectory(dir=TEST_TMP, ignore_cleanup_errors=True) as temporary:
        path = str(Path(temporary) / 'pixel.exr')
        scene.render.image_settings.file_format = 'OPEN_EXR'
        scene.render.image_settings.color_mode = 'RGBA'
        scene.render.image_settings.color_depth = '32'
        scene.render.filepath = path
        bpy.ops.render.render(write_still=True)
        image = bpy.data.images.load(path, check_existing=False)
        pixel = tuple(image.pixels[(8 * 16 + 8) * 4:(8 * 16 + 8) * 4 + 3])
        bpy.data.images.remove(image)
        return pixel


def point_camera(camera, root, local_position, local_width):
    bpy.context.view_layer.update()
    camera.location = root.matrix_world @ Vector(local_position)
    camera.rotation_euler = root.matrix_world.to_quaternion().to_euler()
    camera.data.ortho_scale = local_width * root.matrix_world.to_scale().x


def metadata(import_id):
    return dict(import_id=import_id, source_path='fixture.bsp', source_sha256='fixture',
                lighting_mode='LDR')


# A scaled map must keep its sky-camera placement as the root moves and rotates.
bpy.ops.wm.read_factory_settings(use_empty=True)
scene, camera = prepare_render()
meta = metadata('sky-meter')
sky = plane('Main sky', (0, 0, 0), 100)
sky['sbsp_import_id'], sky['sbsp_face_index'], sky['sbsp_sky'] = meta['import_id'], 0, True
target = plane('Skybox target', (100, 0, 2), 2)
target['sbsp_import_id'] = meta['import_id']
prop = plane('Static prop', (0, 0, 0), 1)
prop['sbsp_import_id'], prop['sbsp_kind'] = meta['import_id'], 'prop_occluder'
prop.location, prop.rotation_euler, prop.scale = (20, 30, 40), (0.2, 0.4, 0.6), (2, 2, 2)
child = plane('Nested prop part', (0, 0, 0), 1)
child['sbsp_import_id'] = meta['import_id']
child.parent = prop
child.location = (4, 5, 6)
prop_matrix, child_matrix = prop.matrix_basis.copy(), child.matrix_basis.copy()
red = bpy.data.materials.new('Red emission')
red.node_tree.nodes.clear()
emission = red.node_tree.nodes.new('ShaderNodeEmission')
emission.inputs['Color'].default_value = (1, 0, 0, 1)
output = red.node_tree.nodes.new('ShaderNodeOutputMaterial')
red.node_tree.links.new(emission.outputs[0], output.inputs['Surface'])
target.data.materials.append(red)
doc = document(b'{"classname" "sky_camera" "origin" "100 0 0" "scale" "2"}')
doc.faces = [{'flags': 4}, {'flags': 4}, {'flags': 2}]
assert addon.lighting.skybox_import.setup_skybox(bpy.context, doc, meta, root_space=True)['portals'] == 1
original_vertices = tuple(tuple(vertex.co) for vertex in sky.data.vertices)
root = addon.bsp.scene_setup.parent_import_to_meter_root(bpy.context, meta)
close(root.scale.x, 0.0254)
assert sky.parent == root and target.parent == root and camera.parent is None
assert prop.parent == root and child.parent == prop
assert prop.matrix_basis == prop_matrix and child.matrix_basis == child_matrix
assert tuple(tuple(vertex.co) for vertex in sky.data.vertices) == original_vertices
for translation, rotation, scale in (((0, 0, 0), (0, 0, 0), 0.0254),
                                     ((1.3, -0.3, 0.2), (0.2, -0.3, 0.4), 0.0508)):
    root.location, root.rotation_euler, root.scale = translation, rotation, (scale,) * 3
    point_camera(camera, root, (0, 0, 10), 0.4)
    pixel = measure(scene)
    assert pixel[0] > 0.9 and pixel[1] < 0.03 and pixel[2] < 0.03, pixel


# The optional manual skybox transform uses the sky-camera origin in map space.
bpy.ops.object.select_all(action='DESELECT')
target.select_set(True)
bpy.context.view_layer.objects.active = target
before = target.matrix_world @ target.data.vertices[0].co
camera_origin = root.matrix_world @ Vector((100, 0, 0))
parse_sky_cameras = addon.bsp.bsp_io.parse_sky_cameras
try:
    addon.bsp.bsp_io.parse_sky_cameras = lambda *args, **kwargs: [dict(index=0, origin=Vector((100, 0, 0)), scale=2)]
    assert bpy.ops.tf2.apply_3d_skybox_transform(bsp_path='fixture.bsp') == {'FINISHED'}
finally:
    addon.bsp.bsp_io.parse_sky_cameras = parse_sky_cameras
after = target.matrix_world @ target.data.vertices[0].co
assert (after - (camera_origin + (before - camera_origin) * 2)).length < 1e-5


# Source lights measure world-space rays; their attenuation follows root scale.
bpy.ops.wm.read_factory_settings(use_empty=True)
scene, camera = prepare_render()
meta = metadata('light-meter')
receiver = plane('Diffuse receiver', (0, 0, 0), 1)
receiver['sbsp_import_id'] = meta['import_id']
diffuse_mat = bpy.data.materials.new('White diffuse')
diffuse_mat.node_tree.nodes.clear()
diffuse = diffuse_mat.node_tree.nodes.new('ShaderNodeBsdfDiffuse')
diffuse.inputs['Color'].default_value = (1, 1, 1, 1)
output = diffuse_mat.node_tree.nodes.new('ShaderNodeOutputMaterial')
diffuse_mat.node_tree.links.new(diffuse.outputs[0], output.inputs['Surface'])
receiver.data.materials.append(diffuse_mat)
light = SourceLight('POINT', origin=(0, 0, 20), intensity=(1, 1, 1), constant=0, linear=0.01)
obj = create_source_light(light, scene.collection, meta, normalize_direction=True)
close(obj.data.shadow_soft_size, 0.2 / addon.bsp.bsp_io.METERS_PER_HAMMER_UNIT)
node = obj.data.node_tree.nodes['Source Light']
root = addon.bsp.scene_setup.parent_import_to_meter_root(bpy.context, meta)
close(obj.data.shadow_soft_size, 0.2)
# The following attenuation checks use the ideal point-light equations.
obj.data.shadow_soft_size = 0.0
for index, scale in enumerate((0.0254, 0.0508)):
    root.scale = (scale,) * 3
    if index:
        root.location = (1, -2, 3)
        root.rotation_euler = (0.2, -0.3, 0.4)
    point_camera(camera, root, (0, 0, 10), 0.1)
    close(node.inputs['Source Units per Blender Unit'].default_value, 1 / scale, 1e-4)
    pixel = measure(scene)
    close(pixel[0], 5.0, 0.08)
    node.inputs['Spot'].default_value = 1
    node.inputs['Inner Cone (degrees)'].default_value = 10
    node.inputs['Outer Cone (degrees)'].default_value = 40
    node.inputs['Exponent'].default_value = 2
    pixel = measure(scene)
    close(pixel[0], 5.0, 0.08)
    obj.rotation_euler.y = math.radians(25)
    spot = SourceLight('SPOT', inner_cos=math.cos(math.radians(10)),
                       outer_cos=math.cos(math.radians(40)), exponent=2)
    close(measure(scene)[0], 5 * angular_response(spot, math.cos(math.radians(25))), 0.08)
    obj.rotation_euler.y = 0
    node.inputs['Spot'].default_value = 0


# Drivers and their root object survive saving and reopening the scene.
with tempfile.TemporaryDirectory(dir=TEST_TMP, ignore_cleanup_errors=True) as temporary:
    path = str(Path(temporary) / 'meter.blend')
    bpy.ops.wm.save_as_mainfile(filepath=path)
    bpy.ops.wm.open_mainfile(filepath=path)
    scene = bpy.context.scene
    root = next(obj for obj in scene.objects if obj.get('sbsp_kind') == 'map_root')
    obj = next(obj for obj in scene.objects if obj.type == 'LIGHT')
    node = obj.data.node_tree.nodes['Source Light']
    root.scale = (0.0254,) * 3
    point_camera(scene.camera, root, (0, 0, 10), 0.1)
    close(node.inputs['Source Units per Blender Unit'].default_value, 1 / 0.0254, 1e-4)
    close(measure(scene)[0], 5.0, 0.08)


# The physical conversion accounts for a scene with a non-default unit scale.
scene.unit_settings.scale_length = 0.01
other = addon.bsp.scene_setup.parent_import_to_meter_root(bpy.context, metadata('unit-setting'))
close(other.scale.x * scene.unit_settings.scale_length, 0.0254)


if '--' in sys.argv:
    path = Path(sys.argv[sys.argv.index('--') + 1])
    bpy.ops.wm.read_factory_settings(use_empty=True)
    scene = bpy.context.scene
    foreign = bpy.data.objects.new('Existing object', None)
    scene.collection.objects.link(foreign)
    foreign.location = (3, 4, 5)
    with_props = '--props' in sys.argv
    settings = dict(filepath=str(path), tf_materials_dir=str(path.parent.parent),
                    auto_load_textures=False, load_static_props=with_props,
                    load_prop_vertex_lighting=False, load_lightmap_images=False,
                    import_lights=True, import_2d_skybox=False)
    assert bpy.ops.import_scene.tf2_bsp_faces_lightmaps(**settings) == {'FINISHED'}
    first_id = scene['sbsp_import_id']
    first = [o for o in scene.objects if o.get('sbsp_import_id') == first_id]
    assert first and all(obj.parent is None for obj in first)
    assert not any(obj.get('sbsp_kind') == 'map_root' for obj in first)
    if with_props:
        assert any(obj.get('sbsp_kind') == 'prop_occluder' for obj in first)

    def object_key(obj):
        if obj.get('sbsp_kind') == 'prop_occluder':
            return ('prop', obj['sbsp_prop_index'], obj.name.split('.')[0])
        if obj.get('sbsp_kind') == 'reflection_probe':
            return ('probe', obj['sbsp_cubemap_source'], obj['sbsp_cubemap_index'])
        if obj.type == 'MESH':
            return ('mesh', obj.get('sbsp_is_displacement', False), obj.get('sbsp_face_index'),
                    obj.get('sbsp_displacement_index', -1))
        return ('light', obj.get('sbsp_light_engine'), obj.get('sbsp_worldlight_index'), obj.get('sbsp_entity_index'))

    def snapshot(obj):
        matrix = tuple(tuple(row) for row in obj.matrix_basis)
        vertices = tuple(tuple(v.co) for v in obj.data.vertices) if obj.type == 'MESH' else ()
        return matrix, vertices

    before = {object_key(obj): snapshot(obj) for obj in first}
    assert len(before) == len(first)
    assert bpy.ops.import_scene.tf2_bsp_faces_lightmaps(**settings, convert_to_meters=True) == {'FINISHED'}
    second_id = scene['sbsp_import_id']
    second = [o for o in scene.objects if o.get('sbsp_import_id') == second_id]
    roots = [obj for obj in second if obj.get('sbsp_kind') == 'map_root']
    assert len(roots) == 1
    root = roots[0]
    second.remove(root)
    close(root.scale.x, 0.0254)
    assert {object_key(obj): snapshot(obj) for obj in second} == before
    assert all(obj.parent == root for obj in second)
    assert all(obj.parent is None for obj in first) and foreign.parent is None
    assert tuple(foreign.location) == (3, 4, 5)
    portals = [obj for obj in second if obj.get('sbsp_skybox_role') == 'portal']
    if any(obj.get('sbsp_skybox_role') == 'portal' for obj in first):
        assert portals
    for obj in portals:
        nodes = obj.data.materials[0].node_tree.nodes
        assert nodes.get('World to map coordinates') and nodes.get('Map to world coordinates')
    bpy.context.view_layer.update()
    for obj in second:
        if obj.type == 'LIGHT' and obj.data.type != 'SUN' and obj.get('sbsp_light_engine') == 'CYCLES':
            node = (obj.data.node_tree.nodes.get('Source Light') or
                    obj.data.node_tree.nodes.get('Source Projector'))
            value = node.inputs['Source Units per Blender Unit'].default_value
            close(value, 1 / 0.0254, 1e-4)
    print('REAL_METER_IMPORT_OK', len(first), len(second), flush=True)

print('SOURCE_BSP_METER_IMPORT_OK', bpy.app.version_string, flush=True)
