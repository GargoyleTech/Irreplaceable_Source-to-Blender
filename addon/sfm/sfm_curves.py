"""Convert scalar SFM log keys and segment types to editable Blender curves."""
from dataclasses import dataclass
from math import isfinite


@dataclass(frozen=True)
class Segment:
    interpolation: str = 'LINEAR'
    easing: str = 'AUTO'
    tangents: tuple = (0.0, 0.0)  # Derivatives with respect to segment progress.


LINEAR = Segment()
HOLD = Segment('CONSTANT')


def _float(value, fallback=0.0):
    try:
        result = float(value)
        return result if isfinite(result) else fallback
    except (ValueError, TypeError):
        return fallback


def _int(value):
    try:
        return int(value)
    except (ValueError, TypeError):
        return 0


def _get_tangents(kind, before, start, end, after):
    x0, y0 = before
    x1, y1 = start
    x2, y2 = end
    x3, y3 = after
    change = y2 - y1
    previous, following = y1 - y0, y3 - y2
    if kind in (0, 1, 7, 8, 9):
        if x1 > x0:
            previous *= (x2 - x1) / (x1 - x0)
        if x3 > x2:
            following *= (x2 - x1) / (x3 - x2)
    if kind in (0, 1, 11):
        return (previous + change) / 2, (change + following) / 2
    if kind in (7, 8, 9):
        bias = {7: 0, 8: -1, 9: 1}[kind]
        a, b = .23 * 1.77 * (1 + bias), .23 * .23 * (1 - bias)
        c, d = .23 * .23 * (1 + bias), .23 * 1.77 * (1 - bias)
        return (a * previous + b * change) / 2, (c * change + d * following) / 2
    if kind in (4, 10):
        return 0.0, 0.0
    if kind == 2:
        return change * 1.5707963267948966, 0.0
    if kind == 3:
        return 0.0, change * 1.5707963267948966
    return change, change


def _segment(outgoing, incoming, held, points, notes):
    # SFM packs incoming in the high byte and outgoing in the low byte.
    if held or outgoing == 15:
        return HOLD
    if incoming == 15:
        notes.add('right-hand holds are approximated as Blender constant holds')
        return HOLD
    if outgoing == incoming:
        if outgoing == 6:
            return LINEAR
        if outgoing in (2, 3):
            return Segment('SINE', 'EASE_OUT' if outgoing == 2 else 'EASE_IN')
    else:
        notes.add('mixed SFM tangents use a Bézier approximation')
    supported = {0, 1, 2, 3, 4, 6, 7, 8, 9, 10, 11}
    if outgoing not in supported or incoming not in supported:
        notes.add('unsupported SFM spline types use linear interpolation')
        return LINEAR
    # A cubic segment maps to Bézier exactly with time handles at 1/3 and 2/3.
    left, _ = _get_tangents(outgoing, *points)
    _, right = _get_tangents(incoming, *points)
    return Segment('BEZIER', tangents=(left, right))


def _reverse_segment(segment, notes):
    if segment == HOLD:
        notes.add('reversed SFM holds are approximated as Blender constant holds')
        return HOLD
    easing = {'EASE_IN': 'EASE_OUT', 'EASE_OUT': 'EASE_IN'}.get(segment.easing, segment.easing)
    start, end = segment.tangents
    return Segment(segment.interpolation, easing, (-end, -start))


@dataclass
class FloatTrack:
    keys: list
    segments: dict
    default: float | None = None
    limits: tuple | None = None


def read_float_log(doc, log, factor, origin, notes):
    """Keep source timestamps, including the neighboring keys of a trimmed clip."""
    info = doc.resolve(log.get('curveinfo'))
    default_curve = _int(info.get('defaultCurveType')) if info else 0
    limits = (_float(info.get('minvalue')), _float(info.get('maxvalue'), 1.0)) if info else None
    if limits and limits[0] > limits[1]:
        limits = None
    if info and info.get('useEdgeInfo') in ('1', 'true'):
        notes.add('SFM custom curve edges use Blender endpoint holds')

    keys, segments = {}, {}
    for reference in log.get('layers', ()):
        layer = doc.resolve(reference)
        if not layer:
            continue
        times = layer.get('times', ())
        values = layer.get('values', ())
        packed = layer.get('curvetypes', ())
        holds = layer.get('noninterpolatedsegments', ())
        if not values and times:
            notes.add('a compressed facial log could not be read')
            continue
        # SFM keys are sorted by source time; use source order for the tangents.
        entries = [(_float(t), _float(v), (_int(packed[i]) if i < len(packed) else 0) or default_curve,
                    i < len(holds) and holds[i] in ('1', 'true'))
                   for i, (t, v) in enumerate(zip(times, values))]
        if not entries:
            continue
        frames = [t * factor + origin for t, _, _, _ in entries]
        lo, hi = min(frames[0], frames[-1]), max(frames[0], frames[-1])
        if keys:
            notes.add('layered facial logs preserve stored keys and approximate layer transitions')
            keys = {f: v for f, v in keys.items() if not lo <= f <= hi}
        for frame, (_, value, _, _) in zip(frames, entries):
            keys[frame] = value
        for i in range(len(entries) - 1):
            if packed or info:
                points = [entries[max(0, min(j, len(entries) - 1))][:2] for j in range(i - 1, i + 3)]
                outgoing = entries[i][2] & 255
                incoming = (entries[i + 1][2] >> 8) & 255
                segment = _segment(outgoing, incoming, entries[i][3], points, notes)
            else:
                segment = HOLD if entries[i][3] else LINEAR
            left, right = frames[i:i + 2]
            if factor < 0:
                left, right = right, left
                segment = _reverse_segment(segment, notes)
            segments[left, right] = segment
    default = _float(log.get('defaultvalue')) if log.get('usedefaultvalue') in ('1', 'true') else None
    return FloatTrack(sorted(keys.items()), segments, default, limits)


def set_float_interpolation(curve, track):
    points = curve.keyframe_points
    for i, ((time, value), (next_time, next_value)) in enumerate(zip(track.keys, track.keys[1:])):
        left, right = points[i], points[i + 1]
        segment = track.segments.get((time, next_time), LINEAR)
        if segment == LINEAR:
            continue
        left.interpolation = segment.interpolation
        left.easing = segment.easing
        if segment.interpolation == 'BEZIER':
            left.handle_right_type = right.handle_left_type = 'FREE'
            width = (next_time - time) / 3
            start, end = segment.tangents
            left.handle_right = (time + width, value + start / 3)
            right.handle_left = (next_time - width, next_value - end / 3)
    if track.limits is not None:
        modifier = curve.modifiers.new('LIMITS')
        modifier.use_min_y = modifier.use_max_y = True
        modifier.min_y, modifier.max_y = track.limits
    # FCurve.update() deduplicates close keys, including distinct SFM ticks.
    points.handles_recalc()
