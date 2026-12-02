"""Ordered VMT proxies compiled to native Blender driver expressions (time = 0 at frame 1)."""
import math
import re
from typing import NamedTuple


TIME_NODE = 'Source material time'

# Neutral client proxy outputs. RGB values are in Source's linear space.
ENGINE_RESULTS = {
    'burnlevel': (0.0, 'Burn level', (0.0, 1.0)),
    'yellowlevel': ((1.0, 1.0, 1.0), 'Jarate tint', None),
    'modelglowcolor': ((1.0, 1.0, 1.0), 'Model glow color', None),
    'stickybombglowcolor': ((1.0, 1.0, 1.0), 'Stickybomb glow color', None),
    'itemtintcolor': ((0.0, 0.0, 0.0), 'Item paint color', None),
    'invulnlevel': (1.0, 'ÜberCharge material level', (0.0, 1.0)),
    'communityweapon': (0.0, 'Community weapon flag', (0.0, 1.0)),
    'heartbeatscale': (0.6, 'Heartbeat scale', None),
    'benefactorlevel': (1000.0, 'Benefactor level', None),
    'wheatlyeyeglow': (0.0, 'Wheatly eye glow', None),
    'stattrakillum': (0.75, 'StatTrak illumination', None),
    'alpha': (1.0, 'Entity opacity', (0.0, 1.0)),
    'cloakfactor': (0.0, 'Cloak level', (0.0, 1.0)),
    'cloakcolortint': ((1.0, 1.0, 1.0), 'Cloak tint', None),
}

SHADER_RESULTS = frozenset({
    '$alpha', '$alpha2', '$alphatestreference', '$blendtintcoloroverbase',
    '$cloakfactor', '$cloakcolortint', '$color', '$color2', '$detailblendfactor',
    '$detailtint', '$envmaptint', '$phongboost', '$phongexponent',
    '$phongfresnelranges', '$phongtint', '$refracttint', '$rimlightboost',
    '$rimlightexponent', '$selfillumtint', '$selfillumfresnelminmaxexp',
})


class LinearRamp(NamedTuple):
    target: str
    rate: object
    initial: object


class Sine(NamedTuple):
    target: str
    period: object
    minimum: object
    maximum: object
    offset: object


class Arithmetic(NamedTuple):
    operation: str
    first: object
    second: object


class EngineValue(NamedTuple):
    variable: str
    proxy: str
    component: int = -1


class Select(NamedTuple):
    condition: object
    yes: object
    no: object


EXPRESSIONS = (LinearRamp, Sine, Arithmetic, EngineValue, Select)


class TextureTransform(NamedTuple):
    center: tuple
    scale: tuple
    rotate: object
    translate: tuple


def proxy_entries(values):
    entries = values.get('proxies', ())
    if isinstance(entries, dict):  # Materials saved before ordered proxy parsing.
        entries = entries.items()
    elif not isinstance(entries, (list, tuple)):
        return
    for entry in entries:
        if (isinstance(entry, (list, tuple)) and len(entry) == 2
                and isinstance(entry[0], str) and isinstance(entry[1], dict)):
            yield entry[0].lower(), entry[1]


def scroll_settings(settings):
    """Validate constant proxy inputs; variable-valued inputs need other proxies."""
    target = str(settings.get('texturescrollvar', '')).strip().lower()
    if not target.startswith('$'):
        raise ValueError('TextureScroll has no texturescrollvar')
    try:
        rate = float(settings.get('texturescrollrate', 1))
        angle = float(settings.get('texturescrollangle', 0))
        scale = float(settings.get('texturescale', 1))
    except (TypeError, ValueError) as error:
        raise ValueError('TextureScroll needs constant rate, angle and scale') from error
    if not all(math.isfinite(x) for x in (rate, angle, scale)):
        raise ValueError('TextureScroll inputs must be finite')
    return target, rate, math.radians(angle), scale


def _target(raw):
    value = str(raw).strip().lower()
    if not re.fullmatch(r'\$[a-z_0-9]+', value):
        raise ValueError(f'unsupported proxy result variable: {raw!r}')
    return value


def _scalar(raw):
    if isinstance(raw, EXPRESSIONS):
        return raw
    try:
        value = float(raw)
    except (TypeError, ValueError) as error:
        raise ValueError(f'proxy input is not a scalar: {raw!r}') from error
    if not math.isfinite(value):
        raise ValueError('proxy inputs must be finite')
    return value


def _vector2(raw):
    if isinstance(raw, str) and not raw.strip().startswith(('[', '{')):
        raw = raw.replace(',', ' ').split()
    return _components(raw, 2)


def _operand(raw):
    if isinstance(raw, EXPRESSIONS):
        return raw
    if isinstance(raw, str) and raw.strip().startswith(('[', '{')):
        raw = raw.strip()
        scale = 255.0 if raw.startswith('{') else 1.0
        raw = tuple(_scalar(value) / scale for value in raw[1:-1].replace(',', ' ').split())
    if isinstance(raw, (list, tuple)):
        if not raw:
            raise ValueError('proxy vector input is empty')
        return tuple(_scalar(value) for value in raw)
    return _scalar(raw)


def _components(raw, size):
    value = _operand(raw)
    if type(value) is tuple:
        if len(value) == 1:
            return value * size
        if len(value) < size:
            raise ValueError(f'proxy vector input needs {size} components')
        return value[:size]
    return (value,) * size


def _componentwise(factory, *args):
    count = max((len(value) for value in args if type(value) is tuple), default=0)
    if count:
        return tuple(factory(*items) for items in zip(*(_components(arg, count) for arg in args)))
    return factory(*args)


def _compile_proxies(values):
    """Evaluate ordered VMT proxy writes into per-transform snapshots and shader inputs."""
    entries = list(proxy_entries(values))
    state = {key: (1.0, 1.0, 1.0) for key in
             ('$color', '$color2', '$detailtint', '$envmaptint', '$selfillumtint', '$cloakcolortint')}
    state.update({'$selfillumfresnelminmaxexp': (0.0, 1.0, 1.0)})
    state.update({key.lower(): value for key, value in values.items() if key.startswith('$')})
    writers = {str(settings.get('resultvar', settings.get('texturescrollvar', ''))).strip().lower().split('[', 1)[0]
               for _, settings in entries}
    written, consumed = set(), set()
    transforms, warnings = {}, []
    engine_writers = {}
    for name, settings in entries:
        if name in ENGINE_RESULTS:
            target = str(settings.get('resultvar', '')).strip().lower()
            engine_writers.setdefault(target, set()).add(name)

    def read(raw):
        if isinstance(raw, str) and raw.strip().startswith('$'):
            name, _, component = raw.strip().lower().partition('[')
            if name in writers and name not in written:
                raise ValueError(f'proxy reads {name} before its writer; stateful proxy chains are unsupported')
            if name not in state:
                raise ValueError(f'proxy references missing material variable: {name}')
            consumed.add(name)
            raw = state[name]
            if component:
                index = int(component.removesuffix(']'))
                return _components(raw, index + 1)[index]
        return raw

    def write(raw, value):
        match = re.fullmatch(r'(\$[a-z_0-9]+)(?:\[([0-3])\])?', str(raw).strip().lower())
        if not match:
            raise ValueError(f'unsupported proxy result variable: {raw!r}')
        target, component = match.groups()
        if component is not None:
            index = int(component)
            current = _operand(state.get(target, 0))
            size = max(index + 1, 2, len(current) if type(current) is tuple else 1)
            channels = list(_components(current, size))
            channels[index] = _scalar(value)
            value = tuple(channels)
        state[target] = value
        written.add(target)

    def engine_result(target, proxy):
        default, description, _ = ENGINE_RESULTS[proxy]
        key = f'{target} ({description})' if len(engine_writers.get(target, ())) > 1 else target
        value = (tuple(EngineValue(key, proxy, i) for i in range(len(default)))
                 if isinstance(default, tuple) else EngineValue(key, proxy))
        write(target, value)

    for name, settings in entries:
        try:
            if name == 'alpha':
                engine_result('$alpha', name)
            elif name in ENGINE_RESULTS and name not in {'cloakfactor', 'cloakcolortint'}:
                engine_result(_target(settings.get('resultvar', '')), name)
            elif name in {'invis', 'spy_invis', 'building_invis', 'weapon_invis'}:
                engine_result('$cloakfactor', 'cloakfactor')
                if name == 'spy_invis':
                    engine_result('$cloakcolortint', 'cloakcolortint')
            elif name == 'texturescroll':
                scroll = scroll_settings(settings)
                transforms[scroll[0]] = (name, scroll)
            elif name == 'linearramp':
                target = _target(settings.get('resultvar', ''))
                rate = _scalar(read(settings.get('rate', 1)))
                initial = _scalar(read(settings.get('initialvalue', 0)))
                state[target] = LinearRamp(target, rate, initial)
                written.add(target)
            elif name == 'sine':
                target = _target(settings.get('resultvar', ''))
                period = _scalar(read(settings.get('sineperiod', 1)))
                minimum = _scalar(read(settings.get('sinemin', 0)))
                maximum = _scalar(read(settings.get('sinemax', 1)))
                offset = _scalar(read(settings.get('timeoffset', 0)))
                state[target] = Sine(target, period, minimum, maximum, offset)
                written.add(target)
            elif name in ('add', 'subtract', 'multiply', 'divide', 'abs'):
                first = _operand(read(settings.get('srcvar1', 0)))
                second = _operand(read(settings.get('srcvar2', 0))) if name != 'abs' else 0.0
                write(settings.get('resultvar'), _componentwise(
                    lambda a, b: Arithmetic(name, a, b), first, second))
            elif name == 'selectfirstifnonzero':
                first = _operand(read(settings.get('srcvar1', 0)))
                second = _operand(read(settings.get('srcvar2', 0)))
                channels = first if type(first) is tuple else (first,)
                magnitude = 0.0
                for channel in channels:
                    magnitude = Arithmetic('maximum', magnitude, Arithmetic('abs', channel, 0.0))
                condition = Arithmetic('greater_than', magnitude, 0.01 if type(first) is tuple else 0.0)
                write(settings.get('resultvar'), _componentwise(
                    lambda a, b: Select(condition, a, b), first, second))
            elif name == 'lessorequal':
                first = _scalar(read(settings.get('srcvar1', 0)))
                second = _scalar(read(settings.get('srcvar2', 0)))
                low = _operand(read(settings.get('lessequalvar', 0)))
                high = _operand(read(settings.get('greatervar', 0)))
                condition = Arithmetic('greater_than', first, second)
                write(settings.get('resultvar'), _componentwise(
                    lambda lo, hi: Select(condition, hi, lo), low, high))
            elif name == 'equals':
                write(settings.get('resultvar'), _operand(read(settings.get('srcvar1', 0))))
            elif name == 'texturetransform':
                target = _target(settings.get('resultvar', ''))

                def parameter(field, default, parse):
                    reference = settings.get(field)
                    if reference is None or reference == '':
                        return default
                    if not isinstance(reference, str) or not reference.strip().startswith('$'):
                        raise ValueError(f'TextureTransform {field} needs a material variable')
                    return parse(read(reference))

                transform = TextureTransform(
                    parameter('centervar', (0.5, 0.5), _vector2),
                    parameter('scalevar', (1.0, 1.0), _vector2),
                    parameter('rotatevar', 0.0, _scalar),
                    parameter('translatevar', (0.0, 0.0), _vector2))
                transforms[target] = (name, transform)
                written.add(target)
            else:
                warnings.append(f'unsupported material proxy: {name}')
        except ValueError as error:
            warnings.append(f'{name}: {error}')
    for target in sorted(written - consumed - transforms.keys() - SHADER_RESULTS):
        warnings.append(f'unsupported material proxy result: {target}')
    outputs = {key: state[key] for key in written & SHADER_RESULTS}
    return transforms, outputs, warnings


def transform_proxies(values, *, shader_outputs=False):
    transforms, outputs, warnings = _program(values)
    if shader_outputs:
        return transforms, warnings
    return transforms, warnings + [f'unsupported proxy output in a UV-only material: {key}'
                                    for key in sorted(outputs)]


def _program(values):
    return values.program if isinstance(values, ShaderParameters) else _compile_proxies(values)


def has_transform_proxy(values, key):
    return key.lower() in _program(values)[0]


def clear_proxy_drivers(nodes):
    for node in nodes:
        if node.name == TIME_NODE or node.get('sbsp_proxy_input'):
            node.outputs[0].driver_remove('default_value')


def _time(nodes):
    time = nodes.get(TIME_NODE)
    if time is None:
        import bpy
        time = nodes.new('ShaderNodeValue'); time.name = TIME_NODE
        time.label = 'Seconds from frame 1'
        driver = time.outputs[0].driver_add('default_value').driver
        driver.type = 'SCRIPTED'
        driver.expression = '(frame - 1) * fps_base / fps'
        for name in ('fps', 'fps_base'):
            variable = driver.variables.new(); variable.name = name
            variable.type = 'SINGLE_PROP'
            variable.targets[0].id_type = 'SCENE'
            variable.targets[0].id = bpy.context.scene
            variable.targets[0].data_path = 'render.' + name
    return time.outputs[0]


def _scroll_uv(nodes, links, uv, scroll, detail_scale):
    target, rate, angle, scale = scroll
    # A TextureScroll proxy writes a new matrix rather than adding to the VMT
    # transform. Source's V runs down; both scale and translation must flip.
    multiply = nodes.new('ShaderNodeVectorMath'); multiply.operation = 'SCALE'
    multiply.name = target + ' scroll scale'
    links.new(uv.outputs['UV'], multiply.inputs[0])
    multiply.inputs['Scale'].default_value = scale * detail_scale
    offset = nodes.new('ShaderNodeCombineXYZ'); offset.name = target + ' scroll offset'
    time = _time(nodes)
    for axis, speed, origin in (('X', rate * math.cos(angle), 0),
                                ('Y', rate * math.sin(angle), 1 - scale)):
        motion = nodes.new('ShaderNodeMath'); motion.operation = 'MULTIPLY'
        links.new(time, motion.inputs[0]); motion.inputs[1].default_value = speed
        # Source wraps each translation independently, including negative time.
        wrap = nodes.new('ShaderNodeMath'); wrap.operation = 'FRACT'
        links.new(motion.outputs[0], wrap.inputs[0])
        add = nodes.new('ShaderNodeMath'); add.operation = 'MULTIPLY_ADD'
        links.new(wrap.outputs[0], add.inputs[0])
        add.inputs[1].default_value = detail_scale if axis == 'X' else -detail_scale
        add.inputs[2].default_value = (origin * detail_scale + 1 - detail_scale) if axis == 'Y' else 0
        links.new(add.outputs[0], offset.inputs[axis])
    result = nodes.new('ShaderNodeVectorMath'); result.operation = 'ADD'
    result.name = target + ' TextureScroll'
    links.new(multiply.outputs[0], result.inputs[0]); links.new(offset.outputs[0], result.inputs[1])
    return result.outputs[0]


def _assign(links, socket, value):
    if hasattr(value, 'is_output'):
        links.new(value, socket)
    else:
        socket.default_value = value


class ShaderParameters(dict):
    """Keep authored VMT data serializable while building its evaluated inputs."""
    def __init__(self, material, values):
        super().__init__(values)
        self.program = _compile_proxies(values)
        self.material = material
        self.expression_nodes = {}

    def output(self, key):
        return self.program[1].get(key)

    def socket(self, value):
        tree = self.material.node_tree
        return _expression_socket(tree.nodes, tree.links, self.expression_nodes, value, self.material)

    def scalar(self, key, default):
        value = self.output(key)
        if value is None:
            return default
        return self.socket(value[0] if type(value) is tuple else value)

    def vector(self, key, default):
        value = self.output(key)
        if value is None:
            return default
        if type(value) is tuple and 1 < len(value) < len(default):
            value = (*value, *default[len(value):])
        return tuple(self.socket(item) for item in _components(value, len(default)))


def _engine_socket(nodes, material, value):
    default, description, limits = ENGINE_RESULTS[value.proxy]
    key = value.variable
    if key not in material:
        material[key] = default
    options = {'default': default, 'description': description + ' (Source material proxy)'}
    if isinstance(default, tuple):
        options.update(subtype='COLOR', min=0.0, soft_max=1.0)
    elif limits:
        options.update(min=limits[0], max=limits[1])
    material.id_properties_ui(key).update(**options)
    node = nodes.new('ShaderNodeValue')
    node['sbsp_proxy_input'] = True
    suffix = '' if value.component < 0 else f'[{value.component}]'
    node.name = 'Source ' + key + suffix
    node.label = description if value.component < 0 else f'{description} {"RGB"[value.component]}'
    output = node.outputs[0]
    driver = output.driver_add('default_value').driver
    driver.type = 'AVERAGE'
    variable = driver.variables.new()
    variable.type = 'SINGLE_PROP'
    target = variable.targets[0]
    target.id_type = 'MATERIAL'
    target.id = material
    target.data_path = f'["{key}"]{suffix}'
    return output


def _expression_socket(nodes, links, cache, value, material=None):
    if not isinstance(value, EXPRESSIONS):
        return value
    if value in cache:
        return cache[value]

    def scalar(item):
        return _expression_socket(nodes, links, cache, item, material)

    def math_socket(operation, *inputs, label=''):
        node = nodes.new('ShaderNodeMath')
        node.operation = operation
        if label:
            node.name = node.label = label
        for socket, item in zip(node.inputs, inputs):
            _assign(links, socket, item)
        return node.outputs[0]

    if isinstance(value, EngineValue):
        if material is None:
            default = ENGINE_RESULTS[value.proxy][0]
            result = default if value.component < 0 else default[value.component]
        else:
            result = _engine_socket(nodes, material, value)
    elif isinstance(value, Arithmetic):
        operation = 'ABSOLUTE' if value.operation == 'abs' else value.operation.upper()
        result = math_socket(operation, scalar(value.first), scalar(value.second),
                             label='Source ' + value.operation.title())
    elif isinstance(value, Select):
        yes, no = scalar(value.yes), scalar(value.no)
        result = math_socket('MULTIPLY_ADD', scalar(value.condition), math_socket('SUBTRACT', yes, no), no)
    elif isinstance(value, LinearRamp):
        result = math_socket('MULTIPLY_ADD', _time(nodes), scalar(value.rate), scalar(value.initial),
                             label='Source LinearRamp ' + value.target)
    else:
        period = scalar(value.period)
        phase = math_socket('DIVIDE', math_socket('SUBTRACT', _time(nodes), scalar(value.offset)),
                            period if hasattr(period, 'is_output') or period != 0 else 1.0)
        wave = math_socket('SINE', math_socket('MULTIPLY', phase, math.pi * 2),
                           label='Source Sine ' + value.target)
        normalized = math_socket('MULTIPLY_ADD', wave, .5, .5)
        minimum = scalar(value.minimum)
        result = math_socket('MULTIPLY_ADD', normalized,
                             math_socket('SUBTRACT', scalar(value.maximum), minimum), minimum)
    cache[value] = result
    return result


def _transform_uv(nodes, links, uv, key, transform, detail_scale, values):
    material = values.material if isinstance(values, ShaderParameters) else None
    cache = values.expression_nodes if material is not None else {}

    def scalar(value):
        return _expression_socket(nodes, links, cache, value, material)

    def vector(value):
        node = nodes.new('ShaderNodeCombineXYZ')
        for socket, component in zip(node.inputs, value):
            _assign(links, socket, scalar(component))
        return node.outputs[0]

    def operation(op, first, second):
        node = nodes.new('ShaderNodeVectorMath'); node.operation = op
        _assign(links, node.inputs[0], first); _assign(links, node.inputs[1], second)
        return node.outputs[0]

    # Work in Source UV coordinates so noncentral pivots, nonuniform scale and
    # translation follow matrixproxy.cpp's T * C * R * S * -C matrix exactly.
    source = operation('ADD', operation('MULTIPLY', uv.outputs['UV'], (1, -1, 1)), (0, 1, 0))
    center = vector(transform.center)
    scaled = operation('MULTIPLY', operation('SUBTRACT', source, center),
                       operation('ADD', vector(transform.scale), (0, 0, 1)))
    rotate = nodes.new('ShaderNodeVectorRotate'); rotate.rotation_type = 'Z_AXIS'
    rotate.name = key + ' proxy rotation'
    links.new(scaled, rotate.inputs['Vector'])
    angle = scalar(transform.rotate)
    if hasattr(angle, 'is_output'):
        radians = nodes.new('ShaderNodeMath'); radians.operation = 'MULTIPLY'
        links.new(angle, radians.inputs[0]); radians.inputs[1].default_value = math.pi / 180
        links.new(radians.outputs[0], rotate.inputs['Angle'])
    else:
        rotate.inputs['Angle'].default_value = math.radians(angle)
    result = operation('ADD', operation('ADD', rotate.outputs['Vector'], center), vector(transform.translate))
    if detail_scale != 1:
        result = operation('MULTIPLY', result, (detail_scale, detail_scale, 1))
    result = operation('ADD', operation('MULTIPLY', result, (1, -1, 1)), (0, 1, 0))
    result.node.name = result.node.label = key + ' TextureTransform'
    return result


def proxy_uv(nodes, links, uv, values, key, detail_scale=1.0):
    """Return the final matrix written to this texture, or None for a static UV."""
    transform = _program(values)[0].get(key.lower())
    if transform is None:
        return None
    name, settings = transform
    if name == 'texturescroll':
        return _scroll_uv(nodes, links, uv, settings, detail_scale)
    return _transform_uv(nodes, links, uv, key, settings, detail_scale, values)
