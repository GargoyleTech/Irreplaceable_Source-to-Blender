"""VertexLitGeneric shader graph and VHV/PPL/baked vertex-lighting preview branches."""
import json

import bpy
from bpy.app.handlers import persistent

from . import lmg_material as lmg
from ..lightmaps.lightmap_preview import build_material, set_material_lighting
from ..models.prop_lighting import (BAKED_ATTRIBUTE, LIGHTING_ATTRIBUTE as ORIGINAL_ATTRIBUTE,
                            LIGHTMAP_KEY, BAKED_LIGHTMAP_KEY)

BAKED_PROPERTY = 'sbsp_use_baked_vertex_lighting'
SCHEMA = 1
LAYOUT_PROPERTY = 'sbsp_vertex_node_layout'
LAYOUT_VERSION = 1
PHONG_SCHEMA = 1
PHONG_PROPERTY = 'sbsp_phong_schema'


def _node_height(node):
    """Conservative editor height before Blender has drawn the node tree."""
    if node.hide:
        return 70
    height = max(150, 65 + 32 * (len(node.inputs) + len(node.outputs)))
    if node.type == 'TEX_IMAGE':
        height = max(height, 400)
    elif node.type in {'CURVE_RGB', 'CURVE_VEC'}:
        height = max(height, 400)
    return height


def layout_vertex_material(material):
    """Arrange generated nodes from their inputs on the left to output on the right."""
    tree = material if isinstance(material, bpy.types.NodeTree) else material.node_tree
    nodes = list(tree.nodes)
    downstream = {node: [] for node in nodes}
    upstream = {node: [] for node in nodes}
    for link in tree.links:
        downstream[link.from_node].append((link.to_node, link.to_socket))
        upstream[link.to_node].append(link.from_node)

    # Measure distance from each node to its furthest downstream node. This puts
    # controls immediately before the mix they operate, even in complex VMTs.
    depths, visiting = {}, set()

    def depth(node):
        if node in depths:
            return depths[node]
        if node in visiting:
            raise ValueError('Cannot arrange a cyclic node graph')
        visiting.add(node)
        result = max((depth(target) + 1 for target, _ in downstream[node]), default=0)
        visiting.remove(node)
        depths[node] = result
        return result

    for node in nodes:
        depth(node)

    # Keep disconnected nodes at the input side instead of beside the output.
    reachable = set()
    pending = [node for node in nodes if node.type == 'OUTPUT_MATERIAL']
    while pending:
        node = pending.pop()
        if node not in reachable:
            reachable.add(node)
            pending.extend(upstream[node])
    left_edge = max((depths[node] for node in reachable), default=0) + 1
    for node in nodes:
        if node not in reachable:
            depths[node] += left_edge
        if len(node.label or node.name) > 18:
            node.width = max(node.width, 240)

    columns = {}
    for node in nodes:
        columns.setdefault(depths[node], []).append(node)
    x = 0
    for level in sorted(columns):
        column = columns[level]
        width = max(node.width for node in column)
        if level:
            x -= width + 100

        def target_height(node):
            targets = downstream[node]
            if not targets:
                return 0.0
            positions = []
            for target, socket in targets:
                index = next((i for i, item in enumerate(target.inputs) if item == socket), 0)
                positions.append(target.location.y - 40 - index * 25)
            return sum(positions) / len(positions)

        ordered = sorted(column, key=target_height, reverse=True)
        desired = [target_height(node) for node in ordered]
        positions = []
        for index, node in enumerate(ordered):
            y = desired[index]
            if index:
                y = min(y, positions[-1] - _node_height(ordered[index - 1]) - 60)
            positions.append(y)
        shift = sum(want - actual for want, actual in zip(desired, positions)) / len(positions)
        for node, y in zip(ordered, positions):
            node.location = (x, y + shift)
    material[LAYOUT_PROPERTY] = LAYOUT_VERSION


def _has_original_stacked_layout(material):
    """Recognize the old untouched graph without moving hand-arranged nodes."""
    tree = material.node_tree
    if tree is None or any(node.parent is not None for node in tree.nodes):
        return False
    names = ('Use lightmap preview', 'Use baked vertex preview',
             'Source original vertex lighting switch', 'Source baked vertex lighting switch')
    nodes = [tree.nodes.get(name) for name in names]
    if any(node is None for node in nodes):
        return False
    for node in tree.nodes:
        if node.type == 'OUTPUT_MATERIAL':
            expected = (800.0, 100.0)
        elif node.type == 'UVMAP' and node.uv_map == 'material':
            expected = (-1000.0, 100.0)
        else:
            expected = {'Source basic diffuse': (200.0, 250.0),
                        'Source tangent normal': (-100.0, 50.0)}.get(node.name, (0.0, 0.0))
        if tuple(node.location) != expected:
            return False
    return True


@persistent
def upgrade_vertex_material_layouts(_unused=None):
    """Repair the default overlapping layout in previously imported materials."""
    upgraded = 0
    for material in getattr(bpy.data, 'materials', ()):
        if (material.library is not None or material.get('sbsp_vertex_material_schema') != SCHEMA
                or material.get(LAYOUT_PROPERTY) == LAYOUT_VERSION
                or not _has_original_stacked_layout(material)):
            continue
        try:
            layout_vertex_material(material)
        except ValueError:  # An edited cyclic graph is not safe to auto-arrange.
            continue
        upgraded += 1
    if upgraded:
        print(f'[Source BSP props] Arranged nodes in {upgraded} prop materials')
    return upgraded


upgrade_vertex_material_layouts.sbsp_vertex_layout_handler = True


def _deferred_layout_upgrade():
    if not hasattr(bpy.data, 'materials'):
        return 0.1
    upgrade_vertex_material_layouts()
    upgrade_phong_materials()
    return None


def register():
    for handler in tuple(bpy.app.handlers.load_post):
        if (getattr(handler, 'sbsp_vertex_layout_handler', False)
                or getattr(handler, 'sbsp_phong_handler', False)):
            bpy.app.handlers.load_post.remove(handler)
    bpy.app.handlers.load_post.append(upgrade_vertex_material_layouts)
    bpy.app.handlers.load_post.append(upgrade_phong_materials)
    if hasattr(bpy.data, 'materials'):
        upgrade_vertex_material_layouts()
        upgrade_phong_materials()
    elif not bpy.app.timers.is_registered(_deferred_layout_upgrade):
        bpy.app.timers.register(_deferred_layout_upgrade, first_interval=0.0)


def unregister():
    if bpy.app.timers.is_registered(_deferred_layout_upgrade):
        bpy.app.timers.unregister(_deferred_layout_upgrade)
    for handler in tuple(bpy.app.handlers.load_post):
        if (getattr(handler, 'sbsp_vertex_layout_handler', False)
                or getattr(handler, 'sbsp_phong_handler', False)):
            bpy.app.handlers.load_post.remove(handler)


def _property_driver(material, node, property_name, description):
    if property_name not in material:
        material[property_name] = False
        material.id_properties_ui(property_name).update(default=False, description=description)
    socket = node.outputs[0]
    try:
        socket.driver_remove('default_value')
    except (TypeError, RuntimeError):
        pass
    driver = socket.driver_add('default_value').driver
    driver.type = 'AVERAGE'
    var = driver.variables.new(); var.type = 'SINGLE_PROP'; var.name = 'vertex_preview'
    var.targets[0].id_type = 'MATERIAL'; var.targets[0].id = material
    var.targets[0].data_path = f'["{property_name}"]'


def _surface_input(nodes, output):
    # Keep the base material's transparency outside both preview switches.
    opacity = nodes.get('Source additive intensity') or nodes.get('Source opacity')
    return opacity.inputs[2] if opacity is not None else output.inputs['Surface']


def _shader_plus(nodes, links, first, second, name):
    node = nodes.new('ShaderNodeAddShader'); node.name = name
    links.new(first, node.inputs[0]); links.new(second, node.inputs[1])
    return node.outputs[0]


def _phong_response_group():
    for group in bpy.data.node_groups:
        if group.get('sbsp_phong_response_schema') == PHONG_SCHEMA:
            return group
    group = bpy.data.node_groups.new('Source Phong Response', 'ShaderNodeTree')
    group['sbsp_phong_response_schema'] = PHONG_SCHEMA
    for name, kind, default in (
            ('Normal', 'NodeSocketVector', (0, 0, 1)),
            ('Exponent', 'NodeSocketFloat', 5.0),
            ('Tint', 'NodeSocketColor', (1, 1, 1, 1)),
            ('Mask', 'NodeSocketFloat', 1.0),
            ('Boost', 'NodeSocketFloat', 1.0),
            ('Fresnel minimum', 'NodeSocketFloat', 0.0),
            ('Fresnel middle', 'NodeSocketFloat', 0.5),
            ('Fresnel maximum', 'NodeSocketFloat', 1.0)):
        socket = group.interface.new_socket(name=name, in_out='INPUT', socket_type=kind)
        socket.default_value = default
    for name, kind in (('Color', 'NodeSocketColor'), ('Roughness', 'NodeSocketFloat')):
        group.interface.new_socket(name=name, in_out='OUTPUT', socket_type=kind)
    nodes, links = group.nodes, group.links
    inputs = nodes.new('NodeGroupInput'); output = nodes.new('NodeGroupOutput')
    geometry = nodes.new('ShaderNodeNewGeometry')

    def m(op, a, b=0):
        return lmg.math_node(nodes, links, op, a, b)

    normal = nodes.new('ShaderNodeVectorMath'); normal.operation = 'DOT_PRODUCT'
    links.new(inputs.outputs['Normal'], normal.inputs[0])
    links.new(geometry.outputs['Incoming'], normal.inputs[1])
    facing = m('MINIMUM', m('MAXIMUM', normal.outputs['Value'], 0), 1)
    edge = m('POWER', m('SUBTRACT', 1, facing), 2)
    low = m('ADD', inputs.outputs['Fresnel minimum'], m('MULTIPLY',
            m('SUBTRACT', inputs.outputs['Fresnel middle'], inputs.outputs['Fresnel minimum']),
            m('MULTIPLY', edge, 2)))
    high = m('ADD', inputs.outputs['Fresnel middle'], m('MULTIPLY',
             m('SUBTRACT', inputs.outputs['Fresnel maximum'], inputs.outputs['Fresnel middle']),
             m('SUBTRACT', m('MULTIPLY', edge, 2), 1)))
    fresnel = m('MAXIMUM', m('ADD', low, m('MULTIPLY', m('SUBTRACT', high, low),
                  m('GREATER_THAN', edge, 0.5))), 0)

    # Match Source's unnormalized (R.L)^n lobe with Beckmann alpha^2 ~= 2/(4n+2) and undo D/(4*N.L*N.V).
    exponent = m('MAXIMUM', inputs.outputs['Exponent'], 0)
    alpha_squared = m('DIVIDE', 2, m('ADD', m('MULTIPLY', exponent, 4), 2))
    roughness = m('POWER', alpha_squared, 0.25)
    normalization = m('MULTIPLY', m('MULTIPLY', alpha_squared, 4), m('MULTIPLY', facing, facing))
    strength = m('MULTIPLY', normalization, m('MULTIPLY', fresnel,
                    m('MULTIPLY', inputs.outputs['Mask'], inputs.outputs['Boost'])))
    scale = nodes.new('ShaderNodeVectorMath'); scale.operation = 'SCALE'
    links.new(inputs.outputs['Tint'], scale.inputs[0]); links.new(strength, scale.inputs['Scale'])
    links.new(scale.outputs['Vector'], output.inputs['Color'])
    links.new(roughness, output.inputs['Roughness'])
    # Use the same readable layout as our material trees.
    layout_vertex_material(group)
    return group


def _phong_tint(nodes, links, values, textures):
    """Resolve $phongtint override or exponent-map green albedo tint."""
    if lmg.has_shader_proxy(values, '$phongtint'):
        return lmg.shader_color(values, '$phongtint')
    constant = lmg.vector(values, '$phongtint', (0.0, 0.0, 0.0))
    if any(constant):
        return lmg.color(values, '$phongtint')
    image = textures.get('$phongexponenttexture')
    base = nodes.get('$basetexture')
    if not lmg.number(values, '$phongalbedotint') or image is None or base is None:
        return (1.0, 1.0, 1.0, 1.0)
    existing = nodes.get('Source Phong albedo tint')
    if existing is not None:
        return existing.outputs[0]
    exponent = nodes.get('$phongexponenttexture')
    if exponent is None:
        uv = next((node for node in nodes if node.type == 'UVMAP' and node.uv_map == 'material'), None)
        if uv is None:
            uv = nodes.new('ShaderNodeUVMap'); uv.uv_map = 'material'
        exponent = lmg.texture(nodes, links, uv, image, '$phongexponenttexture', values, '$basetexturetransform')
    channels = nodes.new('ShaderNodeSeparateColor'); channels.name = 'Source Phong tint mask'
    links.new(exponent.outputs['Color'], channels.inputs['Color'])
    return lmg.mix_color(nodes, links, 'MIX', (1, 1, 1, 1), base.outputs['Color'],
                         channels.outputs['Green'], 'Source Phong albedo tint')


def _configure_phong(nodes, links, phong, values, textures):
    old_inputs = [link.from_node for name in ('Color', 'Roughness')
                  for link in phong.inputs[name].links]
    response = nodes.new('ShaderNodeGroup'); response.node_tree = _phong_response_group()
    response.name = 'Source Phong response'; response.label = 'Source Phong: lobe strength and Fresnel'
    response.location = (phong.location.x - 380, phong.location.y + 300)
    phong.distribution = 'BECKMANN'
    exponent = lmg.shader_number(values, '$phongexponent', 5.0)
    dynamic_exponent = hasattr(exponent, 'is_output')
    tex = textures.get('$phongexponenttexture')
    factor = lmg.number(values, '$phongexponentfactor', 0.0)
    # SDK skin_ps20b: a positive constant overrides the map unless a factor
    # is supplied. Otherwise the map is 1 + factor*r, default factor 149.
    if tex is not None and (factor != 0 or dynamic_exponent or lmg.number(values, '$phongexponent') <= 0):
        uv = next((node for node in nodes if node.type == 'UVMAP' and node.uv_map == 'material'), None)
        if uv is None:
            uv = nodes.new('ShaderNodeUVMap'); uv.uv_map = 'material'
        exponent_node = nodes.get('$phongexponenttexture') or lmg.texture(
            nodes, links, uv, tex, '$phongexponenttexture', values, '$basetexturetransform')
        channels = nodes.new('ShaderNodeSeparateColor'); links.new(exponent_node.outputs['Color'], channels.inputs['Color'])
        mapped = lmg.math_node(nodes, links, 'ADD', 1.0, lmg.math_node(
            nodes, links, 'MULTIPLY', channels.outputs['Red'], factor or 149.0))
        if dynamic_exponent and not factor:
            positive = lmg.math_node(nodes, links, 'GREATER_THAN', exponent, 0.0)
            difference = lmg.math_node(nodes, links, 'SUBTRACT', exponent, mapped)
            exponent = lmg.math_node(nodes, links, 'ADD', mapped, lmg.math_node(
                nodes, links, 'MULTIPLY', positive, difference))
        else:
            exponent = mapped
    lmg._set(links, response.inputs['Exponent'], exponent)
    lmg._set(links, response.inputs['Tint'], _phong_tint(nodes, links, values, textures))
    boost = lmg.shader_number(values, '$phongboost', 1.0)
    lmg._set(links, response.inputs['Boost'], boost if hasattr(boost, 'is_output') else max(0.0, boost))
    ranges = lmg.shader_vector(values, '$phongfresnelranges', (0, 0.5, 1))
    for name, value in zip(('Fresnel minimum', 'Fresnel middle', 'Fresnel maximum'), ranges):
        lmg._set(links, response.inputs[name], value)
    mask_node = nodes.get('$basetexture') if lmg.number(values, '$basemapalphaphongmask') else nodes.get('$bumpmap')
    if mask_node is not None:
        mask = mask_node.outputs['Alpha']
        if lmg.number(values, '$invertphongmask'):
            mask = lmg.math_node(nodes, links, 'SUBTRACT', 1, mask)
        links.new(mask, response.inputs['Mask'])
    normal = nodes.get('Source tangent normal')
    if normal:
        links.new(normal.outputs['Normal'], phong.inputs['Normal'])
        links.new(normal.outputs['Normal'], response.inputs['Normal'])
    else:
        geometry = nodes.new('ShaderNodeNewGeometry')
        links.new(geometry.outputs['Normal'], response.inputs['Normal'])
    links.new(response.outputs['Color'], phong.inputs['Color'])
    links.new(response.outputs['Roughness'], phong.inputs['Roughness'])
    # Remove only math which became unused when replacing our previous inputs.
    pending = list(dict.fromkeys(old_inputs))
    queued = set(pending)
    while pending:
        node = pending.pop()
        if node.type not in {'MATH', 'VECT_MATH', 'SEPARATE_COLOR'} or any(socket.is_linked for socket in node.outputs):
            continue
        for socket in node.inputs:
            for link in socket.links:
                if link.from_node not in queued:
                    pending.append(link.from_node)
                    queued.add(link.from_node)
        nodes.remove(node)


def _phong(nodes, links, values, textures):
    if not lmg.number(values, '$phong'):
        return None
    phong = nodes.new('ShaderNodeBsdfGlossy'); phong.name = '$phong'
    _configure_phong(nodes, links, phong, values, textures)
    return phong.outputs[0]


def _rimlight(nodes, links, values, textures):
    # Requires $phong; approximate light-dependent rim with a grazing-weighted diffuse lobe.
    if not lmg.number(values, '$phong') or not lmg.number(values, '$rimlight'):
        return None
    facing = nodes.new('ShaderNodeLayerWeight'); facing.name = 'Source rim facing'
    normal = nodes.get('Source tangent normal')
    if normal:
        links.new(normal.outputs['Normal'], facing.inputs['Normal'])
    power = lmg.shader_number(values, '$rimlightexponent', 4.0)
    power = (lmg.math_node(nodes, links, 'MAXIMUM', power, 0.001)
             if hasattr(power, 'is_output') else max(0.001, power))
    edge = lmg.math_node(nodes, links, 'POWER', facing.outputs['Fresnel'], power)
    exponent = nodes.get('$phongexponenttexture')
    if exponent is None and lmg.number(values, '$rimmask') and textures.get('$phongexponenttexture'):
        uv = next((node for node in nodes if node.type == 'UVMAP' and node.uv_map == 'material'), None)
        if uv is None:
            uv = nodes.new('ShaderNodeUVMap'); uv.uv_map = 'material'
        exponent = lmg.texture(nodes, links, uv, textures['$phongexponenttexture'],
                               '$phongexponenttexture', values, '$basetexturetransform')
    if lmg.number(values, '$rimmask') and exponent is not None:
        edge = lmg.math_node(nodes, links, 'MULTIPLY', edge, exponent.outputs['Alpha'])
    tint = _phong_tint(nodes, links, values, textures)
    boost = lmg.shader_number(values, '$rimlightboost', 1.0)
    rim = nodes.new('ShaderNodeBsdfDiffuse'); rim.name = '$rimlight'
    if hasattr(boost, 'is_output'):
        boost = lmg.math_node(nodes, links, 'MAXIMUM', boost, 0.0)
        tint = lmg.mix_color(nodes, links, 'MULTIPLY', tint, boost, name='Source rim tint')
    else:
        boost = max(0.0, boost)
        if hasattr(tint, 'is_output'):
            tint = lmg.mix_color(nodes, links, 'MULTIPLY', tint, (boost, boost, boost, 1), name='Source rim tint')
        else:
            tint = (*[component * boost for component in tint[:3]], 1.0)
    lmg._set(links, rim.inputs['Color'], tint)
    if normal:
        links.new(normal.outputs['Normal'], rim.inputs['Normal'])
    mix = nodes.new('ShaderNodeMixShader'); mix.name = 'Source rim light strength'
    links.new(edge, mix.inputs[0])
    links.new(rim.outputs[0], mix.inputs[2])
    return mix.outputs[0]


@persistent
def upgrade_phong_materials(_unused=None):
    """Fix generated Phong inputs in place, retaining preview switches and edits."""
    upgraded = 0
    for material in getattr(bpy.data, 'materials', ()):
        if (material.library is not None or material.get('sbsp_vertex_material_schema') != SCHEMA
                or material.get(PHONG_PROPERTY) == PHONG_SCHEMA or material.node_tree is None):
            continue
        phong = material.node_tree.nodes.get('$phong')
        if phong is None or phong.bl_idname not in {'ShaderNodeBsdfGlossy', 'ShaderNodeBsdfAnisotropic'}:
            continue
        try:
            values = json.loads(material.get('sbsp_vmt_parameters', '{}'))
        except (TypeError, ValueError):
            continue
        if not isinstance(values, dict) or not lmg.number(values, '$phong'):
            continue
        textures = {'$' + key[len('sbsp_vmt_texture_'):]: material[key]
                    for key in material.keys() if key.startswith('sbsp_vmt_texture_')}
        _configure_phong(material.node_tree.nodes, material.node_tree.links, phong, values, textures)
        material[PHONG_PROPERTY] = PHONG_SCHEMA
        upgraded += 1
    if upgraded:
        print(f'[Source BSP props] Corrected Phong response in {upgraded} materials')
    return upgraded


upgrade_phong_materials.sbsp_phong_handler = True


def _preview_shader(nodes, links, attribute_name, albedo, phong):
    attribute = nodes.new('ShaderNodeAttribute'); attribute.attribute_name = attribute_name
    attribute.name = 'Source prop vertex lighting' if attribute_name == ORIGINAL_ATTRIBUTE else 'Source baked vertex lighting'
    color = lmg.mix_color(nodes, links, 'MULTIPLY', albedo, attribute.outputs['Color'], name=attribute.name + ' albedo')
    selfillum = nodes.get('$selfillum')
    selfillum_mask = nodes.get('$selfillum mask')
    if selfillum is not None and selfillum_mask is not None:
        color_input = selfillum.inputs['Color']
        mask_input = selfillum_mask.inputs[0]
        emitted = color_input.links[0].from_socket if color_input.is_linked else color_input.default_value
        mask = mask_input.links[0].from_socket if mask_input.is_linked else mask_input.default_value
        color = lmg.mix_color(nodes, links, 'MIX', color, emitted, mask, attribute.name + ' selfillum')
    emission = nodes.new('ShaderNodeEmission'); emission.name = attribute.name + ' display'
    links.new(color, emission.inputs['Color']); result = emission.outputs[0]
    envmap = nodes.get('$envmap')
    if envmap is not None:
        result = _shader_plus(nodes, links, result, envmap.outputs[0], attribute.name + ' reflection')
    if phong is not None:
        result = _shader_plus(nodes, links, result, phong, attribute.name + ' phong')
    detail_emission = nodes.get('$detail post lighting')
    if detail_emission is not None:
        result = _shader_plus(nodes, links, result, detail_emission.outputs[0], attribute.name + ' detail emission')
    return result


def bind_directional_prop_lighting(material, bases, basis='source'):
    """Use the three linear VHV bases with the material's tangent-space normal."""
    from ..lightmaps.lightmap_preview import _rnm_group
    nodes, links = material.node_tree.nodes, material.node_tree.links
    original = nodes.get('Source prop vertex lighting')
    group = nodes.get('Source directional prop lighting')
    if original is None:
        return
    if not bases:
        if group is not None:
            for link in list(group.outputs['Lighting'].links):
                links.new(original.outputs['Color'], link.to_socket)
            nodes.remove(group)
            for i in range(3):
                node = nodes.get(f'Source prop basis {i}')
                if node is not None:
                    nodes.remove(node)
        return
    normal = nodes.get('Source tangent normal')
    if normal is None or not normal.inputs['Color'].is_linked:
        return
    normal_color = normal.inputs['Color'].links[0].from_socket
    # Older Blender versions require an explicit DirectX green-channel flip
    # for their normal node. The Source basis uses the original texture value.
    if normal_color.node.type == 'CURVE_RGB' and normal_color.node.label == 'DirectX normal: invert green':
        color_input = normal_color.node.inputs['Color']
        if color_input.is_linked:
            normal_color = color_input.links[0].from_socket
    if group is None:
        destinations = [link.to_socket for link in original.outputs['Color'].links]
        group = nodes.new('ShaderNodeGroup')
        group.name = 'Source directional prop lighting'
        group.node_tree = _rnm_group(False, basis)
        for destination in destinations:
            links.new(group.outputs['Lighting'], destination)
    elif group.node_tree.get('sbsp_rnm_basis', 'source') != basis:
        group.node_tree = _rnm_group(False, basis)
    links.new(normal_color, group.inputs['Bump color'])
    for i, name in enumerate(bases):
        attr = nodes.get(f'Source prop basis {i}')
        if attr is None:
            attr = nodes.new('ShaderNodeAttribute')
            attr.name = f'Source prop basis {i}'
        attr.attribute_name = name
        links.new(attr.outputs['Color'], group.inputs[f'Coefficient {i}'])


def bind_prop_lightmap(material, image):
    """Replace original VHV irradiance with the SDK's filtered per-texel response."""
    nodes, links = material.node_tree.nodes, material.node_tree.links
    attribute = nodes.get('Source prop vertex lighting')
    if attribute is None:
        raise ValueError('The material has no original prop lighting path')
    texture = nodes.get('Source prop lightmap')
    if texture is None:
        destinations = [link.to_socket for link in attribute.outputs['Color'].links]
        try:
            values = json.loads(material.get('sbsp_vmt_parameters', '{}'))
        except (TypeError, ValueError):
            values = {}
        uv = nodes.new('ShaderNodeUVMap'); uv.name = 'Source prop lightmap UV'; uv.uv_map = 'material'
        texture = lmg.texture(nodes, links, uv, image, 'Source prop lightmap', values, '$basetexturetransform')
        texture.interpolation = 'Linear'
        texture.extension = 'EXTEND'
        overbright = nodes.new('ShaderNodeVectorMath'); overbright.operation = 'SCALE'
        overbright.name = 'Source prop lightmap overbright'; overbright.inputs['Scale'].default_value = 2.0
        links.new(texture.outputs['Color'], overbright.inputs[0])
        gamma = nodes.new('ShaderNodeGamma'); gamma.name = 'Source prop lightmap to linear'
        gamma.inputs['Gamma'].default_value = 2.2
        links.new(overbright.outputs['Vector'], gamma.inputs['Color'])
        switch = nodes.new('ShaderNodeMixRGB'); switch.name = 'Source prop lightmap fallback'
        switch.blend_type = 'MIX'; switch.inputs[0].default_value = 1
        links.new(attribute.outputs['Color'], switch.inputs[1])
        for socket in destinations:
            links.new(switch.outputs['Color'], socket)
    from ..lightmaps.color_management import source_shader_to_scene_linear
    converted = source_shader_to_scene_linear(material, nodes['Source prop lightmap to linear'].outputs['Color'],
                                               'Source prop lightmap Rec.709')
    links.new(converted, nodes['Source prop lightmap fallback'].inputs[2])
    from ..lightmaps.color_management import working_space
    material['sbsp_ppl_working_space'] = working_space()
    texture.image = image
    material[LIGHTMAP_KEY] = image
    material['sbsp_game_lightmap_path'] = 'PROP_LIGHTMAP'
    nodes['Use lightmap preview'].label = 'Use original prop lightmap'
    layout_vertex_material(material)


def bind_baked_prop_lightmap(material, image):
    """Use a packed scene-linear image in the existing baked lighting branch."""
    nodes, links = material.node_tree.nodes, material.node_tree.links
    attribute = nodes.get('Source baked vertex lighting')
    if attribute is None:
        raise ValueError('The material has no baked prop lighting path')
    texture = nodes.get('Source baked prop lightmap')
    if texture is None:
        destinations = [link.to_socket for link in attribute.outputs['Color'].links]
        values = json.loads(material.get('sbsp_vmt_parameters', '{}'))
        uv = nodes.new('ShaderNodeUVMap')
        uv.name = 'Source baked prop lightmap UV'
        uv.uv_map = 'material'
        texture = lmg.texture(nodes, links, uv, image, 'Source baked prop lightmap', values, '$basetexturetransform')
        texture.extension = 'EXTEND'
        switch = nodes.new('ShaderNodeMixRGB')
        switch.name = 'Source baked prop lightmap fallback'
        links.new(attribute.outputs['Color'], switch.inputs[1])
        links.new(texture.outputs['Color'], switch.inputs[2])
        for socket in destinations:
            links.new(switch.outputs['Color'], socket)
    texture.image = image
    material[BAKED_LIGHTMAP_KEY] = image
    texture.extension = 'REPEAT' if image.get('sbsp_ppl_uv_wrap') else 'EXTEND'


def build_vertex_material(material, base=None, normal=None, *, ssbump=None, parameters=None, textures=None):
    """Create scene-lit and two separately selectable vertex-lighting paths."""
    values = parameters or {}
    images = textures or {}
    build_material(material, base, normal, ssbump=ssbump, parameters=values, textures=images, model_projection=True)
    material['sbsp_vertex_material_schema'] = SCHEMA
    material['sbsp_prop_material'] = True
    material['sbsp_prop_unlit'] = False
    nodes, links = material.node_tree.nodes, material.node_tree.links
    output = next(node for node in nodes if node.type == 'OUTPUT_MATERIAL')
    target = _surface_input(nodes, output)
    scene_surface = target.links[0].from_socket
    diffuse = nodes['Source basic diffuse']
    albedo_input = diffuse.inputs['Color']
    albedo = albedo_input.links[0].from_socket if albedo_input.is_linked else albedo_input.default_value
    phong = _phong(nodes, links, values, images)
    rim = _rimlight(nodes, links, values, images)
    if phong is not None:
        material[PHONG_PROPERTY] = PHONG_SCHEMA
        scene_surface = _shader_plus(nodes, links, scene_surface, phong, 'Source phong lighting')
    if rim is not None:
        scene_surface = _shader_plus(nodes, links, scene_surface, rim, 'Source rim lighting')
        phong = _shader_plus(nodes, links, phong, rim, 'Source phong and rim lighting')
    original = _preview_shader(nodes, links, ORIGINAL_ATTRIBUTE, albedo, phong)
    baked = _preview_shader(nodes, links, BAKED_ATTRIBUTE, albedo, phong)
    original = lmg.camera_only_surface(nodes, links, original, scene_surface)
    baked = lmg.camera_only_surface(nodes, links, baked, scene_surface)
    game_switch = nodes.new('ShaderNodeValue'); game_switch.name = 'Use lightmap preview'
    game_switch.label = 'Use original vertex lighting'
    game_mix = nodes.new('ShaderNodeMixShader'); game_mix.name = 'Source original vertex lighting switch'
    links.new(game_switch.outputs[0], game_mix.inputs[0]); links.new(scene_surface, game_mix.inputs[1]); links.new(original, game_mix.inputs[2])
    baked_switch = nodes.new('ShaderNodeValue'); baked_switch.name = 'Use baked vertex preview'
    baked_switch.label = 'Use baked vertex lighting'
    baked_mix = nodes.new('ShaderNodeMixShader'); baked_mix.name = 'Source baked vertex lighting switch'
    links.new(baked_switch.outputs[0], baked_mix.inputs[0]); links.new(game_mix.outputs[0], baked_mix.inputs[1]); links.new(baked, baked_mix.inputs[2])
    links.new(baked_mix.outputs[0], target)
    surface = output.inputs['Surface'].links[0].from_socket
    cloak = lmg.cloak_surface(nodes, links, surface, values)
    if cloak != surface:
        links.new(cloak, output.inputs['Surface'])
    set_material_lighting(material, False)
    _property_driver(material, baked_switch, BAKED_PROPERTY, 'Display baked Cycles vertex lighting on this prop')
    material[BAKED_PROPERTY] = False
    lightmap = material.get(LIGHTMAP_KEY)
    if lightmap is not None:
        bind_prop_lightmap(material, lightmap)
    baked_lightmap = material.get(BAKED_LIGHTMAP_KEY)
    if baked_lightmap is not None:
        bind_baked_prop_lightmap(material, baked_lightmap)
    lmg.set_camera_only_glow(material)
    from ..baking.bake_materials import install_bake_modes
    install_bake_modes(material)
    layout_vertex_material(material)
    return material


def retarget_material_drivers(material):
    """Copied Blender node drivers otherwise retain the source material target."""
    set_material_lighting(material, bool(material.get('sbsp_use_game_lightmaps', False)))
    switch = material.node_tree.nodes.get('Use baked vertex preview')
    if switch is not None:
        _property_driver(material, switch, BAKED_PROPERTY, 'Display baked Cycles vertex lighting on this prop')
