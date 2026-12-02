"""Source light decoding and VRAD response curves (linear /255 intensities)."""

from dataclasses import dataclass, field
import math
import struct

from ..bsp.entity_data import entities_from_blob


EMIT_TYPES = {0: 'SURFACE', 1: 'POINT', 2: 'SPOT', 3: 'SUN', 5: 'AMBIENT'}
ENTITY_TYPES = {'light': 'POINT', 'light_spot': 'SPOT', 'light_environment': 'SUN'}


@dataclass
class SourceLight:
    kind: str
    origin: tuple = (0.0, 0.0, 0.0)
    intensity: tuple = (0.0, 0.0, 0.0)
    direction: tuple = (0.0, 0.0, -1.0)
    constant: float = 1.0
    linear: float = 0.0
    quadratic: float = 0.0
    inner_cos: float = 1.0
    outer_cos: float = 0.0
    exponent: float = 1.0
    radius: float = 0.0
    fade_start: float = 0.0
    fade_end: float = -1.0
    cap_distance: float = 1.0e22
    sun_spread: float = 0.0
    style: int = 0
    name: str = ''
    source: str = 'entity'
    index: int = -1
    entity_index: int = -1
    flags: int = 0
    texinfo: int = -1
    owner: int = -1
    shadow_offset: tuple = (0.0, 0.0, 0.0)
    start_disabled: bool = False
    properties: dict = field(default_factory=dict)


@dataclass
class ProjectedLight:
    """The initial state of an env_projectedtexture entity, in Source units."""
    origin: tuple
    angles: tuple
    intensity: tuple
    fov: float
    near: float
    far: float
    texture: str
    enabled: bool
    shadows: bool
    name: str
    entity_index: int
    properties: dict = field(default_factory=dict)


@dataclass(frozen=True)
class CubemapSample:
    origin: tuple
    size: int
    index: int
    source: str = 'compiled'


def parse_cubemap_samples(blob):
    """Read SDK dcubemapsample_t records from BSP LUMP_CUBEMAPS (42)."""
    record = struct.Struct('<3iB3x')
    if len(blob) % record.size:
        raise ValueError('CUBEMAPS length is not a multiple of 16')
    return [CubemapSample(tuple(values[:3]), values[3], index)
            for index, values in enumerate(record.iter_unpack(blob))]


def projector_response(distance, far):
    """SDK flashlight linear attenuation and the 60%-to-100% range fade."""
    if distance <= 0 or far <= 0:
        return 0.0
    fade = min(1.0, max(0.0, (far - distance) / (0.4 * far)))
    return min(1.0, 100.0 / distance) * fade


def _number(entity, key, default=0.0):
    try:
        value = float(entity.get(key, default))
        return value if math.isfinite(value) else default
    except (ValueError, TypeError):
        return default


def _vector(text):
    try:
        values = tuple(float(value) for value in text.split())
        if len(values) == 3 and all(math.isfinite(value) for value in values):
            return values
    except ValueError:
        pass
    return (0.0, 0.0, 0.0)


def cubemap_samples_from_entities(entities):
    """Fallback for maps retaining env_cubemap entities but no compiled lump."""
    samples = []
    for index, entity in enumerate(entities):
        if entity.get('classname', '').lower() != 'env_cubemap':
            continue
        try:
            origin = tuple(float(value) for value in entity.get('origin', '').split())
            if len(origin) != 3 or not all(math.isfinite(value) for value in origin):
                continue
            size = max(0, min(255, int(_number(entity, 'cubemapsize'))))
        except (ValueError, TypeError, OverflowError):
            continue
        samples.append(CubemapSample(origin, size, index, source='entity'))
    return samples


def parse_projected_lights(entities):
    """Read runtime projectors separately from VRAD's static worldlights."""
    lights = []
    for index, entity in enumerate(entities):
        if entity.get('classname', '').lower() != 'env_projectedtexture':
            continue
        try:
            color = [float(v) for v in entity.get('lightcolor', '255 255 255 255').split()]
            if len(color) not in (3, 4) or not all(math.isfinite(v) for v in color):
                raise ValueError
        except (TypeError, ValueError):
            color = [255.0] * 4
        scale = (color[3] if len(color) == 4 and color[3] > 0 else 255.0) / 255.0
        scale *= max(0.0, _number(entity, 'brightnessscale', 1.0))
        # GammaToLinear in the SDK rounds to an 8-bit lookup table and clamps
        # values at 0.95 to one. The fourth component is a linear multiplier.
        def gamma(channel):
            channel = max(0.0, channel / 255.0)
            return 1.0 if channel >= 0.95 else (round(channel * 255.0) / 255.0) ** 2.2

        flags = int(_number(entity, 'spawnflags', 1))
        near = max(0.0, _number(entity, 'nearz', 4.0))
        far = max(near + 0.001, _number(entity, 'farz', 750.0))
        lights.append(ProjectedLight(
            origin=_vector(entity.get('origin', '')), angles=_vector(entity.get('angles', '')),
            intensity=tuple(gamma(v) * scale for v in color[:3]),
            fov=min(170.0, max(0.1, _number(entity, 'lightfov', 45.0))), near=near, far=far,
            texture=entity.get('texturename', 'effects/flashlight001').strip() or 'effects/flashlight001',
            enabled=bool(flags & 1), shadows=bool(_number(entity, 'enableshadows')),
            name=entity.get('targetname', ''), entity_index=index, properties=dict(entity)))
    return lights


def light_for_string(text, hdr=False):
    """VRAD LightForString: gamma 2.2, 1/3/4/8 numbers; negative = fallback."""
    try:
        values = tuple(float(value) for value in text.split())
    except ValueError:
        return None
    if len(values) == 8:
        values = values[4:] if hdr else values[:4]
    if len(values) not in (1, 3, 4) or not all(math.isfinite(v) and v >= 0 for v in values):
        return None
    rgb = values[:3] if len(values) > 1 else values * 3
    scale = values[3] / 255.0 if len(values) == 4 else 1.0
    return tuple((v / 255.0) ** 2.2 * scale for v in rgb)


def entity_intensity(entity, hdr=False, ambient=False):
    key = '_ambient' if ambient else '_light'
    value = light_for_string(entity.get(key + 'hdr', ''), True) if hdr else None
    if value is None:
        value = light_for_string(entity.get(key, ''), hdr)
    if value is None:
        return None
    scale_key = '_ambientscalehdr' if ambient else '_lightscalehdr'
    scale = max(0.0, _number(entity, scale_key, 1.0)) if hdr else 1.0
    return tuple(channel * scale for channel in value)


def light_direction(entity, targets):
    origin = _vector(entity.get('origin', ''))
    if entity.get('target') in targets:
        dest = _vector(targets[entity['target']].get('origin', ''))
        delta = tuple(b - a for a, b in zip(origin, dest))
        length = math.sqrt(sum(v * v for v in delta))
        if length:
            return tuple(v / length for v in delta)
    angles = _vector(entity.get('angles', ''))
    angle = _number(entity, 'angle')
    yaw = math.radians(angle or angles[1])
    x, y = ((0.0, 0.0) if angle in (-1, -2) else (math.cos(yaw), math.sin(yaw)))
    # Deliberately follow SetupLightNormalFromProps, including its legacy angle
    # sentinels: the final pitch assignment overwrites their Z component.
    pitch = math.radians(_number(entity, 'pitch') or angles[0])
    return (x * math.cos(pitch), y * math.cos(pitch), math.sin(pitch))


def fitted_attenuation(d50, d0):
    """Port SolveInverseQuadraticMonotonic and VRAD's d50 normalization."""
    if d0 < d50:
        d0 = 2.0 * d50
    a, b, c = 0.0, 1.0, 0.0
    (x1, y1), (x2, y2), (x3, y3) = sorted(((0.0, 1.0), (d50, 2.0), (d0, 256.0)))
    if x1 != x2 and x2 != x3:
        # Matches SDK SolveInverseQuadraticMonotonic (tests 2*a+b, blends middle point in 0.05 steps).
        for step in range(21):
            blend = step * 0.05
            middle = (1.0 - blend) * y2 + blend * (y1 + (y3 - y1) * (x2 - x1) / (x3 - x1))
            a = ((y3 - y1) / (x3 - x1) - (middle - y1) / (x2 - x1)) / (x3 - x2)
            b = (middle - y1) / (x2 - x1) - a * (x1 + x2)
            c = y1 - x1 * (b + a * x1)
            derivative = 2.0 * a + b
            if not ((y1 < y2 < y3 and derivative < 0.0) or
                    (y1 > y2 > y3 and derivative > 0.0)):
                break
    scale = 2.0 / (c + d50 * (b + d50 * a))
    return c * scale, b * scale, a * scale, d0


def set_entity_falloff(light, entity, scale_intensity=True):
    d50 = _number(entity, '_fifty_percent_distance')
    if d50:
        constant, linear, quadratic, d0 = fitted_attenuation(
            d50, _number(entity, '_zero_percent_distance'))
        light.constant, light.linear, light.quadratic = constant, linear, quadratic
        if _number(entity, '_hardfalloff'):
            light.fade_start, light.fade_end = 0.75 * d0 + 0.25 * d50, d0
        elif quadratic:
            cap = -linear / (2.0 * quadratic)
            if cap > 0:
                light.cap_distance = light.fade_start = cap
                light.fade_end = 10.0 * cap
    else:
        coeffs = [_number(entity, key) for key in ('_constant_attn', '_linear_attn', '_quadratic_attn')]
        coeffs = [v if v >= 0.001 else 0.0 for v in coeffs]
        if not any(coeffs):
            coeffs[0] = 1.0
        light.constant, light.linear, light.quadratic = coeffs
        light.radius = max(0.0, _number(entity, '_distance'))
        if scale_intensity:
            ratio = coeffs[0] + 100.0 * coeffs[1] + 10000.0 * coeffs[2]
            light.intensity = tuple(v * ratio for v in light.intensity)


def parse_entity_lights(entities, hdr=False):
    targets = {}
    for entity in entities:
        if entity.get('targetname'):
            targets.setdefault(entity['targetname'], entity)
    lights, environment_seen = [], False
    for index, entity in enumerate(entities):
        kind = ENTITY_TYPES.get(entity.get('classname', '').lower())
        if kind is None or (kind == 'SUN' and environment_seen):
            continue
        light = SourceLight(
            kind, origin=_vector(entity.get('origin', '')),
            intensity=entity_intensity(entity, hdr) or (0.0, 0.0, 0.0),
            direction=light_direction(entity, targets), style=int(_number(entity, 'style')),
            name=entity.get('targetname', ''), entity_index=index,
            start_disabled=bool(int(_number(entity, 'spawnflags')) & 1),
            properties=dict(entity))
        if kind in ('POINT', 'SPOT'):
            set_entity_falloff(light, entity)
        if kind == 'SPOT':
            inner = _number(entity, '_inner_cone') or 10.0
            outer = max(inner, _number(entity, '_cone') or inner)
            if inner == outer == 180.0:
                light.kind = 'POINT'
            else:
                light.inner_cos = math.cos(math.radians(min(90.0, max(0.0, inner))))
                light.outer_cos = math.cos(math.radians(min(90.0, max(0.0, outer))))
                light.exponent = max(0.0, _number(entity, '_exponent'))
        lights.append(light)
        if kind == 'SUN':
            environment_seen = True
            light.start_disabled = False
            light.sun_spread = max(0.0, _number(entity, 'sunspreadangle'))
            ambient = entity_intensity(entity, hdr, ambient=True)
            if ambient is None:
                ambient = tuple(v * 0.5 for v in light.intensity)
                if hdr:
                    ambient = tuple(v * max(0.0, _number(entity, '_ambientscalehdr', 1.0)) for v in ambient)
            lights.append(SourceLight('AMBIENT', intensity=ambient, origin=light.origin,
                                      entity_index=index, properties=dict(entity)))
    return lights


def parse_worldlights(blob, version=0):
    """SDK v0 (88 bytes), Source/SFM v1 (+shadow_cast_offset, 100 bytes)."""
    if version not in (0, 1):
        raise ValueError(f'WORLDLIGHTS version {version} is unsupported')
    record = struct.Struct('<' + ('12f' if version else '9f') + '3i7f3i')
    if len(blob) % record.size:
        raise ValueError(f'WORLDLIGHTS length is not a multiple of {record.size}')
    lights, warnings = [], []
    for index, values in enumerate(record.iter_unpack(blob)):
        vector_count = 12 if version else 9
        vectors, rest = values[:vector_count], values[vector_count:]
        if not all(math.isfinite(v) for v in (*vectors, *rest[3:10])):
            raise ValueError(f'WORLDLIGHTS record {index} contains non-finite values')
        _cluster, emit_type, style, inner, outer, exponent, radius, c, l, q, flags, texinfo, owner = rest
        if emit_type not in EMIT_TYPES:
            warnings.append(f'WORLDLIGHTS {index}: unsupported emit type {emit_type}')
            continue
        lights.append(SourceLight(
            EMIT_TYPES[emit_type], origin=tuple(vectors[:3]), intensity=tuple(max(0.0, v) for v in vectors[3:6]),
            direction=tuple(vectors[6:9]), constant=c, linear=l, quadratic=q,
            inner_cos=inner, outer_cos=outer, exponent=max(0.0, exponent), radius=max(0.0, radius),
            style=style, source='worldlight', index=index, flags=flags, texinfo=texinfo,
            owner=owner, shadow_offset=tuple(vectors[9:12]) if version else (0.0, 0.0, 0.0)))
    return lights, warnings


def lights_from_document(document):
    """Read compiled worldlights (enriched by entities), or fall back to entities if absent."""
    entities = entities_from_blob(document.lump_bytes(0))
    entity_lights = parse_entity_lights(entities, document.mode == 'HDR')
    lump_index = 54 if document.mode == 'HDR' else 15
    blob = document.lump_bytes(lump_index)
    if not blob:
        return entity_lights, []
    lights, warnings = parse_worldlights(blob, document.lumps[lump_index]['version'])
    unmatched = list(entity_lights)
    for light in lights:
        candidates = [(sum((a - b) ** 2 for a, b in zip(light.origin, e.origin)), i, e)
                      for i, e in enumerate(unmatched) if e.kind == light.kind and e.style == light.style]
        # VRAD exports its linked list in reverse order. Co-located spots must
        # match by direction rather than borrowing the other lamp's fade/name.
        def match_score(item):
            distance, _, candidate = item
            direction_error = (sum((a - b) ** 2 for a, b in zip(light.direction, candidate.direction))
                               if light.kind in ('SPOT', 'SUN') else 0.0)
            intensity_error = sum(abs(a - b) / max(1.0, abs(a), abs(b))
                                  for a, b in zip(light.intensity, candidate.intensity))
            return distance, direction_error, intensity_error

        match = min(candidates, default=None, key=match_score)
        if match and (match[0] <= 1.0 or light.kind in ('SUN', 'AMBIENT')):
            _, i, entity = match
            unmatched.pop(i)
            light.name, light.entity_index = entity.name, entity.entity_index
            light.properties, light.start_disabled = entity.properties, entity.start_disabled
            light.sun_spread = entity.sun_spread
            light.fade_start, light.fade_end = entity.fade_start, entity.fade_end
            light.cap_distance = entity.cap_distance
    if any(light.source == 'worldlight' and light.entity_index < 0 and light.kind in ('POINT', 'SPOT') for light in lights):
        warnings.append('Some static light entities were stripped; compiled falloff is retained, but their hard-fade distances are unavailable.')
    for light in lights:
        if light.entity_index < 0 and light.kind in ('POINT', 'SPOT') and light.quadratic:
            cap = -light.linear / (2.0 * light.quadratic)
            if cap > 0:
                # Reconstruct SDK cap/fade so a stripped negative quadratic cannot cross zero.
                light.cap_distance = light.fade_start = cap
                light.fade_end = 10.0 * cap
    if any(light.kind == 'SURFACE' for light in lights):
        warnings.append('Emissive surface records use cosine point emitters; the BSP does not store their emitting patch shapes.')
    return lights, warnings


def distance_response(light, distance):
    """Reference VRAD response for tests and inspecting imported values."""
    raw_distance = distance
    distance = max(1.0, distance)
    evaluated = min(distance, light.cap_distance)
    denominator = light.constant + evaluated * (light.linear + evaluated * light.quadratic)
    # VRAD uses a signed reciprocal. Replacing a negative denominator with a
    # positive epsilon turns Lakeside's weak subtractive lights into a flood.
    value = (math.copysign(1.0 / max(abs(denominator), 1.0e-20), denominator)
             if denominator else 0.0)
    if light.kind == 'SURFACE':
        value = 1.0 / max(raw_distance * raw_distance, 1.0e-20)
    if light.fade_end > light.fade_start:
        t = min(1.0, max(0.0, (light.fade_end - distance) / (light.fade_end - light.fade_start)))
        value *= t ** 3 * (t * (t * 6.0 - 15.0) + 10.0)
    if light.radius > 0 and raw_distance > light.radius:
        value = 0.0
    return value


def angular_response(light, cosine):
    if light.kind == 'SURFACE':
        return max(0.0, cosine)
    if light.kind != 'SPOT':
        return 1.0
    if cosine <= light.outer_cos:
        return 0.0
    if cosine > light.inner_cos:
        return cosine
    t = (cosine - light.outer_cos) / max(light.inner_cos - light.outer_cos, 1.0e-20)
    return cosine * min(1.0, max(0.0, t)) ** (light.exponent or 1.0)
