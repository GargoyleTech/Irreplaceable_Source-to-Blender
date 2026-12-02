"""LightmappedGeneric/WorldVertexTransition surface inputs for Cycles."""
import math
import re

from ..lightmaps.color_management import source_color, source_shader_to_scene_linear, working_space
from .texture_proxies import ShaderParameters, proxy_uv, has_transform_proxy


def number(values, key, default=0.0):
    try:
        value = float(values.get(key, default))
        return value if math.isfinite(value) else default
    except (TypeError, ValueError):
        return default


def vector(values, key, default=(1.0, 1.0, 1.0)):
    """Parse a Source triple without treating numeric controls as colors."""
    raw = str(values.get(key, ''))
    try:
        parts = [float(x) for x in re.findall(r'[-+]?(?:\d*\.\d+|\d+\.?)(?:[eE][-+]?\d+)?', raw)]
        if len(parts) == 1:
            parts *= 3
        if len(parts) < 3 or not all(math.isfinite(x) for x in parts[:3]):
            return tuple(default)
        # Source's { r g b } colors use 0-255 components.
        if raw.strip().startswith('{'):
            parts = [x / 255 for x in parts]
        return tuple(parts[:3])
    except (TypeError, ValueError):
        return tuple(default)


def color(values, key, default=(1.0, 1.0, 1.0)):
    """Parse an authored linear Rec.709 tint into the active working space."""
    return source_color((*vector(values, key, default), 1.0))


def shader_number(values, key, default=0.0):
    authored = number(values, key, default)
    return values.scalar(key, authored) if isinstance(values, ShaderParameters) else authored


def shader_vector(values, key, default):
    authored = vector(values, key, default)
    return values.vector(key, authored) if isinstance(values, ShaderParameters) else authored


def shader_color(values, key, default=(1.0, 1.0, 1.0)):
    if not has_shader_proxy(values, key):
        return color(values, key, default)
    components = shader_vector(values, key, default)
    if not any(hasattr(component, 'is_output') for component in components):
        return source_color((*components, 1.0))
    tree = values.material.node_tree
    name = 'Source ' + key + ' proxy color'
    node = tree.nodes.get(name)
    if node is None:
        node = tree.nodes.new('ShaderNodeCombineXYZ')
        node.name = name
        for socket, component in zip(node.inputs, components):
            _set(tree.links, socket, component)
    result = node.outputs[0]
    if working_space() != 'Linear Rec.709':
        return source_shader_to_scene_linear(values.material, result, name + ' Rec.709')
    return result


def has_shader_proxy(values, *keys):
    return isinstance(values, ShaderParameters) and any(values.output(key) is not None for key in keys)


def _set(links, socket, value):
    if hasattr(value, 'is_output'):
        links.new(value, socket)
    else:
        socket.default_value = value


def math_node(nodes, links, op, a, b):
    node = nodes.new('ShaderNodeMath'); node.operation = op
    _set(links, node.inputs[0], a); _set(links, node.inputs[1], b)
    return node.outputs[0]


def mix_color(nodes, links, blend, a, b, factor=1.0, name=''):
    node = nodes.new('ShaderNodeMixRGB'); node.blend_type = blend
    node.name = node.label = name or 'Source ' + blend.lower()
    _set(links, node.inputs[0], factor); _set(links, node.inputs[1], a); _set(links, node.inputs[2], b)
    return node.outputs[0]


def _camera_display_factor(nodes, links):
    path = nodes.get('Source camera rays')
    if path is None:
        path = nodes.new('ShaderNodeLightPath'); path.name = 'Source camera rays'
    control = nodes.get('Source camera-only glow')
    if control is None:
        control = nodes.new('ShaderNodeValue'); control.name = 'Source camera-only glow'
        control.label = 'Camera-only glow (1 = on)'
        control.outputs[0].default_value = 1.0
    factor = nodes.get('Source glow ray visibility')
    if factor is None:
        unrestricted = math_node(nodes, links, 'SUBTRACT', 1.0, control.outputs[0])
        factor = nodes.new('ShaderNodeMath'); factor.name = 'Source glow ray visibility'
        factor.operation = 'MAXIMUM'
        links.new(path.outputs['Is Camera Ray'], factor.inputs[0])
        links.new(unrestricted, factor.inputs[1])
    return factor.outputs[0]


def set_camera_only_glow(material, enabled=None):
    """Store and restore the import setting when generated nodes are rebuilt."""
    if enabled is None:
        enabled = bool(material.get('sbsp_camera_only_glow', True))
    material['sbsp_camera_only_glow'] = bool(enabled)
    if material.node_tree:
        control = material.node_tree.nodes.get('Source camera-only glow')
        if control is not None:
            control.outputs[0].default_value = float(enabled)


def camera_only_surface(nodes, links, display, transport):
    """Show an emissive preview to the camera while retaining surface transport."""
    mix = nodes.new('ShaderNodeMixShader'); mix.name = 'Source camera-only display'
    links.new(_camera_display_factor(nodes, links), mix.inputs[0])
    links.new(transport, mix.inputs[1]); links.new(display, mix.inputs[2])
    return mix.outputs[0]


def camera_only_emission(nodes, links, emission):
    """Restrict an additive display emission without affecting other shaders."""
    strength = emission.inputs['Strength']
    value = strength.links[0].from_socket if strength.is_linked else strength.default_value
    links.new(math_node(nodes, links, 'MULTIPLY', value, _camera_display_factor(nodes, links)), strength)


def opacity_mask(nodes, links, alpha, values, *, use_alpha_test=True):
    opacity = math_node(nodes, links, 'MULTIPLY', alpha, material_alpha(nodes, links, values))
    opacity = math_node(nodes, links, 'MINIMUM', math_node(nodes, links, 'MAXIMUM', opacity, 0), 1)
    if use_alpha_test and number(values, '$alphatest'):
        opacity = math_node(nodes, links, 'GREATER_THAN', opacity, shader_number(values, '$alphatestreference', 0.5))
    return opacity


def material_alpha(nodes, links, values):
    first = shader_number(values, '$alpha', 1)
    second = shader_number(values, '$alpha2', 1)
    if hasattr(first, 'is_output') or hasattr(second, 'is_output'):
        return math_node(nodes, links, 'MULTIPLY', first, second)
    return first * second


def blend_surface(nodes, links, surface, opacity, additive=False):
    transparent = nodes.new('ShaderNodeBsdfTransparent'); transparent.name = 'Source effect transparency'
    if additive:
        # Scale the surface without dimming transmission of the background.
        weighted = nodes.new('ShaderNodeMixShader'); weighted.name = 'Source additive intensity'
        _set(links, weighted.inputs[0], opacity); links.new(surface, weighted.inputs[2])
        add = nodes.new('ShaderNodeAddShader'); add.name = 'Source additive blending'
        links.new(transparent.outputs[0], add.inputs[0]); links.new(weighted.outputs[0], add.inputs[1])
        return add.outputs[0]
    mix = nodes.new('ShaderNodeMixShader'); mix.name = 'Source effect opacity'
    _set(links, mix.inputs[0], opacity)
    links.new(transparent.outputs[0], mix.inputs[1]); links.new(surface, mix.inputs[2])
    return mix.outputs[0]


def cloak_surface(nodes, links, surface, values):
    """Use tinted transmission for the Source screen-space cloak pass."""
    if not number(values, '$cloakpassenabled'):
        return surface
    amount = shader_number(values, '$cloakfactor')
    if not amount:
        return surface
    clamp = nodes.new('ShaderNodeClamp')
    _set(links, clamp.inputs['Value'], amount)
    amount = clamp.outputs[0]
    geometry = nodes.new('ShaderNodeNewGeometry')
    dot = nodes.new('ShaderNodeVectorMath')
    dot.operation = 'DOT_PRODUCT'
    links.new(geometry.outputs['Normal'], dot.inputs[0])
    links.new(geometry.outputs['Incoming'], dot.inputs[1])
    dot_clamp = nodes.new('ShaderNodeClamp')
    links.new(dot.outputs['Value'], dot_clamp.inputs['Value'])
    fade = math_node(nodes, links, 'SUBTRACT', 1, math_node(
        nodes, links, 'MULTIPLY', amount, math_node(nodes, links, 'ADD', 1.35, dot_clamp.outputs[0])))
    curve = nodes.new('ShaderNodeMapRange')
    curve.name = 'Source cloak silhouette'
    curve.interpolation_type = 'SMOOTHSTEP'
    links.new(fade, curve.inputs['Value'])
    curve.inputs['From Min'].default_value = 0.4
    curve.inputs['From Max'].default_value = 0.425
    whiten = nodes.new('ShaderNodeMapRange')
    links.new(amount, whiten.inputs['Value'])
    whiten.inputs['From Min'].default_value = 0.75
    whiten.inputs['From Max'].default_value = 1.0
    tint = mix_color(nodes, links, 'MIX', shader_color(values, '$cloakcolortint'),
                     (1, 1, 1, 1), whiten.outputs[0], 'Source cloak tint')
    transmission = nodes.new('ShaderNodeBsdfTransparent')
    transmission.name = 'Source cloak transmission'
    links.new(tint, transmission.inputs['Color'])
    mix = nodes.new('ShaderNodeMixShader')
    mix.name = 'Source cloak'
    links.new(curve.outputs[0], mix.inputs[0])
    links.new(transmission.outputs[0], mix.inputs[1])
    links.new(surface, mix.inputs[2])
    return mix.outputs[0]


def cull_surface(material, surface, values):
    nodes, links = material.node_tree.nodes, material.node_tree.links
    cull = not number(values, '$nocull')
    material.use_backface_culling = cull
    if hasattr(material, 'use_backface_culling_shadow'):
        material.use_backface_culling_shadow = cull
    if cull:
        geometry = nodes.new('ShaderNodeNewGeometry'); geometry.name = 'Source effect face orientation'
        transparent = nodes.new('ShaderNodeBsdfTransparent'); transparent.name = 'Source backface transparency'
        mix = nodes.new('ShaderNodeMixShader'); mix.name = 'Source effect backface culling'
        links.new(geometry.outputs['Backfacing'], mix.inputs[0])
        links.new(surface, mix.inputs[1]); links.new(transparent.outputs[0], mix.inputs[2])
        return mix.outputs[0]
    return surface


def transformed_uv(nodes, links, uv, values, key, scale=1.0, *, compact=False):
    """Apply VMT UV transforms, optionally using one node for static matrices."""
    driven = proxy_uv(nodes, links, uv, values, key, scale)
    if driven is not None:
        return driven
    raw = str(values.get(key, '')).lower()
    try:
        fields = {name: [float(x) for x in nums.split()] for name, nums in re.findall(
            r'(center|scale|rotate|translate)\s+([-+\d.eE]+(?:\s+[-+\d.eE]+)?)', raw)}
    except ValueError:
        return uv.outputs['UV']
    center = fields.get('center', [0.5, 0.5]); scales = fields.get('scale', [1, 1]); trans = fields.get('translate', [0, 0]); rot = fields.get('rotate', [0])[0]
    if len(center) < 2 or len(scales) < 2 or len(trans) < 2:
        return uv.outputs['UV']
    if not all(math.isfinite(x) for x in (*center, *scales, *trans, rot, scale)):
        return uv.outputs['UV']
    if (compact or center == [0.5, 0.5]) and scales == [1, 1] and trans == [0, 0] and rot == 0:
        if scale == 1:
            return uv.outputs['UV']
        scaled = nodes.new('ShaderNodeVectorMath'); scaled.operation = 'SCALE'
        links.new(uv.outputs['UV'], scaled.inputs[0]); scaled.inputs['Scale'].default_value = scale
        offset = nodes.new('ShaderNodeVectorMath'); offset.operation = 'ADD'
        links.new(scaled.outputs[0], offset.inputs[0]); offset.inputs[1].default_value = (0, 1-scale, 0)
        return offset.outputs[0]
    if compact and scale == 1:
        # A point Mapping node applies T * R * S. Fold the pivot and Source's
        # flipped V translation into T so one node replaces the static chain.
        angle = -math.radians(rot)
        cosine, sine = math.cos(angle), math.sin(angle)
        cx, cy = center[0], 1 - center[1]
        sx, sy = scales[:2]
        offset = (cx + trans[0] - (cosine * sx * cx - sine * sy * cy),
                  cy - trans[1] - (sine * sx * cx + cosine * sy * cy), 0)
        if all(math.isfinite(value) for value in offset):
            mapping = nodes.new('ShaderNodeMapping'); mapping.vector_type = 'POINT'; mapping.label = key
            links.new(uv.outputs['UV'], mapping.inputs['Vector'])
            mapping.inputs['Location'].default_value = offset
            mapping.inputs['Rotation'].default_value = (0, 0, angle)
            mapping.inputs['Scale'].default_value = (sx, sy, 1)
            return mapping.outputs['Vector']
    # UVs in Blender have V flipped relative to Source's texture coordinates.
    mapping = nodes.new('ShaderNodeVectorMath'); mapping.operation = 'SUBTRACT'; mapping.label = key
    links.new(uv.outputs['UV'], mapping.inputs[0]); mapping.inputs[1].default_value = (center[0], 1-center[1], 0)
    scaled = nodes.new('ShaderNodeVectorMath'); scaled.operation = 'MULTIPLY'
    links.new(mapping.outputs[0], scaled.inputs[0]); scaled.inputs[1].default_value = (scales[0], scales[1], 1)
    rotate = nodes.new('ShaderNodeVectorRotate'); rotate.rotation_type = 'Z_AXIS'
    links.new(scaled.outputs[0], rotate.inputs['Vector']); rotate.inputs['Angle'].default_value = -math.radians(rot)
    add = nodes.new('ShaderNodeVectorMath'); add.operation = 'ADD'
    links.new(rotate.outputs['Vector'], add.inputs[0]); add.inputs[1].default_value = (center[0]+trans[0], 1-center[1]-trans[1], 0)
    if scale != 1:
        detail_scale = nodes.new('ShaderNodeVectorMath'); detail_scale.operation = 'SCALE'
        links.new(add.outputs[0], detail_scale.inputs[0]); detail_scale.inputs['Scale'].default_value = scale
        offset = nodes.new('ShaderNodeVectorMath'); offset.operation = 'ADD'
        links.new(detail_scale.outputs[0], offset.inputs[0]); offset.inputs[1].default_value = (0, 1-scale, 0)
        return offset.outputs[0]
    return add.outputs[0]


def texture(nodes, links, uv, image, name, values, transform, scale=1.0):
    node = nodes.new('ShaderNodeTexImage'); node.image = image; node.name = node.label = name
    links.new(transformed_uv(nodes, links, uv, values, transform, scale), node.inputs['Vector'])
    return node


def _seamless_blend_group():
    """Blend three projections with squared model-space normal components."""
    import bpy
    name = 'Source seamless projection blend'
    group = bpy.data.node_groups.get(name)
    if group is not None and group.bl_idname == 'ShaderNodeTree':
        return group
    group = bpy.data.node_groups.new(name, 'ShaderNodeTree')
    for axis in 'XYZ':
        group.interface.new_socket(name='Color ' + axis, in_out='INPUT', socket_type='NodeSocketColor')
        group.interface.new_socket(name='Alpha ' + axis, in_out='INPUT', socket_type='NodeSocketFloat')
        group.interface.new_socket(name='Weight ' + axis, in_out='INPUT', socket_type='NodeSocketFloat')
    group.interface.new_socket(name='Color', in_out='OUTPUT', socket_type='NodeSocketColor')
    group.interface.new_socket(name='Alpha', in_out='OUTPUT', socket_type='NodeSocketFloat')
    nodes, links = group.nodes, group.links
    source, output = nodes.new('NodeGroupInput'), nodes.new('NodeGroupOutput')
    colors, alphas = [], []
    for axis in 'XYZ':
        colors.append(mix_color(nodes, links, 'MULTIPLY', source.outputs['Color ' + axis],
                                source.outputs['Weight ' + axis]))
        alphas.append(math_node(nodes, links, 'MULTIPLY', source.outputs['Alpha ' + axis],
                                source.outputs['Weight ' + axis]))
    result = mix_color(nodes, links, 'ADD', colors[0], colors[1])
    result = mix_color(nodes, links, 'ADD', result, colors[2])
    links.new(result, output.inputs['Color'])
    links.new(math_node(nodes, links, 'ADD', math_node(nodes, links, 'ADD', alphas[0], alphas[1]), alphas[2]),
              output.inputs['Alpha'])
    return group


def seamless_texture(nodes, links, image, name, scale):
    """Source model-space triplanar texture; mesh coordinates remain in inches."""
    coords = nodes.new('ShaderNodeTexCoord'); coords.label = name + ' model coordinates'
    scaled = nodes.new('ShaderNodeVectorMath'); scaled.operation = 'SCALE'
    scaled.inputs['Scale'].default_value = scale
    links.new(coords.outputs['Object'], scaled.inputs[0])
    position = nodes.new('ShaderNodeSeparateXYZ'); links.new(scaled.outputs[0], position.inputs[0])
    geometry = nodes.new('ShaderNodeNewGeometry')
    normal = nodes.new('ShaderNodeVectorTransform'); normal.vector_type = 'NORMAL'
    normal.convert_from = 'WORLD'; normal.convert_to = 'OBJECT'
    links.new(geometry.outputs['Normal'], normal.inputs['Vector'])
    components = nodes.new('ShaderNodeSeparateXYZ'); links.new(normal.outputs[0], components.inputs[0])
    blend = nodes.new('ShaderNodeGroup'); blend.node_tree = _seamless_blend_group()
    blend.name = blend.label = name
    # Source samples yz, zx and xy. Blender's texture V axis is inverted.
    for axis, (u, v) in zip('XYZ', (('Y', 'Z'), ('Z', 'X'), ('X', 'Y'))):
        projected = nodes.new('ShaderNodeCombineXYZ')
        links.new(position.outputs[u], projected.inputs['X'])
        links.new(math_node(nodes, links, 'MULTIPLY', position.outputs[v], -1), projected.inputs['Y'])
        sample = nodes.new('ShaderNodeTexImage'); sample.image = image
        sample.name = sample.label = name + ' projection ' + axis
        links.new(projected.outputs[0], sample.inputs['Vector'])
        links.new(sample.outputs['Color'], blend.inputs['Color ' + axis])
        links.new(sample.outputs['Alpha'], blend.inputs['Alpha ' + axis])
        component = components.outputs[axis]
        links.new(math_node(nodes, links, 'MULTIPLY', component, component), blend.inputs['Weight ' + axis])
    return blend


def _seamless_detail_scale(values, transform):
    # The SDK uses only the X component of the scaled detail transform.
    raw = str(values.get(transform, '')).lower()
    match = re.search(r'scale\s+([-+\d.eE]+)', raw)
    angle = re.search(r'rotate\s+([-+\d.eE]+)', raw)
    try:
        matrix_x = float(match.group(1)) if match else 1.0
        rotation = float(angle.group(1)) if angle else 0.0
        if not math.isfinite(matrix_x) or not math.isfinite(rotation):
            return 1.0
        return matrix_x * math.cos(math.radians(rotation))
    except ValueError:
        return 1.0


def surface_inputs(nodes, links, uv, base, normal, ssbump, values, textures, *, model_projection=False):
    seamless_base = model_projection and number(values, '$seamless_base')
    if base and seamless_base:
        base_node = seamless_texture(nodes, links, base, '$basetexture', number(values, '$seamless_scale', 1))
    else:
        base_node = texture(nodes, links, uv, base, '$basetexture', values, '$basetexturetransform') if base else None
    if base_node:
        albedo = base_node.outputs['Color']
    else:
        fallback = nodes.new('ShaderNodeRGB'); fallback.name = 'Source untextured color'
        fallback.outputs[0].default_value = (1, 1, 1, 1)
        albedo = fallback.outputs[0]
    alpha = base_node.outputs['Alpha'] if base_node else 1.0
    blend = 0.0
    if textures.get('$basetexture2') or textures.get('$bumpmap2'):
        attr = nodes.new('ShaderNodeAttribute')
        attr.name = attr.label = 'Source displacement blend'
        attr.attribute_name = 'disp_blend'
        blend = attr.outputs['Fac']
        mod = textures.get('$blendmodulatetexture')
        if mod:
            modnode = texture(nodes, links, uv, mod, '$blendmodulatetexture', values, '$blendmasktransform')
            separate = nodes.new('ShaderNodeSeparateColor'); links.new(modnode.outputs['Color'], separate.inputs[0])
            if number(values, '$maskedblending'):
                blend = separate.outputs['Green']
            else:
                low = math_node(nodes, links, 'MINIMUM', math_node(nodes, links, 'MAXIMUM', math_node(nodes, links, 'SUBTRACT', separate.outputs['Green'], separate.outputs['Red']), 0), 1)
                high = math_node(nodes, links, 'MINIMUM', math_node(nodes, links, 'MAXIMUM', math_node(nodes, links, 'ADD', separate.outputs['Green'], separate.outputs['Red']), 0), 1)
                width = math_node(nodes, links, 'MAXIMUM', math_node(nodes, links, 'SUBTRACT', high, low), 1e-6)
                blend = math_node(nodes, links, 'DIVIDE', math_node(nodes, links, 'SUBTRACT', blend, low), width)
                blend = math_node(nodes, links, 'MINIMUM', math_node(nodes, links, 'MAXIMUM', blend, 0), 1)
                blend = math_node(nodes, links, 'MULTIPLY', math_node(nodes, links, 'MULTIPLY', blend, blend), math_node(nodes, links, 'SUBTRACT', 3, math_node(nodes, links, 'MULTIPLY', 2, blend)))
    if textures.get('$basetexture2'):
        second = texture(nodes, links, uv, textures['$basetexture2'], '$basetexture2', values, '$basetexturetransform')
        albedo = mix_color(nodes, links, 'MIX', albedo, second.outputs['Color'], blend, '$basetexture2 blend')
        alpha = math_node(nodes, links, 'ADD', math_node(nodes, links, 'MULTIPLY', alpha, math_node(nodes, links, 'SUBTRACT', 1, blend)), math_node(nodes, links, 'MULTIPLY', second.outputs['Alpha'], blend))
    tint = shader_color(values, '$color')
    tint2 = shader_color(values, '$color2')
    if number(values, '$blendtintbybasealpha') and not number(values, '$selfillum'):
        # Source's skin shader reserves base alpha for tint, rather than
        # opacity, and lets the tint replace the base color as well as multiply.
        if hasattr(tint, 'is_output') or hasattr(tint2, 'is_output'):
            combined = mix_color(nodes, links, 'MULTIPLY', tint, tint2, name='Source paint and material tint')
        else:
            combined = tuple(tint[i] * tint2[i] for i in range(3)) + (1.0,)
        tinted = mix_color(nodes, links, 'MULTIPLY', albedo, combined, name='$color tint')
        replacement = shader_number(values, '$blendtintcoloroverbase')
        if replacement:
            tinted = mix_color(nodes, links, 'MIX', tinted, combined, replacement,
                               '$blendtintcoloroverbase')
        albedo = mix_color(nodes, links, 'MIX', albedo, tinted,
                           base_node.outputs['Alpha'] if base_node else 1.0,
                           '$blendtintbybasealpha')
    else:
        if tint != (1, 1, 1, 1):
            albedo = mix_color(nodes, links, 'MULTIPLY', albedo, tint, name='$color')
        if tint2 != (1, 1, 1, 1):
            albedo = mix_color(nodes, links, 'MULTIPLY', albedo, tint2, name='$color2')
    detail = textures.get('$detail')
    if detail:
        detail_transform = '$detailtexturetransform' if ('$detailtexturetransform' in values or
            has_transform_proxy(values, '$detailtexturetransform')) else '$basetexturetransform'
        if model_projection and number(values, '$seamless_detail'):
            detail_scale = (number(values, '$seamless_scale', 1) * number(values, '$detailscale', 4) *
                            _seamless_detail_scale(values, detail_transform))
            detail_node = seamless_texture(nodes, links, detail, '$detail', detail_scale)
        else:
            detail_node = texture(nodes, links, uv, detail, '$detail', values, detail_transform, number(values, '$detailscale', 4))
        mode = int(number(values, '$detailblendmode'))
        if mode not in (5, 6, 9):
            dc = mix_color(nodes, links, 'MULTIPLY', detail_node.outputs['Color'],
                           shader_color(values, '$detailtint'), name='$detailtint')
        factor = shader_number(values, '$detailblendfactor', 1)
        if mode in (3, 8, 9) or number(values, '$detail_alpha_mask_base_texture'):
            inverse = math_node(nodes, links, 'SUBTRACT', 1, factor) if hasattr(factor, 'is_output') else 1 - factor
        if mode == 0:
            dc = mix_color(nodes, links, 'MULTIPLY', dc, (2, 2, 2, 1))
            albedo = mix_color(nodes, links, 'MULTIPLY', albedo, dc, factor, '$detailblendmode 0')
        elif mode == 1:
            albedo = mix_color(nodes, links, 'ADD', albedo, dc, factor, '$detailblendmode 1')
        elif mode in (2, 3, 4):
            fac = factor if mode == 3 else math_node(nodes, links, 'MULTIPLY', factor, detail_node.outputs['Alpha'] if mode == 2 else math_node(nodes, links, 'SUBTRACT', 1, alpha))
            albedo = mix_color(nodes, links, 'MIX', albedo, dc, fac, '$detailblendmode ' + str(mode))
            if mode == 3:
                alpha = math_node(nodes, links, 'ADD', math_node(nodes, links, 'MULTIPLY', alpha, inverse), math_node(nodes, links, 'MULTIPLY', detail_node.outputs['Alpha'], factor))
            elif mode == 4:
                alpha = detail_node.outputs['Alpha']
        elif mode == 7:
            channels = nodes.new('ShaderNodeSeparateColor'); links.new(dc, channels.inputs['Color'])
            pattern = math_node(nodes, links, 'ADD', math_node(nodes, links, 'MULTIPLY', channels.outputs['Red'], math_node(nodes, links, 'SUBTRACT', 1, alpha)), math_node(nodes, links, 'MULTIPLY', detail_node.outputs['Alpha'], alpha))
            pattern = math_node(nodes, links, 'MULTIPLY', pattern, 2)
            albedo = mix_color(nodes, links, 'MULTIPLY', albedo, pattern, factor, '$detailblendmode 7')
        elif mode == 8:
            albedo = mix_color(nodes, links, 'MULTIPLY', albedo, dc, factor, '$detailblendmode 8')
            alpha = math_node(nodes, links, 'MULTIPLY', alpha, math_node(nodes, links, 'ADD', inverse, math_node(nodes, links, 'MULTIPLY', factor, detail_node.outputs['Alpha'])))
        if mode == 9 or number(values, '$detail_alpha_mask_base_texture'):
            alpha = math_node(nodes, links, 'MULTIPLY', alpha, math_node(nodes, links, 'ADD', inverse, math_node(nodes, links, 'MULTIPLY', factor, detail_node.outputs['Alpha'])))
    bump = ssbump or normal
    bump_node = texture(nodes, links, uv, bump, '$bumpmap', values, '$bumptransform') if bump else None
    bump_color = bump_node.outputs['Color'] if bump_node else None
    bump_alpha = bump_node.outputs['Alpha'] if bump_node else 1.0
    if bump_color is not None and textures.get('$bumpmap2'):
        bump2 = texture(nodes, links, uv, textures['$bumpmap2'], '$bumpmap2', values, '$bumptransform2')
        bump_alpha = math_node(nodes, links, 'ADD', math_node(nodes, links, 'MULTIPLY', bump_alpha, math_node(nodes, links, 'SUBTRACT', 1, blend)), math_node(nodes, links, 'MULTIPLY', bump2.outputs['Alpha'], blend))
        if textures.get('$bumpmask') and not ssbump:
            mask = texture(nodes, links, uv, textures['$bumpmask'], '$bumpmask', values, '$basetexturetransform')
            combined = mix_color(nodes, links, 'ADD', bump_color, bump2.outputs['Color'], name='$bumpmap combined')
            combined = mix_color(nodes, links, 'SUBTRACT', combined, (0.5, 0.5, 0.5, 1))
            bump_color = mix_color(nodes, links, 'MIX', mask.outputs['Color'], combined, mask.outputs['Alpha'], '$bumpmask blend')
            bump_alpha = math_node(nodes, links, 'MULTIPLY', bump_alpha, mask.outputs['Alpha'])
        else:
            bump_color = mix_color(nodes, links, 'MIX', bump_color, bump2.outputs['Color'], blend, '$bumpmap2 blend')
    return albedo, alpha, bump_color, bump_node, bump_alpha, blend
