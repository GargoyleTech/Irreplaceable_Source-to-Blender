"""Sample Source/D3D cubemap faces from a world-space direction."""
import math

import bpy
from bpy.app.handlers import persistent

from ..materials import lmg_material as lmg


SCHEMA = 2
FACE_NAMES = ('+X', '-X', '+Y', '-Y', '+Z', '-Z')
SAMPLING_VERSION = 1


def _cubic_sampling(group):
    for node in group.nodes:
        if node.bl_idname == 'ShaderNodeTexImage':
            node.interpolation = 'Cubic'
    group['sbsp_cubemap_sampling_version'] = SAMPLING_VERSION


@persistent
def upgrade_cubemap_sampling(_unused=None):
    """Update existing Source cubemaps once, retaining later user changes."""
    for group in getattr(bpy.data, 'node_groups', ()):
        if (group.is_editable and group.get('sbsp_cubemap_schema')
                and group.get('sbsp_cubemap_sampling_version') != SAMPLING_VERSION):
            _cubic_sampling(group)


upgrade_cubemap_sampling.sbsp_cubemap_sampling_handler = True


def _deferred_sampling_upgrade():
    if not hasattr(bpy.data, 'node_groups'):
        return 0.1
    upgrade_cubemap_sampling()
    return None


def register():
    for handler in tuple(bpy.app.handlers.load_post):
        if getattr(handler, 'sbsp_cubemap_sampling_handler', False):
            bpy.app.handlers.load_post.remove(handler)
    bpy.app.handlers.load_post.append(upgrade_cubemap_sampling)
    if hasattr(bpy.data, 'node_groups'):
        upgrade_cubemap_sampling()
    elif not bpy.app.timers.is_registered(_deferred_sampling_upgrade):
        bpy.app.timers.register(_deferred_sampling_upgrade, first_interval=0.0)


def unregister():
    if bpy.app.timers.is_registered(_deferred_sampling_upgrade):
        bpy.app.timers.unregister(_deferred_sampling_upgrade)
    for handler in tuple(bpy.app.handlers.load_post):
        if getattr(handler, 'sbsp_cubemap_sampling_handler', False):
            bpy.app.handlers.load_post.remove(handler)


def _node(nodes, kind, name, location):
    node = nodes.new(kind)
    node.name = node.label = name
    node.location = location
    if len(name) > 18:
        node.width = max(node.width, 200)
    return node


def _math(nodes, links, op, a, b, name, location):
    result = lmg.math_node(nodes, links, op, a, b)
    result.node.name = result.node.label = name
    result.node.location = location
    if len(name) > 18:
        result.node.width = max(result.node.width, 200)
    return result


def cubemap_group(images):
    """Return a reusable shader group for +X, -X, +Y, -Y, +Z, -Z faces."""
    if len(images) != 6 or any(image is None for image in images):
        raise ValueError('A cubemap requires six images')
    for group in bpy.data.node_groups:
        if (group.get('sbsp_cubemap_schema') == SCHEMA and
                all(group.get(f'sbsp_cubemap_face{i}') == image for i, image in enumerate(images))):
            if group.is_editable and group.get('sbsp_cubemap_sampling_version') != SAMPLING_VERSION:
                _cubic_sampling(group)
            return group
    group = bpy.data.node_groups.new('Source cubemap ' + images[0].name, 'ShaderNodeTree')
    for i, image in enumerate(images):
        group[f'sbsp_cubemap_face{i}'] = image
    group.interface.new_socket(name='Direction', in_out='INPUT', socket_type='NodeSocketVector')
    group.interface.new_socket(name='Color', in_out='OUTPUT', socket_type='NodeSocketColor')
    nodes, links = group.nodes, group.links
    inputs = _node(nodes, 'NodeGroupInput', 'Direction', (0, 0))
    signs = _node(nodes, 'ShaderNodeVectorMath', 'Direction signs', (260, -500))
    signs.operation = 'SIGN'
    links.new(inputs.outputs['Direction'], signs.inputs[0])
    separate = _node(nodes, 'ShaderNodeSeparateXYZ', 'Face directions', (520, -500))
    links.new(signs.outputs['Vector'], separate.inputs['Vector'])
    xpositive, ypositive, zpositive = (separate.outputs[name] for name in ('X', 'Y', 'Z'))

    absolute = _node(nodes, 'ShaderNodeVectorMath', 'Absolute direction', (260, 0))
    absolute.operation = 'ABSOLUTE'
    links.new(inputs.outputs['Direction'], absolute.inputs[0])
    axes = _node(nodes, 'ShaderNodeSeparateXYZ', 'Axis magnitudes', (520, 0))
    links.new(absolute.outputs['Vector'], axes.inputs['Vector'])
    ax, ay, az = (axes.outputs[name] for name in ('X', 'Y', 'Z'))
    xy = _math(nodes, links, 'MAXIMUM', ax, ay, 'Largest horizontal axis', (780, 0))
    largest = _math(nodes, links, 'MAXIMUM', xy, az, 'Largest axis', (1040, 0))
    major = _math(nodes, links, 'MAXIMUM', largest, 1e-8, 'Protect zero direction', (1300, 0))

    # Unclamped [0, major] -> [0.5, 1] projects all signed axes in one node.
    remap = _node(nodes, 'ShaderNodeMapRange', 'Direction to UV', (1560, 0))
    remap.data_type = 'FLOAT_VECTOR'
    remap.clamp = False
    remap.inputs[7].default_value = (0, 0, 0)
    remap.inputs[9].default_value = (0.5, 0.5, 0.5)
    remap.inputs[10].default_value = (1, 1, 1)
    links.new(inputs.outputs['Direction'], remap.inputs['Vector'])
    links.new(major, remap.inputs[8])

    # Rotate remapped UVs for D3D top-first faces vs Blender's flipped V (+Z needs no rotation).
    rotations = (('Y_AXIS', -math.pi / 2), ('Y_AXIS', math.pi / 2),
                 ('X_AXIS', math.pi / 2), ('X_AXIS', -math.pi / 2),
                 None, ('Y_AXIS', math.pi))
    colors = []
    for i, (image, rotation) in enumerate(zip(images, rotations)):
        row = 1250 - i * 500
        vector = remap.outputs['Vector']
        if rotation is not None:
            rotate = _node(nodes, 'ShaderNodeVectorRotate', 'UV ' + FACE_NAMES[i], (1820, row))
            rotate.rotation_type, angle = rotation
            rotate.inputs['Center'].default_value = (0.5, 0.5, 0.5)
            rotate.inputs['Angle'].default_value = angle
            links.new(vector, rotate.inputs['Vector'])
            vector = rotate.outputs['Vector']
        texture = _node(nodes, 'ShaderNodeTexImage', 'Cubemap face ' + FACE_NAMES[i], (2080, row))
        texture.image = image
        texture.interpolation = 'Cubic'
        texture.extension = 'EXTEND'
        links.new(vector, texture.inputs['Vector'])
        colors.append(texture.outputs['Color'])

    def mix(a, b, factor, name, location):
        result = lmg.mix_color(nodes, links, 'MIX', a, b, factor, name)
        result.node.location = location
        if len(name) > 18:
            result.node.width = max(result.node.width, 200)
        return result

    # Mix RGB clamps its factor to [0, 1], so negative and zero signs select
    # the negative face and positive signs select the positive face.
    xface = mix(colors[1], colors[0], xpositive, 'Select X face', (2380, 1000))
    yface = mix(colors[3], colors[2], ypositive, 'Select Y face', (2380, 0))
    zface = mix(colors[5], colors[4], zpositive, 'Select Z face', (2380, -1000))
    xmajor = _math(nodes, links, 'GREATER_THAN', ax, ay, 'X is dominant horizontally', (2380, -1800))
    zmajor = _math(nodes, links, 'GREATER_THAN', az, xy, 'Z is dominant', (2380, -2000))
    horizontal = mix(yface, xface, xmajor, 'Select horizontal axis', (2640, 400))
    result = mix(horizontal, zface, zmajor, 'Select cubemap face', (2900, -200))
    output = _node(nodes, 'NodeGroupOutput', 'Color', (3160, -200))
    links.new(result, output.inputs['Color'])
    group['sbsp_cubemap_schema'] = SCHEMA
    group['sbsp_cubemap_sampling_version'] = SAMPLING_VERSION
    return group
