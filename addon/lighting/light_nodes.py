"""Shader node groups for Cycles lights, sunlight, and texture projection."""
import math

import bpy

GROUP_VERSION = 6
SKY_GROUP_VERSION = 1
GROUP_NAME = 'Source BSP Light Response'


def _socket(group, name, kind='NodeSocketFloat', default=0.0, description=''):
    socket = group.interface.new_socket(name=name, in_out='INPUT', socket_type=kind)
    socket.default_value = default
    socket.description = description
    return socket


class _Graph:
    def __init__(self, tree):
        self.tree = tree
        self.depth = {}
        self.rows = {}

    def node(self, kind, label, depth=0):
        node = self.tree.nodes.new(kind)
        node.label = label
        node.name = label
        row = self.rows.get(depth, 0)
        node.location = (depth * 215, -row * 165)
        self.rows[depth] = row + 1
        self.depth[node.name] = depth
        return node

    def connect(self, value, socket):
        if isinstance(value, (float, int)):
            socket.default_value = value
        else:
            self.tree.links.new(value, socket)

    def math(self, operation, a, b=None, label=None):
        sources = [v for v in (a, b) if v is not None and not isinstance(v, (float, int))]
        depth = 1 + max((self.depth.get(v.node.name, 0) for v in sources), default=0)
        node = self.node('ShaderNodeMath', label or operation.replace('_', ' ').title(), depth)
        node.operation = operation
        if operation == 'COMPARE':
            node.inputs[2].default_value = 0.0
        self.connect(a, node.inputs[0])
        if b is not None:
            self.connect(b, node.inputs[1])
        return node.outputs[0]


def _compact_light_math(group):
    """Fold single-consumer scalar ops and quintic fade; skip animated node trees."""
    if group.animation_data is not None:
        return 0
    before = len(group.nodes)

    def value(socket):
        return socket.links[0].from_socket if socket.is_linked else socket.default_value

    def math_node(node, operation):
        return (node.bl_idname == 'ShaderNodeMath' and node.operation == operation
                and not node.mute)

    def exclusive(node, consumer):
        links = node.outputs[0].links
        return len(links) == 1 and links[0].to_node == consumer

    def constant(socket, number):
        return not socket.is_linked and socket.default_value == number

    # min(max(x, 0), 1) is exactly the Math node's output Clamp option.
    for upper in tuple(group.nodes):
        if (not math_node(upper, 'MINIMUM') or upper.use_clamp
                or not constant(upper.inputs[1], 1.0) or not upper.inputs[0].is_linked):
            continue
        lower = upper.inputs[0].links[0].from_node
        if (not math_node(lower, 'MAXIMUM') or lower.use_clamp
                or not constant(lower.inputs[1], 0.0) or not lower.inputs[0].is_linked
                or not exclusive(lower, upper)):
            continue
        source = lower.inputs[0].links[0].from_socket
        producer = source.node
        if producer.bl_idname != 'ShaderNodeMath' or producer.mute or not exclusive(producer, lower):
            continue
        producer.use_clamp = True
        producer.label = upper.label
        for link in tuple(upper.outputs[0].links):
            group.links.new(source, link.to_socket)
        group.nodes.remove(upper)
        group.nodes.remove(lower)

    # Keep the final node (and its output links), replacing a*b + c with FMA.
    for name in tuple(group.nodes.keys()):
        node = group.nodes.get(name)
        if node is None or not (math_node(node, 'ADD') or math_node(node, 'SUBTRACT')):
            continue
        for index in (0, 1):
            socket = node.inputs[index]
            if not socket.is_linked:
                continue
            product = socket.links[0].from_node
            if (not math_node(product, 'MULTIPLY') or product.use_clamp
                    or not exclusive(product, node)):
                continue
            a, b = (value(s) for s in product.inputs[:2])
            c = value(node.inputs[1 - index])
            if node.operation == 'SUBTRACT':
                if index == 0:
                    if not isinstance(c, float):
                        continue
                    c = -c  # a*b - constant
                elif isinstance(a, float):
                    a = -a  # c - constant*b
                elif isinstance(b, float):
                    b = -b  # c - a*constant
                else:
                    continue
            for target in node.inputs:
                for link in tuple(target.links):
                    group.links.remove(link)
            node.operation = 'MULTIPLY_ADD'
            for source, target in zip((a, b, c), node.inputs):
                if isinstance(source, float):
                    target.default_value = source
                else:
                    group.links.new(source, target)
            group.nodes.remove(product)
            break

    # Replace guarded quintic fade polynomial with Smoother Step Map Range.
    fade = group.nodes.get('Source quintic fade')
    if (fade is not None and math_node(fade, 'MULTIPLY') and not fade.use_clamp
            and all(s.is_linked for s in fade.inputs[:2])):
        power, polynomial = (s.links[0].from_node for s in fade.inputs[:2])
        if (math_node(power, 'POWER') and not power.use_clamp
                and constant(power.inputs[1], 3.0) and power.inputs[0].is_linked
                and math_node(polynomial, 'MULTIPLY_ADD') and not polynomial.use_clamp
                and constant(polynomial.inputs[2], 10.0) and polynomial.inputs[1].is_linked
                and exclusive(power, fade) and exclusive(polynomial, fade)):
            t = power.inputs[0].links[0].from_socket
            inner = polynomial.inputs[1].links[0].from_node
            if (t.node.bl_idname == 'ShaderNodeMath' and t.node.use_clamp
                    and value(polynomial.inputs[0]) == t
                    and math_node(inner, 'MULTIPLY_ADD') and not inner.use_clamp
                    and value(inner.inputs[0]) == t
                    and constant(inner.inputs[1], 6.0) and constant(inner.inputs[2], -15.0)
                    and exclusive(inner, polynomial)):
                mapped = group.nodes.new('ShaderNodeMapRange')
                mapped.data_type = 'FLOAT'
                mapped.interpolation_type = 'SMOOTHERSTEP'
                mapped.clamp = True
                for socket, number in zip(mapped.inputs[1:5], (0.0, 1.0, 0.0, 1.0)):
                    socket.default_value = number
                group.links.new(t, mapped.inputs['Value'])
                mapped.label, mapped.location = fade.label, fade.location
                name = fade.name
                for link in tuple(fade.outputs[0].links):
                    group.links.new(mapped.outputs['Result'], link.to_socket)
                for node in (fade, power, polynomial, inner):
                    group.nodes.remove(node)
                mapped.name = name
    _compact_distance_fade(group)
    _compact_light_operations(group)
    return before - len(group.nodes)


def _compact_distance_fade(group):
    """Map distance directly through Smoother Step (end <= start still disables fade)."""
    if group.animation_data is not None:
        return
    fade = group.nodes.get('Source quintic fade')
    if (fade is None or fade.bl_idname != 'ShaderNodeMapRange' or fade.mute
            or fade.data_type != 'FLOAT' or fade.interpolation_type != 'SMOOTHERSTEP'
            or any(s.is_linked or s.default_value != v
                   for s, v in zip(fade.inputs[1:5], (0.0, 1.0, 0.0, 1.0)))
            or not fade.inputs['Value'].is_linked):
        return

    def source(socket):
        return socket.links[0].from_socket if socket.is_linked else None

    def math_node(node, operation, consumer, *, clamp=False):
        return (node.bl_idname == 'ShaderNodeMath' and node.operation == operation
                and not node.mute and node.use_clamp == clamp
                and len(node.outputs[0].links) == 1
                and node.outputs[0].links[0].to_node == consumer)

    position = source(fade.inputs['Value']).node
    if (not math_node(position, 'DIVIDE', fade, clamp=True)
            or not all(s.is_linked for s in position.inputs[:2])):
        return
    numerator, guard = (source(s).node for s in position.inputs[:2])
    if (not math_node(numerator, 'SUBTRACT', position)
            or not all(s.is_linked for s in numerator.inputs[:2])
            or not math_node(guard, 'MAXIMUM', position)
            or not guard.inputs[0].is_linked or guard.inputs[1].is_linked
            or not math.isclose(guard.inputs[1].default_value, 1e-20, rel_tol=1e-6)):
        return
    span = source(guard.inputs[0]).node
    if (span.bl_idname != 'ShaderNodeMath' or span.operation != 'SUBTRACT'
            or span.mute or span.use_clamp or not all(s.is_linked for s in span.inputs[:2])
            or source(span.inputs[0]) != source(numerator.inputs[0])):
        return
    group.links.new(source(numerator.inputs[1]), fade.inputs['Value'])
    group.links.new(source(span.inputs[1]), fade.inputs['From Min'])
    group.links.new(source(span.inputs[0]), fade.inputs['From Max'])
    fade.inputs['To Min'].default_value = 1.0
    fade.inputs['To Max'].default_value = 0.0
    for node in (position, numerator, guard):
        group.nodes.remove(node)


def _compact_light_operations(group):
    """Use Float Mix, Light Falloff and Dot Product for local-light operations."""
    if group.animation_data is not None:
        return

    def value(socket):
        return socket.links[0].from_socket if socket.is_linked else socket.default_value

    def math_node(node, operation):
        return (node.bl_idname == 'ShaderNodeMath' and node.operation == operation
                and not node.mute and not node.use_clamp)

    def exclusive(socket, consumer):
        return len(socket.links) == 1 and socket.links[0].to_node == consumer

    def one_minus(socket, consumer):
        if socket.is_linked:
            node = socket.links[0].from_node
            if (math_node(node, 'SUBTRACT') and value(node.inputs[0]) == 1.0
                    and exclusive(node.outputs[0], consumer)):
                return node
        return None

    def connect(source, socket):
        if isinstance(source, (int, float)):
            socket.default_value = source
        else:
            group.links.new(source, socket)

    def replace(old, new, output, removed):
        name = old.name
        new.parent = old.parent
        new.label, new.location, new.width = old.label, old.location, old.width
        for link in tuple(old.outputs[0].links):
            group.links.new(output, link.to_socket)
        for node in removed:
            group.nodes.remove(node)
        new.name = name

    for name in tuple(group.nodes.keys()):
        node = group.nodes.get(name)
        if node is None or not math_node(node, 'MULTIPLY_ADD'):
            continue
        complement = one_minus(node.inputs[1], node)
        if complement is not None and node.inputs[2].is_linked:
            # A*(1-factor) + B*factor, including the reference attenuation.
            product = node.inputs[2].links[0].from_node
            factor = value(complement.inputs[1])
            if (not math_node(product, 'MULTIPLY')
                    or not exclusive(product.outputs[0], node)
                    or value(product.inputs[1]) != factor):
                continue
            a, b = value(node.inputs[0]), value(product.inputs[0])
            removed = (node, complement, product)
        else:
            # response*enabled + (1-enabled).
            complement = one_minus(node.inputs[2], node)
            if complement is None or value(complement.inputs[1]) != value(node.inputs[1]):
                continue
            a, b, factor = 1.0, value(node.inputs[0]), value(node.inputs[1])
            removed = (node, complement)
        mix = group.nodes.new('ShaderNodeMix')
        mix.data_type = 'FLOAT'
        # Preserve extrapolation when an artist sets a control outside 0..1.
        mix.clamp_factor = False
        for source, socket in zip((factor, a, b), (mix.inputs[0], mix.inputs[2], mix.inputs[3])):
            connect(source, socket)
        replace(node, mix, mix.outputs[0], removed)

    compensation = group.nodes.get('Replace Cycles inverse-square falloff')
    if (compensation is not None and math_node(compensation, 'MULTIPLY')
            and compensation.inputs[1].is_linked):
        square = compensation.inputs[1].links[0].from_node
        if (math_node(square, 'POWER') and value(square.inputs[1]) == 2.0
                and square.inputs[0].is_linked and exclusive(square.outputs[0], compensation)):
            distance = square.inputs[0].links[0].from_socket
            if (distance.node.bl_idname == 'ShaderNodeLightPath' and not distance.node.mute
                    and distance.name == 'Ray Length'):
                # Light Falloff Constant (Smooth=0) equals Strength * r^2; keep in color so Strength stays constant.
                falloff = group.nodes.new('ShaderNodeLightFalloff')
                falloff.inputs['Smooth'].default_value = 0.0
                connect(value(compensation.inputs[0]), falloff.inputs['Strength'])
                replace(compensation, falloff, falloff.outputs['Constant'], (compensation, square))

    separate = group.nodes.get('Local ray direction')
    if (separate is not None and separate.bl_idname == 'ShaderNodeSeparateXYZ'
            and not separate.mute and separate.inputs[0].is_linked
            and not separate.outputs['X'].is_linked and not separate.outputs['Y'].is_linked
            and len(separate.outputs['Z'].links) == 1):
        negated = separate.outputs['Z'].links[0].to_node
        if (math_node(negated, 'MULTIPLY') and value(negated.inputs[0]) == separate.outputs['Z']
                and value(negated.inputs[1]) == -1.0):
            dot = group.nodes.new('ShaderNodeVectorMath')
            dot.operation = 'DOT_PRODUCT'
            connect(value(separate.inputs[0]), dot.inputs[0])
            dot.inputs[1].default_value = (0.0, 0.0, -1.0)
            replace(negated, dot, dot.outputs['Value'], (negated, separate))


def _signed_reciprocal(graph, denominator, name, *, guard_name=None):
    """Keep VRAD's falloff sign while making an exactly zero denominator dark."""
    magnitude = graph.math('ABSOLUTE', denominator, label=name + ' magnitude')
    guarded = graph.math('MAXIMUM', magnitude, 1.0e-20, guard_name or name + ' guard')
    sign = graph.math('SIGN', denominator, label=name + ' sign')
    return graph.math('DIVIDE', sign, guarded, name)


def _sampling_emission(graph, p, strength, response, emission):
    """Keep Emission Strength constant-foldable (at 100 Source units) for Light Tree; put varying response in Color."""
    m = graph.math
    reference = m('MINIMUM', 100.0, p['Falloff Cap Distance'], 'Sampling reference distance')
    denominator = m('ADD', p['Constant'], m('MULTIPLY', reference,
        m('ADD', p['Linear'], m('MULTIPLY', reference, p['Quadratic']))))
    attenuation = _signed_reciprocal(graph, denominator, 'Sampling reference attenuation')
    attenuation = m('ADD',
        m('MULTIPLY', attenuation, m('SUBTRACT', 1.0, p['Surface Emitter'])),
        m('MULTIPLY', 0.0001, p['Surface Emitter']))
    reference_bu = m('DIVIDE', 100.0, p['Source Units per Blender Unit'])
    raw_gain = m('MULTIPLY', attenuation, m('POWER', reference_bu, 2.0))
    magnitude = m('MAXIMUM', m('ABSOLUTE', raw_gain), 1.0e-20, 'Sampling normalization magnitude')
    sign = m('SUBTRACT', 1.0, m('MULTIPLY', 2.0, m('LESS_THAN', raw_gain, 0.0)))
    gain = m('MULTIPLY', magnitude, sign, 'Constant sampling normalization')
    sample_strength = m('MULTIPLY', strength, gain, 'Cycles sampling strength')
    color_gain = m('DIVIDE', response, gain, 'Varying Source response in color')
    color = graph.node('ShaderNodeVectorMath', 'Source color times response',
                       graph.depth[color_gain.node.name] + 1)
    color.operation = 'SCALE'
    graph.tree.links.new(p['Color'], color.inputs[0])
    graph.tree.links.new(color_gain, color.inputs['Scale'])
    graph.tree.links.new(color.outputs['Vector'], emission.inputs['Color'])
    graph.tree.links.new(sample_strength, emission.inputs['Strength'])


def source_light_group(*, normalize_direction=False):
    """Shared VRAD local-light shader group (1 W carrier * 4*pi^2 * r^2 matches Source /255 diffuse)."""
    existing = next((group for group in bpy.data.node_groups
                     if group.get('sbsp_light_group_version') == GROUP_VERSION
                     and group.get('sbsp_kind') == 'light_response'
                     and bool(group.get('sbsp_normalize_direction', False)) == normalize_direction), None)
    if existing is not None:
        return existing
    group = bpy.data.node_groups.new(GROUP_NAME, 'ShaderNodeTree')
    group['sbsp_kind'] = 'light_response'
    group['sbsp_light_group_version'] = GROUP_VERSION
    group['sbsp_normalize_direction'] = normalize_direction
    group.description = 'Source SDK VRAD distance and angular response for a normalized 1 W Cycles light'
    _socket(group, 'Color', 'NodeSocketColor', (1, 1, 1, 1),
            'Scene-linear color from Source Rec.709 RGB, normalized by its brightest Source channel')
    for name, default, description in (
        ('Source Intensity', 1.0, 'Maximum compiled linear intensity, in Source /255 lightmap units'),
        ('Brightness Scale', 1.0, 'Artistic/calibration multiplier; Source transport and tone mapping differ'),
        ('Enabled', 1.0, 'Zero for an initially dark switchable light; styles are not animated'),
        ('Source Units per Blender Unit', 1.0, 'Inverse of the geometry import scale'),
        ('Constant', 1.0, 'Constant denominator coefficient'),
        ('Linear', 0.0, 'Linear denominator coefficient, in Source units'),
        ('Quadratic', 0.0, 'Quadratic denominator coefficient, in Source units'),
        ('Fade Start', 0.0, 'Source distance at which the quintic fade begins'),
        ('Fade End', -1.0, 'Source distance at which the fade reaches zero; <= start disables it'),
        ('Falloff Cap Distance', 1.0e22, 'Maximum distance used to evaluate the attenuation denominator'),
        ('Cutoff Distance', 0.0, 'Compiled engine radius in Source units; zero disables this cutoff'),
        ('Spot', 0.0, 'Enable Source spotlight cosine and fringe'),
        ('Surface Emitter', 0.0, 'Enable a one-sided cosine approximation of a compiled emissive patch'),
        ('Inner Cone (degrees)', 0.0, 'Source _inner_cone HALF angle, in degrees'),
        ('Outer Cone (degrees)', 90.0, 'Source _cone HALF angle, in degrees'),
        ('Exponent', 1.0, 'VRAD fringe exponent; 0 and 1 both give a linear fringe'),
    ):
        _socket(group, name, default=default, description=description)
    group.interface.new_socket(name='Light', in_out='OUTPUT', socket_type='NodeSocketShader')
    graph = _Graph(group)
    inputs = graph.node('NodeGroupInput', 'Source controls', 0)
    inputs.width = 240
    p = inputs.outputs
    path = graph.node('ShaderNodeLightPath', 'Distance to receiver', 0)
    distance_bu = path.outputs['Ray Length']
    raw_distance = graph.math('MULTIPLY', distance_bu, p['Source Units per Blender Unit'], 'Distance in Source units')
    distance = graph.math('MAXIMUM', raw_distance, 1.0, 'VRAD one-unit near clamp')
    evaluated = graph.math('MINIMUM', distance, p['Falloff Cap Distance'], 'Cap denominator evaluation distance')
    linear = graph.math('MULTIPLY', evaluated, p['Quadratic'], 'Quadratic times distance')
    linear = graph.math('ADD', p['Linear'], linear, 'Linear plus quadratic times distance')
    denominator = graph.math('MULTIPLY', evaluated, linear)
    denominator = graph.math('ADD', denominator, p['Constant'], 'c + l*d + q*d*d')
    attenuation = _signed_reciprocal(graph, denominator, 'Source distance attenuation',
                                     guard_name='Guard zero denominator')
    surface_dist = graph.math('POWER', graph.math('MAXIMUM', raw_distance, 1.0e-10),
                              -2.0, 'Emissive patch inverse square')
    attenuation = graph.math('ADD',
        graph.math('MULTIPLY', attenuation, graph.math('SUBTRACT', 1.0, p['Surface Emitter'])),
        graph.math('MULTIPLY', surface_dist, p['Surface Emitter']))

    span = graph.math('SUBTRACT', p['Fade End'], p['Fade Start'], 'Fade span')
    fade_enabled = graph.math('GREATER_THAN', span, 0.0, 'Has distance fade')
    t = graph.math('DIVIDE', graph.math('SUBTRACT', p['Fade End'], distance),
                   graph.math('MAXIMUM', span, 1.0e-20))
    t = graph.math('MINIMUM', graph.math('MAXIMUM', t, 0.0), 1.0, 'Reversed fade position')
    polynomial = graph.math('ADD', graph.math('MULTIPLY', t,
        graph.math('SUBTRACT', graph.math('MULTIPLY', t, 6.0), 15.0)), 10.0)
    fade = graph.math('MULTIPLY', graph.math('POWER', t, 3.0), polynomial, 'Source quintic fade')
    fade = graph.math('ADD', graph.math('MULTIPLY', fade, fade_enabled),
                       graph.math('SUBTRACT', 1.0, fade_enabled))
    attenuation = graph.math('MULTIPLY', attenuation, fade)
    cutoff = graph.math('MAXIMUM', graph.math('LESS_THAN', p['Cutoff Distance'], 1.0e-20),
                         graph.math('SUBTRACT', 1.0,
                                    graph.math('GREATER_THAN', raw_distance, p['Cutoff Distance'])))
    attenuation = graph.math('MULTIPLY', attenuation, cutoff, 'Apply compiled engine radius')

    geometry = graph.node('ShaderNodeNewGeometry', 'Light ray direction', 0)
    transform = graph.node('ShaderNodeVectorTransform', 'Follow light rotation', 1)
    transform.vector_type = 'VECTOR'
    transform.convert_from, transform.convert_to = 'WORLD', 'OBJECT'
    group.links.new(geometry.outputs['Incoming'], transform.inputs[0])
    direction = transform.outputs[0]
    if normalize_direction:
        # World-to-object includes the map parent's scale. Only the direction,
        # not that magnitude, belongs in the Source spotlight cosine.
        normalize = graph.node('ShaderNodeVectorMath', 'Normalize light direction', 2)
        normalize.operation = 'NORMALIZE'
        group.links.new(direction, normalize.inputs[0])
        direction = normalize.outputs['Vector']
    separate = graph.node('ShaderNodeSeparateXYZ', 'Local ray direction', 3 if normalize_direction else 2)
    group.links.new(direction, separate.inputs[0])
    cosine = graph.math('MAXIMUM', graph.math('MULTIPLY', separate.outputs['Z'], -1.0), 0.0,
                        'Cosine along local -Z emission axis')
    inner_cos = graph.math('COSINE', graph.math('MULTIPLY', p['Inner Cone (degrees)'], math.pi / 180.0))
    outer_cos = graph.math('COSINE', graph.math('MULTIPLY', p['Outer Cone (degrees)'], math.pi / 180.0))
    width = graph.math('MAXIMUM', graph.math('SUBTRACT', inner_cos, outer_cos), 1.0e-20)
    fringe = graph.math('DIVIDE', graph.math('SUBTRACT', cosine, outer_cos), width)
    fringe = graph.math('MINIMUM', graph.math('MAXIMUM', fringe, 0.0), 1.0)
    exponent = graph.math('ADD', p['Exponent'], graph.math('COMPARE', p['Exponent'], 0.0), 'VRAD exponent zero means linear')
    fringe = graph.math('POWER', fringe, exponent, 'Source spotlight fringe')
    inside = graph.math('GREATER_THAN', cosine, outer_cos)
    angular = graph.math('MULTIPLY', graph.math('MULTIPLY', fringe, cosine), inside)
    angular = graph.math('ADD', graph.math('MULTIPLY', angular, p['Spot']),
                          graph.math('SUBTRACT', 1.0, p['Spot']))
    surface = graph.math('ADD', graph.math('MULTIPLY', cosine, p['Surface Emitter']),
                          graph.math('SUBTRACT', 1.0, p['Surface Emitter']))
    response = graph.math('MULTIPLY', attenuation, graph.math('MULTIPLY', angular, surface))
    response = graph.math('MULTIPLY', response, graph.math('POWER', distance_bu, 2.0), 'Replace Cycles inverse-square falloff')
    strength = graph.math('MULTIPLY', p['Source Intensity'], 4.0 * math.pi * math.pi, 'Source to Cycles diffuse scale')
    strength = graph.math('MULTIPLY', strength, graph.math('MULTIPLY', p['Enabled'], p['Brightness Scale']))
    emission = graph.node('ShaderNodeEmission', 'Source light emission', graph.depth[strength.node.name] + 1)
    _sampling_emission(graph, p, strength, response, emission)
    emission.location.x = max(link.from_node.location.x for link in group.links
                              if link.to_node == emission) + 215
    output = graph.node('NodeGroupOutput', 'Light output', graph.depth[emission.name] + 1)
    output.location.x = emission.location.x + 215
    group.links.new(emission.outputs[0], output.inputs['Light'])
    _compact_light_math(group)
    return group


def source_sky_group():
    name = 'Source BSP Sky Lighting'
    existing = next((group for group in bpy.data.node_groups
                     if group.get('sbsp_kind') == 'sky_response'
                     and group.get('sbsp_light_group_version') == SKY_GROUP_VERSION), None)
    if existing:
        return existing
    group = bpy.data.node_groups.new(name, 'ShaderNodeTree')
    group['sbsp_kind'], group['sbsp_light_group_version'] = 'sky_response', SKY_GROUP_VERSION
    _socket(group, 'Color', 'NodeSocketColor', (1, 1, 1, 1))
    _socket(group, 'Source Intensity', default=1.0)
    _socket(group, 'Brightness Scale', default=1.0)
    _socket(group, 'Cycles Conversion', default=1.0,
            description='Pi for a Sun carrier; one for a World background')
    group.interface.new_socket(name='Light', in_out='OUTPUT', socket_type='NodeSocketShader')
    group.interface.new_socket(name='Background', in_out='OUTPUT', socket_type='NodeSocketShader')
    graph = _Graph(group)
    inputs = graph.node('NodeGroupInput', 'Source sky controls')
    strength = graph.math('MULTIPLY', inputs.outputs['Source Intensity'], inputs.outputs['Brightness Scale'])
    strength = graph.math('MULTIPLY', strength, inputs.outputs['Cycles Conversion'])
    emission = graph.node('ShaderNodeEmission', 'Sun emission', 3)
    group.links.new(inputs.outputs['Color'], emission.inputs['Color'])
    group.links.new(strength, emission.inputs['Strength'])
    output = graph.node('NodeGroupOutput', 'Sky output', 4)
    group.links.new(emission.outputs[0], output.inputs['Light'])
    background = graph.node('ShaderNodeBackground', 'Sky ambient', 3)
    group.links.new(inputs.outputs['Color'], background.inputs['Color'])
    group.links.new(strength, background.inputs['Strength'])
    group.links.new(background.outputs[0], output.inputs['Background'])
    return group


def projector_group(image):
    """Cycles flashlight shader: Source attenuation and a square image frustum."""
    for group in bpy.data.node_groups:
        if group.get('sbsp_kind') == 'projector_response' and group.get('sbsp_projector_version') == 1:
            texture = group.nodes.get('Projection texture')
            if (texture.image if texture else None) == image:
                return group
    group = bpy.data.node_groups.new('Source BSP Projected Light', 'ShaderNodeTree')
    group['sbsp_kind'], group['sbsp_projector_version'] = 'projector_response', 1
    _socket(group, 'Color', 'NodeSocketColor', (1, 1, 1, 1))
    for name, default in (('Source Intensity', 1.0), ('Brightness Scale', 1.0), ('Enabled', 1.0),
                          ('Source Units per Blender Unit', 1.0), ('FOV (degrees)', 45.0),
                          ('Near Distance', 4.0), ('Far Distance', 750.0)):
        _socket(group, name, default=default)
    group.interface.new_socket(name='Light', in_out='OUTPUT', socket_type='NodeSocketShader')
    graph = _Graph(group)
    p = graph.node('NodeGroupInput', 'Projector controls').outputs
    m = graph.math
    ray = graph.node('ShaderNodeLightPath', 'Ray distance')
    distance_bu = ray.outputs['Ray Length']
    distance = m('MULTIPLY', distance_bu, p['Source Units per Blender Unit'], 'Distance in Source units')
    attenuation = m('MINIMUM', 1.0, m('DIVIDE', 100.0, m('MAXIMUM', distance, 1.0e-10)),
                    'Source flashlight attenuation')
    fade = m('DIVIDE', m('SUBTRACT', p['Far Distance'], distance),
             m('MAXIMUM', m('MULTIPLY', p['Far Distance'], 0.4), 1.0e-10))
    fade = m('MINIMUM', 1.0, m('MAXIMUM', 0.0, fade), 'Source end fade')

    geometry = graph.node('ShaderNodeNewGeometry', 'Light ray direction')
    transform = graph.node('ShaderNodeVectorTransform', 'Follow projector rotation')
    transform.vector_type = 'VECTOR'
    transform.convert_from, transform.convert_to = 'WORLD', 'OBJECT'
    group.links.new(geometry.outputs['Incoming'], transform.inputs[0])
    normalize = graph.node('ShaderNodeVectorMath', 'Normalize light direction')
    normalize.operation = 'NORMALIZE'
    group.links.new(transform.outputs[0], normalize.inputs[0])
    separate = graph.node('ShaderNodeSeparateXYZ', 'Local ray direction')
    group.links.new(normalize.outputs['Vector'], separate.inputs[0])
    forward = m('MULTIPLY', separate.outputs['Z'], -1.0, 'Forward')
    depth = m('MULTIPLY', distance, forward, 'Projection depth')
    within = m('MULTIPLY', m('GREATER_THAN', depth, p['Near Distance']),
               m('LESS_THAN', depth, p['Far Distance']), 'Near and far clipping')
    tangent = m('TANGENT', m('MULTIPLY', p['FOV (degrees)'], math.pi / 360.0))
    denominator = m('MAXIMUM', m('MULTIPLY', m('MULTIPLY', 2.0, tangent), forward), 1.0e-10)
    u = m('ADD', 0.5, m('DIVIDE', separate.outputs['X'], denominator), 'Horizontal projection')
    v = m('ADD', 0.5, m('DIVIDE', separate.outputs['Y'], denominator), 'Vertical projection')
    square = m('MULTIPLY', m('MULTIPLY', m('GREATER_THAN', u, 0.0), m('LESS_THAN', u, 1.0)),
               m('MULTIPLY', m('GREATER_THAN', v, 0.0), m('LESS_THAN', v, 1.0)), 'Square frustum')
    response = m('MULTIPLY', m('MULTIPLY', attenuation, fade), m('MULTIPLY', within, square))
    response = m('MULTIPLY', response, m('POWER', distance_bu, 2.0), 'Replace inverse-square falloff')

    # A constant strength lets Cycles' light sampler see this light's size;
    # place all direction- and distance-varying terms in its emission color.
    reference_bu = m('DIVIDE', 100.0, m('MAXIMUM', p['Source Units per Blender Unit'], 1.0e-10))
    reference_gain = m('MAXIMUM', m('POWER', reference_bu, 2.0), 1.0e-20)
    strength = m('MULTIPLY', p['Source Intensity'], 4.0 * math.pi * math.pi)
    strength = m('MULTIPLY', strength, m('MULTIPLY', p['Enabled'], p['Brightness Scale']))
    strength = m('MULTIPLY', strength, reference_gain, 'Cycles sampling strength')
    color = p['Color']
    if image is not None:
        uv = graph.node('ShaderNodeCombineXYZ', 'Projection coordinates')
        group.links.new(u, uv.inputs['X']); group.links.new(v, uv.inputs['Y'])
        texture = graph.node('ShaderNodeTexImage', 'Projection texture')
        texture.image, texture.extension = image, 'CLIP'
        group.links.new(uv.outputs[0], texture.inputs['Vector'])
        colored = graph.node('ShaderNodeVectorMath', 'Tint projection texture')
        colored.operation = 'MULTIPLY'
        group.links.new(color, colored.inputs[0]); group.links.new(texture.outputs['Color'], colored.inputs[1])
        color = colored.outputs['Vector']
    colored_response = graph.node('ShaderNodeVectorMath', 'Projected color and falloff')
    colored_response.operation = 'SCALE'
    group.links.new(color, colored_response.inputs[0])
    group.links.new(m('DIVIDE', response, reference_gain), colored_response.inputs['Scale'])
    emission = graph.node('ShaderNodeEmission', 'Projector emission')
    group.links.new(colored_response.outputs['Vector'], emission.inputs['Color'])
    group.links.new(strength, emission.inputs['Strength'])
    output = graph.node('NodeGroupOutput', 'Projector output')
    group.links.new(emission.outputs[0], output.inputs['Light'])
    return group
