"""Source six-face sky projection and an import-owned Blender World."""
import math
from types import SimpleNamespace

import bpy

from ..materials import lmg_material as lmg
from ..lightmaps.color_management import source_color, set_scene_linear_image, source_pixels_to_scene_linear
from .skybox_assets import FACE_NAMES
from ..assets.vtf_texture import TextureLoader
from ..materials.texture_proxies import TIME_NODE


def _node(nodes, kind, name, location=None):
    node = nodes.new(kind)
    node.name = node.label = name
    if location is not None:
        node.location = location
        if len(name) > 18:
            node.width = max(node.width, 200)
    return node


def _math(nodes, links, op, a, b, name=None, location=None):
    result = lmg.math_node(nodes, links, op, a, b)
    if name:
        result.node.name = result.node.label = name
        if len(name) > 18:
            result.node.width = max(result.node.width, 200)
    if location is not None:
        result.node.location = location
    return result


def _mix(nodes, links, a, b, factor, name, location=None):
    result = lmg.mix_color(nodes, links, 'MIX', a, b, factor, name)
    if location is not None:
        result.node.location = location
    if len(name) > 18:
        result.node.width = max(result.node.width, 200)
    return result


def _layout_face_nodes(group, faces):
    """Arrange each face's optional transform, clamp and HDR nodes in a row."""
    spacing = 320
    x_start = 2240
    top = 1750
    max_depth = 0
    centers = {}
    for side in FACE_NAMES:
        face_nodes = faces[side]
        dependencies = {node: [] for node in face_nodes}
        for link in group.links:
            if link.to_node in dependencies and link.from_node in dependencies:
                dependencies[link.to_node].append(link.from_node)
        depths = {}

        def depth(node):
            if node not in depths:
                depths[node] = 1 + max((depth(parent) for parent in dependencies[node]), default=-1)
            return depths[node]

        columns = {}
        for node in face_nodes:
            column = depth(node)
            columns.setdefault(column, []).append(node)
            if not node.label:
                operation = getattr(node, 'operation', '').replace('_', ' ').title()
                node.label = f'{side.upper()} {operation or node.bl_label}'
            if len(node.label) > 18:
                node.width = max(node.width, 200)
        max_depth = max(max_depth, max(columns, default=0))
        height = max(700, max((len(column) for column in columns.values()), default=1) * 360 + 100)
        centers[side] = top - (height - 700) / 2
        for column, column_nodes in columns.items():
            for row, node in enumerate(column_nodes):
                node.location = (x_start + column * spacing, top - row * 360)
        top -= height
    time = group.nodes.get(TIME_NODE)
    if time is not None:
        time.location = (320, top - 400)
    return centers, x_start + (max_depth + 1) * spacing


def _clamp_uv(nodes, links, vector, width, height, clamp_s, clamp_t):
    separate = nodes.new('ShaderNodeSeparateXYZ')
    links.new(vector, separate.inputs['Vector'])
    combine = nodes.new('ShaderNodeCombineXYZ')
    for name, size, clamp in (('X', width, clamp_s), ('Y', height, clamp_t)):
        value = separate.outputs[name]
        if clamp:
            # REPEAT wraps exactly 1 to 0; texel-center bounds emulate a
            # clamped axis even when the other axis is set to repeat.
            edge = 0.5 / max(1, size)
            value = _math(nodes, links, 'MINIMUM', _math(nodes, links, 'MAXIMUM', value, edge), 1 - edge)
        links.new(value, combine.inputs[name])
    return combine.outputs['Vector']


def _decode_rgbm(image):
    """Decode Source's RGB-scale texels before interpolation, retaining HDR."""
    import numpy as np
    width, height = image.size
    pixels = np.empty(width * height * 4, dtype=np.float32)
    image.pixels.foreach_get(pixels)
    pixels = pixels.reshape(height, width, 4)
    pixels[:, :, :3] *= pixels[:, :, 3:4] * 8.0
    pixels[:, :, 3] = 1.0
    decoded = bpy.data.images.new(image.name + ' HDR', width=width, height=height,
                                  alpha=True, float_buffer=True)
    try:
        set_scene_linear_image(decoded)
        decoded.file_format = 'OPEN_EXR'
        decoded.pixels.foreach_set(source_pixels_to_scene_linear(pixels.ravel()))
        decoded.update()
        decoded.pack()
        decoded['sbsp_vtf_flags'] = int(image.get('sbsp_vtf_flags', 0xC))
        decoded['sbsp_texture_encoding'] = 'DECODED_SOURCE_RGBS'
        return decoded
    except Exception:
        bpy.data.images.remove(decoded)
        raise


def create_sky_group(sky, import_id, loader=None):
    """Create a directional six-texture shader group."""
    if not sky['faces']:
        return None, []
    loader = loader or TextureLoader()
    loaded = {}
    decoded = {}
    warnings = []
    for side in FACE_NAMES:
        record = sky['faces'].get(side)
        if not record:
            continue
        try:
            role = ('sky_encoded' if record['parameter'].startswith('$hdrcompressedtexture') else
                    'sky_hdr_base' if record['parameter'] == '$hdrbasetexture' else 'base')
            images = [loader.load_bytes(asset.data, asset.source, role)
                      for asset in record.get('textures', [record['texture']])]
            if record['parameter'] == '$hdrcompressedtexture':
                source = images[0]
                key = source.as_pointer()
                if key not in decoded:
                    decoded[key] = _decode_rgbm(source)
                images = [decoded[key]]
            loaded[side] = (images, record)
        except (ValueError, OSError, RuntimeError) as error:
            warnings.append(f'{side}: {error}')
    if not loaded:
        return None, warnings
    group = bpy.data.node_groups.new('Source 2D Sky - ' + sky['name'], 'ShaderNodeTree')
    group['sbsp_kind'] = 'skybox_2d'
    group['sbsp_import_id'] = import_id
    group['sbsp_sky_name'] = sky['name']
    group.interface.new_socket(name='Direction', in_out='INPUT', socket_type='NodeSocketVector')
    group.interface.new_socket(name='Color', in_out='OUTPUT', socket_type='NodeSocketColor')
    nodes, links = group.nodes, group.links
    inputs = _node(nodes, 'NodeGroupInput', 'World direction', (0, 0))
    signs = _node(nodes, 'ShaderNodeVectorMath', 'Direction signs', (320, -500))
    signs.operation = 'SIGN'
    links.new(inputs.outputs['Direction'], signs.inputs[0])
    directions = _node(nodes, 'ShaderNodeSeparateXYZ', 'Face directions', (640, -500))
    links.new(signs.outputs['Vector'], directions.inputs['Vector'])
    xpositive, ypositive, zpositive = (directions.outputs[key] for key in ('X', 'Y', 'Z'))

    absolute = _node(nodes, 'ShaderNodeVectorMath', 'Absolute direction', (320, 0))
    absolute.operation = 'ABSOLUTE'
    links.new(inputs.outputs['Direction'], absolute.inputs[0])
    axes = _node(nodes, 'ShaderNodeSeparateXYZ', 'Axis magnitudes', (640, 0))
    links.new(absolute.outputs['Vector'], axes.inputs['Vector'])
    ax, ay, az = (axes.outputs[key] for key in ('X', 'Y', 'Z'))
    xy = _math(nodes, links, 'MAXIMUM', ax, ay, 'Largest horizontal axis', (960, 0))
    largest = _math(nodes, links, 'MAXIMUM', xy, az, 'Largest axis', (1280, 0))
    major = _math(nodes, links, 'MAXIMUM', largest, 1e-8, 'Protect zero direction', (1600, 0))

    # Project all three components at once. Source sky quads end at 1/512 and
    # 511/512; keep that inset before the per-face VMT transform.
    remap = _node(nodes, 'ShaderNodeMapRange', 'Direction to inset UV', (1920, 0))
    remap.data_type = 'FLOAT_VECTOR'
    remap.clamp = False
    remap.inputs[7].default_value = (0, 0, 0)
    remap.inputs[9].default_value = (0.5, 0.5, 0.5)
    remap.inputs[10].default_value = (1 - 1.0 / 512.0,) * 3
    links.new(inputs.outputs['Direction'], remap.inputs['Vector'])
    links.new(major, remap.inputs[8])

    # Face UV axes: RT (-Y, Z), LF (Y, Z), BK (X, Z), FT (-X, Z), UP (-Y, -X), DN (-Y, X).
    rotations = {
        'rt': (0, math.pi / 2, math.pi / 2),
        'lf': (0, -math.pi / 2, -math.pi / 2),
        'bk': (-math.pi / 2, 0, 0),
        'ft': (math.pi / 2, 0, math.pi),
        'up': (0, math.pi, math.pi / 2),
        'dn': (0, 0, math.pi / 2),
    }
    colors = {}
    face_nodes = {}
    for side in FACE_NAMES:
        previous_nodes = set(nodes)
        if side not in loaded:
            missing = _node(nodes, 'ShaderNodeRGB', 'Missing sky face ' + side.upper())
            missing.outputs[0].default_value = source_color((1, 0, 1, 1))
            colors[side] = missing.outputs[0]
            face_nodes[side] = [missing]
            continue
        images, record = loaded[side]
        image = images[0]
        flags = int(image.get('sbsp_vtf_flags', 0xC))
        clamp_s, clamp_t = bool(flags & 0x4), bool(flags & 0x8)
        rotate = _node(nodes, 'ShaderNodeVectorRotate', 'UV ' + side.upper())
        rotate.rotation_type = 'EULER_XYZ'
        rotate.inputs['Center'].default_value = (0.5, 0.5, 0.5)
        rotate.inputs['Rotation'].default_value = rotations[side]
        links.new(remap.outputs['Vector'], rotate.inputs['Vector'])
        vector = rotate.outputs['Vector']
        uv_source = SimpleNamespace(outputs={'UV': vector})
        vector = lmg.transformed_uv(nodes, links, uv_source, record['values'], '$basetexturetransform',
                                    compact=True)
        if clamp_s != clamp_t:
            vector = _clamp_uv(nodes, links, vector, *image.size, clamp_s, clamp_t)
        components = []
        for index, source in enumerate(images):
            name = 'Sky ' + side.upper() + (f' exposure {index}' if len(images) > 1 else '')
            tex = _node(nodes, 'ShaderNodeTexImage', name)
            tex.image = source
            tex.extension = 'EXTEND' if clamp_s and clamp_t else 'REPEAT'
            links.new(vector, tex.inputs['Vector'])
            result = tex.outputs['Color']
            if len(images) > 1:
                scale = nodes.new('ShaderNodeVectorMath')
                scale.operation = 'SCALE'
                links.new(result, scale.inputs[0])
                scale.inputs[3].default_value = (0.25, 2.0, 16.0)[index]
                result = scale.outputs['Vector']
            components.append(result)
        result = components[0]
        for component in components[1:]:
            maximum = nodes.new('ShaderNodeVectorMath')
            maximum.operation = 'MAXIMUM'
            links.new(result, maximum.inputs[0])
            links.new(component, maximum.inputs[1])
            result = maximum.outputs['Vector']
        tint = lmg.color(record['values'], '$color')
        if tint != (1.0, 1.0, 1.0, 1.0):
            multiply = nodes.new('ShaderNodeVectorMath')
            multiply.operation = 'MULTIPLY'
            links.new(result, multiply.inputs[0])
            multiply.inputs[1].default_value = tint[:3]
            result = multiply.outputs['Vector']
        colors[side] = result
        face_nodes[side] = [node for node in nodes if node not in previous_nodes and node.name != TIME_NODE]
    centers, select_x = _layout_face_nodes(group, face_nodes)
    x_face = _mix(nodes, links, colors['lf'], colors['rt'], xpositive, 'Select X face',
                  (select_x, (centers['rt'] + centers['lf']) / 2))
    y_face = _mix(nodes, links, colors['ft'], colors['bk'], ypositive, 'Select Y face',
                  (select_x, (centers['bk'] + centers['ft']) / 2))
    z_face = _mix(nodes, links, colors['dn'], colors['up'], zpositive, 'Select Z face',
                  (select_x, (centers['up'] + centers['dn']) / 2))
    bottom = min(centers.values()) - 700
    xmajor = _math(nodes, links, 'GREATER_THAN', ax, ay, 'X is dominant horizontally', (select_x, bottom))
    zmajor = _math(nodes, links, 'GREATER_THAN', az, xy, 'Z is dominant', (select_x, bottom - 250))
    horizontal = _mix(nodes, links, y_face, x_face, xmajor, 'Select horizontal axis', (select_x + 320, 350))
    result = _mix(nodes, links, horizontal, z_face, zmajor, 'Select sky face', (select_x + 640, -350))
    output = _node(nodes, 'NodeGroupOutput', 'Sky color', (select_x + 960, -350))
    links.new(result, output.inputs['Color'])
    for node in nodes:
        node.location.y *= 0.6
    return group, warnings


def ray_direction(nodes, links):
    geometry = _node(nodes, 'ShaderNodeNewGeometry', 'Sky ray')
    direction = _node(nodes, 'ShaderNodeVectorMath', 'Sky direction')
    direction.operation = 'SCALE'
    direction.inputs[3].default_value = -1
    links.new(geometry.outputs['Incoming'], direction.inputs[0])
    return direction.outputs['Vector']


def install_sky_world(context, sky_group, import_context):
    """Show the sky to view/reflection rays while retaining existing lighting."""
    old = context.scene.world
    world = old.copy() if old else bpy.data.worlds.new('Source BSP World')
    world.name = 'Source BSP World - ' + sky_group['sbsp_sky_name']
    world['sbsp_skybox_2d'] = sky_group['sbsp_sky_name']
    world['sbsp_import_id'] = import_context['import_id']
    tree = world.node_tree
    nodes, links = tree.nodes, tree.links
    output = next((node for node in nodes if node.type == 'OUTPUT_WORLD' and node.is_active_output), None)
    if output is None:
        output = nodes.new('ShaderNodeOutputWorld')
    previous = (output.inputs['Surface'].links[0].from_socket
                if old is not None and output.inputs['Surface'].is_linked else None)
    if previous is None:
        previous_node = _node(nodes, 'ShaderNodeBackground', 'Previous World background')
        previous_node.inputs['Strength'].default_value = 0
        previous = previous_node.outputs['Background']
    sky = _node(nodes, 'ShaderNodeGroup', 'Source 2D sky')
    sky.node_tree = sky_group
    links.new(ray_direction(nodes, links), sky.inputs['Direction'])
    background = _node(nodes, 'ShaderNodeBackground', 'Source 2D sky background')
    links.new(sky.outputs['Color'], background.inputs['Color'])
    path = _node(nodes, 'ShaderNodeLightPath', 'Sky visibility')
    visible = _math(nodes, links, 'MAXIMUM', path.outputs['Is Camera Ray'], path.outputs['Is Glossy Ray'])
    visible = _math(nodes, links, 'MAXIMUM', visible, path.outputs['Is Transmission Ray'])
    mix = _node(nodes, 'ShaderNodeMixShader', 'Preserve World lighting')
    links.new(visible, mix.inputs[0])
    links.new(previous, mix.inputs[1])
    links.new(background.outputs['Background'], mix.inputs[2])
    links.new(mix.outputs[0], output.inputs['Surface'])
    context.scene.world = world
    return world
