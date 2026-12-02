"""Render portal placement, background, parallax and reload in Cycles.

Run with --background --factory-startup --python-exit-code 1 --python this_file.py.
Optionally pass -- <real BSP with a 3D skybox> for import and render checks.
"""
import hashlib
import importlib.util
import math
import os
from pathlib import Path
import struct
import sys
import tempfile

import bpy
from mathutils import Vector


root = Path(__file__).resolve().parents[2] / 'addon'
sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_skybox_data import document

spec = importlib.util.spec_from_file_location('sbsp_sky_test', root / '__init__.py',
                                             submodule_search_locations=[str(root)])
addon = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = addon
spec.loader.exec_module(addon)
addon.register()
bpy.ops.wm.read_factory_settings(use_empty=True)
scene = bpy.context.scene
scene.render.engine = 'CYCLES'
scene.cycles.device = 'CPU'
scene.cycles.samples = 8
scene.cycles.use_denoising = False
scene.cycles.transparent_max_bounces = 8
scene.render.resolution_x = scene.render.resolution_y = 16
scene.render.resolution_percentage = 100
scene.view_settings.view_transform = 'Standard'
scene.world = bpy.data.worlds.new('Blue background')
background = scene.world.node_tree.nodes.get('Background')
background.inputs['Color'].default_value = (0, 0, 1, 1)
background.inputs['Strength'].default_value = 1


def plane(name, position, size):
    bpy.ops.mesh.primitive_plane_add(size=size, location=position)
    obj = bpy.context.object
    obj.name = name
    return obj


def sky_face(name, position, face_index, import_id='sky-test'):
    obj = plane(name, position, 100)
    obj['sbsp_schema'] = 1
    obj['sbsp_import_id'] = import_id
    obj['sbsp_face_index'] = face_index
    obj['sbsp_sky'] = True
    return obj


main = sky_face('Main sky', (0, 0, 0), 0)
boundary = sky_face('Skybox boundary', (100, 0, -4), 1)
sky2d = sky_face('2D sky', (0, 0, 0), 2)
sky2d.hide_render = True
for obj in (main, boundary, sky2d):
    obj.visible_shadow = obj.visible_diffuse = False
    obj.visible_glossy = obj.visible_transmission = False
foreign = sky_face('Other import', (500, 0, 0), 0, 'foreign')
foreign_material = bpy.data.materials.new('Other import material')
foreign.data.materials.append(foreign_material)
red = plane('Near skybox object', (100, 0, 2), 0.6)
red_material = bpy.data.materials.new('Red emission')
red_nodes = red_material.node_tree.nodes
red_nodes.clear()
emission = red_nodes.new('ShaderNodeEmission')
emission.inputs['Color'].default_value = (1, 0, 0, 1)
output = red_nodes.new('ShaderNodeOutputMaterial')
red_material.node_tree.links.new(emission.outputs[0], output.inputs['Surface'])
red.data.materials.append(red_material)
backdrop = plane('Backface visibility target', (0, 0, 2), 2)
backdrop_material = bpy.data.materials.new('Green emission')
backdrop_material.node_tree.nodes.clear()
emission = backdrop_material.node_tree.nodes.new('ShaderNodeEmission')
emission.inputs['Color'].default_value = (0, 1, 0, 1)
output = backdrop_material.node_tree.nodes.new('ShaderNodeOutputMaterial')
backdrop_material.node_tree.links.new(emission.outputs[0], output.inputs['Surface'])
backdrop.data.materials.append(backdrop_material)
backdrop.hide_render = True
foreground = plane('Transparent foreground', (0, 0, 2.5), 100)
foreground_material = bpy.data.materials.new('Transparent foreground')
foreground_nodes = foreground_material.node_tree.nodes
foreground_nodes.clear()
transparent = foreground_nodes.new('ShaderNodeBsdfTransparent')
output = foreground_nodes.new('ShaderNodeOutputMaterial')
foreground_material.node_tree.links.new(transparent.outputs[0], output.inputs['Surface'])
foreground.data.materials.append(foreground_material)
foreground.hide_render = True
mirror = plane('Mirror for sky reflection', (0, 0, 5), 2)
mirror.rotation_euler.y = math.pi / 4
mirror_material = bpy.data.materials.new('Mirror')
mirror_material.node_tree.nodes.clear()
glossy = mirror_material.node_tree.nodes.new('ShaderNodeBsdfGlossy')
glossy.inputs['Color'].default_value = (1, 1, 1, 1)
glossy.inputs['Roughness'].default_value = 0
output = mirror_material.node_tree.nodes.new('ShaderNodeOutputMaterial')
mirror_material.node_tree.links.new(glossy.outputs[0], output.inputs['Surface'])
mirror.data.materials.append(mirror_material)
mirror.hide_render = True
reflected_target = plane('Reflected skybox object', (102, 0, 2.5), 2)
reflected_target.rotation_euler.y = -math.pi / 2
reflected_target.data.materials.append(red_material)
reflected_target.hide_render = True
camera_data = bpy.data.cameras.new('Test camera')
camera_data.type = 'ORTHO'
camera_data.ortho_scale = 0.4
camera = bpy.data.objects.new('Test camera', camera_data)
scene.collection.objects.link(camera)
camera.location = (0, 0, 10)
scene.camera = camera
doc = document(b'{"classname" "sky_camera" "origin" "100 0 0" "scale" "2"}')
doc.faces = [{'flags': 4}, {'flags': 4}, {'flags': 2}]
# The 2D-only face is deliberately outside the sky camera's leaf area.
leaves = bytearray(doc.blobs[10])
struct.pack_into('<HH', leaves, 32 + 20, 1, 1)
doc.blobs[10] = bytes(leaves)
result = addon.lighting.skybox_import.setup_skybox(bpy.context, doc, {'import_id': 'sky-test'})
assert (result['portals'], result['background'], result['warnings']) == (1, 2, []), result
assert main['sbsp_skybox_role'] == 'portal'
assert boundary['sbsp_skybox_role'] == sky2d['sbsp_skybox_role'] == 'background'
assert all(obj.visible_glossy and obj.visible_transmission
           and not obj.visible_shadow and not obj.visible_diffuse
           for obj in (main, boundary, sky2d))
assert foreign.data.materials[0] == foreign_material
no_camera = document(b'{"classname" "worldspawn"}')
no_camera.faces = doc.faces
assert addon.lighting.skybox_import.setup_skybox(bpy.context, no_camera, {'import_id': 'foreign'})['cameras'] == 0
assert foreign.data.materials[0] == foreign_material
broken = document(b'{"classname" "sky_camera" "origin" "100 0 0" "scale" "2"}')
broken.faces = doc.faces
broken.blobs[5] = struct.pack('<iii6h2Hhh', 0, 0, -1, *(0,) * 10)
fallback = addon.lighting.skybox_import.setup_skybox(bpy.context, broken, {'import_id': 'foreign'})
assert fallback['portals'] == 1 and 'portal-depth guard' in fallback['warnings'][0]
assert foreign['sbsp_skybox_role'] == 'portal' and main['sbsp_skybox_role'] == 'portal'
portal_material = main.data.materials[0]
assert portal_material.node_tree.nodes.get('Source 3D Sky Portal')


def measure(directory):
    path = str(Path(directory) / 'pixel.exr')
    scene.render.image_settings.file_format = 'OPEN_EXR'
    scene.render.image_settings.color_mode = 'RGBA'
    scene.render.image_settings.color_depth = '32'
    scene.render.filepath = path
    bpy.ops.render.render(write_still=True)
    image = bpy.data.images.load(path, check_existing=False)
    pixel = tuple(image.pixels[(8 * 16 + 8) * 4:(8 * 16 + 8) * 4 + 3])
    bpy.data.images.remove(image)
    return pixel


def expect_red(pixel):
    assert pixel[0] > 0.9 and pixel[1] < 0.03 and pixel[2] < 0.03, pixel


def expect_blue(pixel):
    assert pixel[0] < 0.03 and pixel[1] < 0.03 and pixel[2] > 0.9, pixel


def expect_green(pixel):
    assert pixel[0] < 0.03 and pixel[1] > 0.9 and pixel[2] < 0.03, pixel


def has_reliable_polygon_area(mesh, polygon):
    # Some compiled faces double back over the same points. Blender's float
    # area can be nonzero due to cancellation even when the true area is zero.
    points = [tuple(mesh.vertices[index].co) for index in polygon.vertices]
    origin = points[0]
    cross_products = []
    for i in range(1, len(points) - 1):
        a = [points[i][j] - origin[j] for j in range(3)]
        b = [points[i + 1][j] - origin[j] for j in range(3)]
        cross_products.append((a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2],
                               a[0] * b[1] - a[1] * b[0]))
    total = math.hypot(*(math.fsum(cross[j] for cross in cross_products) for j in range(3)))
    magnitude = math.fsum(math.hypot(*cross) for cross in cross_products)
    return magnitude > 1e-9 and total > magnitude * 1e-6


with tempfile.TemporaryDirectory(dir=os.environ.get('SBSP_TEST_TMP'), ignore_cleanup_errors=True) as temporary:
    # The red plane lies between the mapped ray origin and the mapped sky hit.
    # Starting the portal at the hit point instead would miss it completely.
    expect_red(measure(temporary))
    foreground.hide_render = False
    expect_red(measure(temporary))  # Transparent foreground must not change parallax.
    foreground.hide_render = True
    camera.data.type = 'PERSP'
    expect_red(measure(temporary))
    camera.data.type = 'ORTHO'
    # Looking at the back of the sky surface must reveal the actual geometry
    # behind it rather than teleporting the ray into the skybox.
    backdrop.hide_render = False
    camera.location.z = -10
    camera.rotation_euler.x = math.pi
    expect_green(measure(temporary))
    backdrop.hide_render = True
    camera.location.z = 10
    camera.rotation_euler.x = 0
    main.location = (5, 0, 5)
    main.rotation_euler.y = -math.pi / 2
    mirror.hide_render = False
    reflected_target.hide_render = False
    expect_red(measure(temporary))
    main.visible_glossy = False
    expect_blue(measure(temporary))
    main.visible_glossy = True
    main.location = (0, 0, 0)
    main.rotation_euler.y = 0
    mirror.hide_render = True
    reflected_target.hide_render = True
    camera.location.x = 2
    expect_blue(measure(temporary))  # Scaled camera movement gives skybox parallax.
    camera.location.x = 0
    main.hide_render = True
    sky2d.hide_render = False
    expect_blue(measure(temporary))  # SURF_SKY2D goes directly to the World.
    main.hide_render = False
    sky2d.hide_render = True
    red.hide_render = True
    boundary.data.materials[0] = portal_material  # Guard ambiguous BSP boundaries.
    expect_blue(measure(temporary))
    red.hide_render = False
    for mode in ('GAME', 'BLENDER'):
        addon.lightmaps.lightmap_preview.set_scene_lighting(scene, mode)
        assert main.data.materials[0] == portal_material
        assert portal_material.node_tree.nodes.get('Source 3D Sky Portal')
    expect_red(measure(temporary))
    path = str(Path(temporary) / 'skybox.blend')
    bpy.ops.wm.save_as_mainfile(filepath=path)
    bpy.ops.wm.open_mainfile(filepath=path)
    scene = bpy.context.scene
    assert bpy.data.objects['Main sky'].data.materials[0].node_tree.nodes.get('Source 3D Sky Portal')
    expect_red(measure(temporary))
    bpy.data.objects['Backface visibility target'].hide_render = False
    scene.camera.location.z = -10
    scene.camera.rotation_euler.x = math.pi
    expect_green(measure(temporary))

if '--' in sys.argv:
    bsp = Path(sys.argv[sys.argv.index('--') + 1])
    checksum = hashlib.sha256(bsp.read_bytes()).hexdigest()
    bpy.ops.wm.read_factory_settings(use_empty=True)
    assert bpy.ops.import_scene.tf2_bsp_faces_lightmaps(
        filepath=str(bsp), auto_load_textures=False, load_static_props=False,
        load_lightmap_images=False, import_lights=True) == {'FINISHED'}
    scene = bpy.context.scene
    import_id = scene['sbsp_import_id']
    sky = [obj for obj in scene.objects if obj.get('sbsp_import_id') == import_id and obj.get('sbsp_sky')]
    portals = [obj for obj in sky if obj.get('sbsp_skybox_role') == 'portal']
    borders = [obj for obj in sky if obj.get('sbsp_skybox_role') == 'background']
    assert portals and borders, (len(portals), len(borders))
    assert all(not obj.visible_shadow for obj in sky)
    assert all(obj.visible_glossy and obj.visible_transmission for obj in sky)
    assert all(not (obj.instance_type == 'COLLECTION' and obj.name.startswith('TF2_3DSky_'))
               for obj in scene.objects)
    map_document = addon.bsp.bsp_lightmap_io.read_document(bsp)
    planes = map_document.lump_bytes(1)
    aligned = degenerate = 0
    for obj in scene.objects:
        if (obj.type != 'MESH' or obj.get('sbsp_import_id') != import_id
                or 'sbsp_face_index' not in obj or obj.get('sbsp_is_displacement') or not obj.data.polygons):
            continue
        face = map_document.faces[obj['sbsp_face_index']]
        source_normal = Vector(struct.unpack_from('<3f', planes, face['planenum'] * 20))
        assert (Vector(obj['sbsp_normal']) - source_normal).length < 1e-6
        polygon = obj.data.polygons[0]
        if polygon.normal.length < 0.5 or not has_reliable_polygon_area(obj.data, polygon):
            degenerate += 1
            continue
        dot = polygon.normal.dot(source_normal.normalized())
        assert dot >= -1e-5, (obj.name, dot)
        aligned += dot > 0.999
    assert aligned > 100, aligned
    print('REAL_BRUSH_NORMALS_OK', aligned, 'degenerate', degenerate, flush=True)
    for mode in ('GAME', 'BLENDER'):
        addon.lightmaps.lightmap_preview.set_scene_lighting(scene, mode)
        assert all(obj.data.materials[0].node_tree.nodes.get('Source 3D Sky Portal') for obj in portals)
    assert hashlib.sha256(bsp.read_bytes()).hexdigest() == checksum
    print('REAL_SKYBOX_IMPORT', len(portals), len(borders), flush=True)
    # Find an actual map viewpoint with a clear ray to a portal, then put a
    # temporary emission target in front of that ray in the miniature skybox.
    # This exercises the imported face winding and scene geometry in Cycles.
    from sbsp_sky_test.lighting.light_data import entities_from_blob
    sky_camera = addon.lighting.skybox_import.sky_cameras_from_document(map_document)[0]
    entities = entities_from_blob(map_document.lump_bytes(0))
    starts = [item for item in entities if item.get('classname', '').startswith('info_player_')]
    starts += [item for item in entities if 'origin' in item]
    directions = [Vector(value).normalized() for value in
                  ((0, 0, 1), (0.5, 0, 1), (-0.5, 0, 1), (0, 0.5, 1), (0, -0.5, 1))]
    bpy.context.view_layer.update()
    depsgraph = bpy.context.evaluated_depsgraph_get()
    candidate = None
    for item in starts:
        try:
            start = Vector(tuple(float(x) for x in item['origin'].split())) + Vector((0, 0, 48))
        except (KeyError, TypeError, ValueError):
            continue
        if len(start) != 3:
            continue
        for direction in directions:
            pixel_origin = start + direction.to_track_quat('-Z', 'Y').to_matrix() @ Vector((0.0125, 0.0125, 0))
            hit, _, normal, _, hit_obj, _ = scene.ray_cast(depsgraph, pixel_origin, direction, distance=50000)
            if not hit or hit_obj.get('sbsp_skybox_role') != 'portal' or normal.dot(direction) >= 0:
                continue
            target_origin = Vector(sky_camera['origin']) + pixel_origin / sky_camera['scale']
            target_hit, location, _, _, _, _ = scene.ray_cast(depsgraph, target_origin, direction, distance=1000)
            distance = (location - target_origin).length if target_hit else 1000
            if distance > 0.2:
                candidate = (start, direction, target_origin, min(distance * 0.5, 8))
                break
        if candidate:
            break
    if candidate:
        start, direction, target_origin, distance = candidate
        target = plane('Real map sky test target', target_origin + direction * distance, 2)
        target.rotation_euler = direction.to_track_quat('Z', 'Y').to_euler()
        red_material = bpy.data.materials.new('Real map sky test emission')
        red_material.node_tree.nodes.clear()
        emission = red_material.node_tree.nodes.new('ShaderNodeEmission')
        emission.inputs['Color'].default_value = (1, 0, 0, 1)
        output = red_material.node_tree.nodes.new('ShaderNodeOutputMaterial')
        red_material.node_tree.links.new(emission.outputs[0], output.inputs['Surface'])
        target.data.materials.append(red_material)
        camera_data = bpy.data.cameras.new('Real map sky test camera')
        camera_data.type = 'ORTHO'
        camera_data.ortho_scale = 0.4
        camera_data.clip_start = 0.001
        camera_data.clip_end = 100000
        camera = bpy.data.objects.new('Real map sky test camera', camera_data)
        scene.collection.objects.link(camera)
        camera.location = start
        camera.rotation_euler = direction.to_track_quat('-Z', 'Y').to_euler()
        scene.camera = camera
        scene.render.engine = 'CYCLES'
        scene.cycles.device = 'CPU'
        scene.cycles.samples = 8
        scene.cycles.use_denoising = False
        scene.render.resolution_x = scene.render.resolution_y = 16
        scene.render.resolution_percentage = 100
        bpy.context.view_layer.update()
        depsgraph = bpy.context.evaluated_depsgraph_get()
        pixel_origin = start + camera.rotation_euler.to_matrix() @ Vector((0.0125, 0.0125, 0))
        sample_hit = scene.ray_cast(depsgraph, pixel_origin, direction, distance=50000)
        mapped_origin = Vector(sky_camera['origin']) + pixel_origin / sky_camera['scale']
        sample_sky = scene.ray_cast(depsgraph, mapped_origin, direction, distance=1000)
        assert sample_hit[0] and sample_hit[4].get('sbsp_skybox_role') == 'portal'
        assert sample_sky[0] and sample_sky[4] == target
        with tempfile.TemporaryDirectory(dir=os.environ.get('SBSP_TEST_TMP'), ignore_cleanup_errors=True) as temporary:
            expect_red(measure(temporary))
            control = next(obj for obj in scene.objects if obj.get('sbsp_kind') == 'sky_camera'
                           and obj.get('sbsp_import_id') == import_id)
            target_world = target.matrix_world.copy()
            target.parent = control
            target.matrix_world = target_world
            control.location += Vector((20000, 7000, 500))
            bpy.context.view_layer.update()
            expect_red(measure(temporary))
            print('REAL_SKYBOX_MOVED_RENDER_OK', flush=True)
        print('REAL_SKYBOX_RENDER_OK', flush=True)
    else:
        print('REAL_SKYBOX_RENDER_SKIPPED: no unobstructed sample viewpoint', flush=True)
    bpy.ops.wm.read_factory_settings(use_empty=True)
    assert bpy.ops.import_scene.tf2_bsp_faces_lightmaps(
        filepath=str(bsp), auto_load_textures=False, load_static_props=False,
        load_lightmap_images=False, import_lights=False, import_3d_skybox=False,
        import_2d_skybox=False) == {'FINISHED'}
    sky = [obj for obj in bpy.context.scene.objects if obj.get('sbsp_sky')]
    assert sky and not any(obj.get('sbsp_skybox_role') for obj in sky)
    assert all(obj.visible_shadow for obj in sky)
    assert hashlib.sha256(bsp.read_bytes()).hexdigest() == checksum
    print('REAL_SKYBOX_DISABLED_OK', len(sky), flush=True)

print('SOURCE_BSP_SKYBOX_OK', bpy.app.version_string, flush=True)
