"""Render all six sky directions, HDR, transforms and lighting isolation."""
import importlib.util
import math
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace

import bpy
from mathutils import Vector


ROOT = Path(__file__).resolve().parents[2] / 'addon'
spec = importlib.util.spec_from_file_location('sbsp_2d_test', ROOT / '__init__.py',
                                             submodule_search_locations=[str(ROOT)])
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
scene.cycles.use_adaptive_sampling = False
scene.render.resolution_x = scene.render.resolution_y = 1
scene.render.resolution_percentage = 100
scene.view_settings.view_transform = 'Standard'
old_world = bpy.data.worlds.new('Existing world')
old_world.node_tree.nodes['Background'].inputs['Color'].default_value = (0.2, 0.3, 0.4, 1)
old_world.node_tree.nodes['Background'].inputs['Strength'].default_value = 1
scene.world = old_world
camera_data = bpy.data.cameras.new('Sky camera')
camera_data.type = 'ORTHO'
camera_data.ortho_scale = 0.01
camera = bpy.data.objects.new('Sky camera', camera_data)
scene.collection.objects.link(camera)
scene.camera = camera


class FakeLoader:
    def load_bytes(self, data, source, role):
        return data


def make_image(name, side, rgba=None):
    size = 32
    image = bpy.data.images.new(name, width=size, height=size, alpha=True, float_buffer=True, is_data=True)
    image.alpha_mode = 'CHANNEL_PACKED'
    pixels = []
    for y in range(size):
        for x in range(size):
            pixels.extend(rgba or ((x + 0.5) / size, (y + 0.5) / size, side / 10, 1))
    image.pixels.foreach_set(pixels)
    image.update()
    image.pack()
    image['sbsp_vtf_flags'] = 0xC
    return image


def sky_fixture(transform=None, compressed=False):
    sky = {'name': 'fixture', 'faces': {}}
    for index, name in enumerate(('rt', 'lf', 'bk', 'ft', 'up', 'dn'), 1):
        image = make_image('Fixture ' + name, index,
                           (0.25, 0.5, 0.75, 0.5) if compressed else None)
        sky['faces'][name] = {'texture': SimpleNamespace(data=image, source=name),
                              'parameter': '$hdrcompressedtexture' if compressed else '$basetexture',
                              'values': {'$basetexturetransform': transform} if transform else {}}
    return sky


def group(sky):
    result, warnings = addon.lighting.skybox_nodes.create_sky_group(sky, 'sky-test', FakeLoader())
    assert result and not warnings, warnings
    for link in result.links:
        assert link.from_node.location.x + link.from_node.width + 50 <= link.to_node.location.x, (
            link.from_node.name, link.to_node.name)
    positioned = list(result.nodes)
    for index, node in enumerate(positioned):
        for other in positioned[index + 1:]:
            if abs(node.location.x - other.location.x) < 1e-4:
                assert abs(node.location.y - other.location.y) >= 120, (node.name, other.name)
    return result


def render(directory, direction):
    camera.rotation_euler = Vector(direction).to_track_quat('-Z', 'Y').to_euler()
    scene.render.filepath = str(Path(directory) / 'sky.exr')
    scene.render.image_settings.file_format = 'OPEN_EXR'
    scene.render.image_settings.color_mode = 'RGBA'
    scene.render.image_settings.color_depth = '32'
    bpy.ops.render.render(write_still=True)
    image = bpy.data.images.load(scene.render.filepath, check_existing=False)
    pixel = tuple(image.pixels[:3])
    bpy.data.images.remove(image)
    return pixel


def close(actual, expected, tolerance=0.025):
    assert max(abs(a - b) for a, b in zip(actual, expected)) < tolerance, (actual, expected)


with tempfile.TemporaryDirectory(dir=os.environ.get('SBSP_TEST_TMP'), ignore_cleanup_errors=True) as temporary:
    source_group = group(sky_fixture())
    assert len(source_group.nodes) <= 29
    assert sum(node.bl_idname == 'ShaderNodeMapRange' for node in source_group.nodes) == 1
    assert sum(node.bl_idname == 'ShaderNodeTexImage' for node in source_group.nodes) == 6
    expected_y = {'Direction signs': -300, 'UV RT': 1050, 'UV DN': -1050,
                  'Select X face': 840, 'Select sky face': -210, 'Sky color': -210}
    for name, expected in expected_y.items():
        assert abs(source_group.nodes[name].location.y - expected) < 1e-4, name
    identity = group(sky_fixture('center 0 0 scale 1 1 rotate 0 translate 0 0'))
    assert len(identity.nodes) == len(source_group.nodes)
    sky_world = addon.lighting.skybox_nodes.install_sky_world(bpy.context, source_group, {'import_id': 'sky-test'})
    assert sky_world != old_world and scene.world == sky_world
    close(old_world.node_tree.nodes['Background'].inputs['Color'].default_value[:3], (0.2, 0.3, 0.4))
    directions = [((1, 0.4, 0.2), (0.3, 0.6, 0.1)),
                  ((-1, -0.4, 0.2), (0.3, 0.6, 0.2)),
                  ((0.4, 1, 0.2), (0.7, 0.6, 0.3)),
                  ((-0.4, -1, 0.2), (0.7, 0.6, 0.4)),
                  ((0.2, 0.4, 1), (0.3, 0.4, 0.5)),
                  ((0.2, 0.4, -1), (0.3, 0.6, 0.6))]
    for direction, expected in directions:
        close(render(temporary, direction), expected)

    transformed = group(sky_fixture('center 0 0 scale 1 2 rotate 0 translate 0 0'))
    addon.lighting.skybox_nodes.install_sky_world(bpy.context, transformed, {'import_id': 'transformed'})
    close(render(temporary, (1, 0.4, 0.2)), (0.3, 0.2, 0.1))

    transform = 'center 0.25 0.7 scale 0.6 1.3 rotate 37 translate 0.15 -0.2'
    rotated = group(sky_fixture(transform))
    assert sum(node.bl_idname == 'ShaderNodeMapping' for node in rotated.nodes) == 6
    addon.lighting.skybox_nodes.install_sky_world(bpy.context, rotated, {'import_id': 'rotated'})
    inset = .5 - 1 / 512
    u, v = .5 - inset * .4, .5 + inset * .2
    x, y = (u - .25) * .6, (v - .3) * 1.3
    angle = -math.radians(37)
    expected = (.4 + math.cos(angle) * x - math.sin(angle) * y,
                .5 + math.sin(angle) * x + math.cos(angle) * y, .1)
    close(render(temporary, (1, 0.4, 0.2)), expected, .001)

    tinted_sky = sky_fixture()
    for record in tinted_sky['faces'].values():
        record['values']['$color'] = '[0.5 0.5 0.5]'
    tinted = group(tinted_sky)
    addon.lighting.skybox_nodes.install_sky_world(bpy.context, tinted, {'import_id': 'tinted'})
    close(render(temporary, (1, 0.4, 0.2)), (.15, .3, .05))

    animated_sky = sky_fixture()
    animated_sky['faces']['rt']['values']['proxies'] = [
        ('TextureScroll', {'texturescrollvar': '$basetexturetransform', 'texturescrollrate': '0.25',
                           'texturescrollangle': '0', 'texturescale': '1'})]
    animated = group(animated_sky)
    addon.lighting.skybox_nodes.install_sky_world(bpy.context, animated, {'import_id': 'animated'})
    scene.frame_set(1)
    close(render(temporary, (1, 0.4, 0.2)), (0.3, 0.6, 0.1))
    scene.frame_set(25)
    close(render(temporary, (1, 0.4, 0.2)), (0.55, 0.6, 0.1))
    scene.frame_set(1)

    incomplete_sky = sky_fixture()
    del incomplete_sky['faces']['rt']
    incomplete = group(incomplete_sky)
    addon.lighting.skybox_nodes.install_sky_world(bpy.context, incomplete, {'import_id': 'missing'})
    close(render(temporary, (1, 0, 0)), (1, 0, 1))

    encoded = group(sky_fixture(compressed=True))
    addon.lighting.skybox_nodes.install_sky_world(bpy.context, encoded, {'import_id': 'hdr'})
    close(render(temporary, (1, 0, 0)), (1, 2, 3), 0.03)
    encoded.use_fake_user = True
    encoded_name = encoded.name

    # Source decodes RGB-scale values before bilinear interpolation.
    mixed = sky_fixture(compressed=True)
    image = mixed['faces']['rt']['texture'].data
    pixels = []
    for y in range(32):
        for x in range(32):
            pixels.extend((1, 0, 0, 0) if x < 16 else (0, 0, 1, 1))
    image.pixels.foreach_set(pixels)
    image.update()
    mixed_group = group(mixed)
    addon.lighting.skybox_nodes.install_sky_world(bpy.context, mixed_group, {'import_id': 'rgbm-filter'})
    close(render(temporary, (1, 0, 0)), (0, 0, 4), 0.03)

    # Some Source skies use three exposure textures instead of RGB-scale.
    exposures = sky_fixture()
    for side, record in exposures['faces'].items():
        record['parameter'] = '$hdrcompressedtexture0'
        record['textures'] = [SimpleNamespace(data=make_image(side + str(index), 0, rgba), source=side + str(index))
                              for index, rgba in enumerate(((0.4, 0.4, 0.4, 1),
                                                            (0.2, 0.6, 0.1, 1),
                                                            (0.05, 0.01, 0.2, 1)))]
    multi = group(exposures)
    addon.lighting.skybox_nodes.install_sky_world(bpy.context, multi, {'import_id': 'exposure'})
    close(render(temporary, (1, 0, 0)), (0.8, 1.2, 3.2), 0.03)

    # Sky display must not add its texture as diffuse lighting to the old World.
    bpy.ops.mesh.primitive_plane_add(size=10)
    receiver = bpy.context.object
    receiver_mat = bpy.data.materials.new('Diffuse receiver')
    receiver_mat.node_tree.nodes.clear()
    diffuse = receiver_mat.node_tree.nodes.new('ShaderNodeBsdfDiffuse')
    diffuse.inputs['Color'].default_value = (1, 1, 1, 1)
    output = receiver_mat.node_tree.nodes.new('ShaderNodeOutputMaterial')
    receiver_mat.node_tree.links.new(diffuse.outputs[0], output.inputs['Surface'])
    receiver.data.materials.append(receiver_mat)
    camera.location = (0, 0, 1)
    scene.world = old_world
    old_lighting = render(temporary, (0, 0, -1))
    scene.world = sky_world
    close(render(temporary, (0, 0, -1)), old_lighting, 0.04)
    scene.world = None
    no_world_lighting = render(temporary, (0, 0, -1))
    addon.lighting.skybox_nodes.install_sky_world(bpy.context, source_group, {'import_id': 'no-world'})
    close(render(temporary, (0, 0, -1)), no_world_lighting, 0.04)

    # A map without a sky camera assigns 2D sky to its sky faces.
    receiver['sbsp_sky'] = True
    receiver['sbsp_face_index'] = 0
    receiver['sbsp_import_id'] = 'sky-test'
    document = SimpleNamespace(faces=[{'flags': addon.lighting.skybox_data.SURF_SKY}],
                               lump_bytes=lambda index: b'')
    result = addon.lighting.skybox_import.setup_skybox(bpy.context, document, {'import_id': 'sky-test'},
                                             sky_group=source_group)
    assert result['cameras'] == 0 and result['background'] == 1
    assert receiver['sbsp_skybox_role'] == 'background'
    assert receiver.data.materials[0].node_tree.nodes.get('Source 2D sky')
    # The face draws the texture without relying on World color.
    scene.world = old_world
    close(render(temporary, (0, 0, -1)), (0.5, 0.5, 0.6))
    bpy.ops.mesh.primitive_plane_add(size=10, location=(0, 0, 2))
    backdrop = bpy.context.object
    material = bpy.data.materials.new('Backface target')
    material.node_tree.nodes.clear()
    emission = material.node_tree.nodes.new('ShaderNodeEmission')
    emission.inputs['Color'].default_value = (0, 1, 0, 1)
    output = material.node_tree.nodes.new('ShaderNodeOutputMaterial')
    material.node_tree.links.new(emission.outputs[0], output.inputs['Surface'])
    backdrop.data.materials.append(material)
    camera.location = (0, 0, -1)
    close(render(temporary, (0, 0, 1)), (0, 1, 0))

    # A portal into a skybox terminates on its 2D boundary, even if the World
    # has a different color, while keeping the sky texture attached to the map.
    backdrop.hide_render = True
    receiver.data.materials[0] = addon.lighting.skybox_import.portal_material(
        {'origin': (100, 0, 0), 'scale': 1}, 'sky-test', source_group)
    bpy.ops.mesh.primitive_plane_add(size=10, location=(100, 0, -1))
    boundary = bpy.context.object
    boundary.data.materials.append(addon.lighting.skybox_import.background_material('sky-test', source_group))
    camera.location = (0, 0, 1)
    close(render(temporary, (0, 0, -1)), (0.5, 0.5, 0.6))

    scene.world = sky_world
    path = str(Path(temporary) / '2d-sky.blend')
    bpy.ops.wm.save_as_mainfile(filepath=path)
    bpy.ops.wm.open_mainfile(filepath=path)
    scene = bpy.context.scene
    camera = scene.camera
    assert scene.world.get('sbsp_skybox_2d') == 'fixture'
    close(render(temporary, (0, 0, -1)), (0.5, 0.5, 0.6))
    reloaded = bpy.data.node_groups[encoded_name].nodes['Sky RT'].image
    assert reloaded.file_format == 'OPEN_EXR' and reloaded.packed_file
    close(reloaded.pixels[:3], (1, 2, 3), 0.03)

print('SOURCE_BSP_2D_SKY_OK', bpy.app.version_string, flush=True)
