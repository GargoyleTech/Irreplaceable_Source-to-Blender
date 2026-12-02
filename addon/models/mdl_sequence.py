"""Simple MDL animation sequence loader for prop DefaultAnim playback."""
import math
import struct

from mathutils import Euler, Quaternion, Vector


class SequenceNotFound(ValueError):
    pass


def _read(data, fmt, offset):
    if offset < 0:
        raise ValueError('Negative MDL offset')
    try:
        return struct.unpack_from('<' + fmt, data, offset)
    except struct.error as error:
        raise ValueError('Truncated MDL animation data') from error


def _string(data, offset):
    if offset < 0 or offset >= len(data):
        raise ValueError('Invalid MDL string offset')
    end = data.find(b'\0', offset)
    if end < 0:
        raise ValueError('Unterminated MDL string')
    return data[offset:end].decode('utf-8', 'replace')


def _sample(data, ptr, frame):
    if not ptr:
        return 0
    while True:
        valid, total = _read(data, 'BB', ptr)
        if not total or valid > total:
            raise ValueError('Invalid MDL animation run')
        if frame < total:
            if not valid:
                return 0
            return _read(data, 'h', ptr + 2 + 2 * min(frame, valid - 1))[0]
        frame -= total
        ptr += 2 + 2 * valid


def _value_vector(data, ptr, frame, base, scale):
    offsets = _read(data, '3h', ptr)
    return tuple(base[i] + scale[i] * _sample(data, ptr + offset if offset > 0 else 0, frame)
                 for i, offset in enumerate(offsets))


def _quat48(data, ptr):
    a, b, c = _read(data, '3H', ptr)
    x, y, z = (a - 32768) / 32768, (b - 32768) / 32768, ((c & 32767) - 16384) / 16384
    w = math.sqrt(max(0, 1 - x*x - y*y - z*z)) * (-1 if c & 32768 else 1)
    return Quaternion((w, x, y, z))


def _quat64(data, ptr):
    a, b = _read(data, '2I', ptr)
    x = ((a & 0x1fffff) - 1048576) / 1048576.5
    y = ((((b & 1023) << 11) | (a >> 21)) - 1048576) / 1048576.5
    z = (((b >> 10) & 0x1fffff) - 1048576) / 1048576.5
    w = math.sqrt(max(0, 1 - x*x - y*y - z*z)) * (-1 if b & 0x80000000 else 1)
    return Quaternion((w, x, y, z))


def _sequence(data, name):
    n_anim, anim_offset, n_seq, seq_offset = _read(data, '4i', 180)
    if min(n_anim, n_seq) < 0 or n_anim > 65536 or n_seq > 65536:
        raise ValueError('Invalid MDL sequence table')
    for i in range(n_seq):
        seq = seq_offset + i * 212
        label_offset = _read(data, 'i', seq + 4)[0]
        if _string(data, seq + label_offset).casefold() != name.casefold():
            continue
        flags = _read(data, 'i', seq + 12)[0]
        blends, indices = _read(data, '2i', seq + 56)
        layers = _read(data, 'i', seq + 148)[0]
        # Source uses zero-blend override placeholders for sequences defined by
        # included animation models; continue searching those models instead.
        if not blends and flags & 0x800:
            continue
        if blends != 1 or layers:
            raise ValueError('Blended or layered sequence is not supported')
        anim = _read(data, 'h', seq + indices)[0]
        if not 0 <= anim < n_anim:
            raise ValueError('Sequence references an included animation model')
        desc = anim_offset + anim * 100
        fps = _read(data, 'f', desc + 8)[0]
        anim_flags, frames = _read(data, '2i', desc + 12)
        block, index = _read(data, '2i', desc + 52)
        section, section_frames = _read(data, '2i', desc + 80)
        if flags & 4 or anim_flags & (4 | 0x40):
            raise ValueError('Delta or frame-encoded animation is not supported')
        if frames < 1 or frames > 2000 or not math.isfinite(fps) or fps <= 0:
            raise ValueError('Invalid or oversized animation')
        return desc, fps, frames, bool(flags & 1), block, index, section, section_frames
    raise SequenceNotFound(f'Sequence {name!r} was not found in model')


def _bones(data):
    count, offset = _read(data, '2i', 156)
    if not 0 <= count <= 4096:
        raise ValueError('Invalid bone count')
    result = []
    for i in range(count):
        ptr = offset + i * 216
        nameoff, parent = _read(data, '2i', ptr)
        if parent < -1 or parent >= count:
            raise ValueError('Invalid animation bone parent')
        pos = _read(data, '3f', ptr + 32)
        x, y, z, w = _read(data, '4f', ptr + 44)
        rot, pos_scale, rot_scale = (_read(data, '3f', ptr + off) for off in (60, 72, 84))
        result.append((_string(data, ptr + nameoff), parent, pos, Quaternion((w, x, y, z)), rot, pos_scale, rot_scale))
    return result


def _pose(data, bones, seq, frame):
    desc, _, frames, _, block, index, section, section_frames = seq
    if section and section_frames:
        if frames > section_frames and frame == frames - 1:
            group, frame = frames // section_frames + 1, 0
        else:
            group, frame = divmod(frame, section_frames)
        block, index = _read(data, '2i', desc + section + group * 8)
    if block:
        raise ValueError('External ANI animation blocks are not supported')
    values = [(Vector(b[2]), b[3].copy()) for b in bones]
    if not index:
        return values
    ptr = desc + index
    seen = set()
    while True:
        if ptr in seen:
            raise ValueError('Cyclic MDL animation records')
        seen.add(ptr)
        bone, flags, next_offset = _read(data, 'BBh', ptr)
        if bone == 255:
            break
        if bone >= len(bones) or flags & (0x10 | 0xc0):
            raise ValueError('Unsupported bone animation flags')
        _, _, basepos, basequat, baserot, posscale, rotscale = bones[bone]
        data_ptr = ptr + 4
        if flags & 2:
            quat = _quat48(data, data_ptr)
            data_ptr += 6
        elif flags & 0x20:
            quat = _quat64(data, data_ptr)
            data_ptr += 8
        elif flags & 8:
            angles = _value_vector(data, data_ptr, frame, baserot, rotscale)
            quat = Euler(angles, 'XYZ').to_quaternion()
            data_ptr += 6
        else:
            quat = basequat.copy()
        if flags & 1:
            raw_pos = ptr + 4 + (6 if flags & 2 else 0) + (8 if flags & 0x20 else 0)
            pos = Vector(_read(data, '3e', raw_pos))
        elif flags & 4:
            pos_ptr = ptr + 4 + (6 if flags & 8 else 0)
            pos = Vector(_value_vector(data, pos_ptr, frame, basepos, posscale))
        else:
            pos = Vector(basepos)
        values[bone] = (pos, quat)
        if not next_offset:
            break
        if next_offset < 4:
            raise ValueError('Invalid MDL animation record offset')
        ptr += next_offset
    return values


def _included_models(data):
    count, offset = _read(data, '2i', 336)
    if not 0 <= count <= 1024:
        raise ValueError('Invalid included model table')
    for i in range(count):
        ptr = offset + i * 8
        name_offset = _read(data, 'i', ptr + 4)[0]
        yield _string(data, ptr + name_offset)


def _resolve_sequence(data, name, find_asset):
    pending = [data]
    visited = set()
    error = None
    while pending:
        data = pending.pop(0)
        try:
            seq = _sequence(data, name)
            break
        except SequenceNotFound as exc:
            error = exc
        if find_asset:
            for path in _included_models(data):
                key = path.casefold()
                if key in visited:
                    continue
                visited.add(key)
                asset = find_asset(path)
                if asset:
                    pending.append(asset.data)
    else:
        raise error or ValueError(f'Sequence {name!r} was not found')
    return data, seq, _bones(data)


def _targets(rig, bones):
    targets = []
    for index, bone in enumerate(bones):
        pose = rig.pose.bones.get(bone[0])
        if pose is None:
            continue
        parent_name = bones[bone[1]][0] if bone[1] >= 0 else None
        if (pose.parent.name if pose.parent else None) != parent_name:
            raise ValueError('Included animation has a different bone hierarchy')
        rest = pose.bone.matrix_local.copy()
        if pose.bone.parent:
            rest = pose.bone.parent.matrix_local.inverted() @ rest
        reference = bone[3].to_matrix().to_4x4()
        reference.translation = bone[2]
        if max(abs(reference[row][col] - rest[row][col])
               for row in range(4) for col in range(4)) > .01:
            raise ValueError('Included animation has a different reference pose')
        targets.append((index, pose, rest.inverted()))
    if not targets:
        raise ValueError('Animation skeleton does not match the imported model')
    return targets


def _basis(inverse_rest, value):
    position, rotation = value
    local = rotation.to_matrix().to_4x4()
    local.translation = position
    return inverse_rest @ local


def apply_default_sequence(rig, data, name, scene=None, find_asset=None):
    """Apply frame zero of a supported local sequence to a prop armature."""
    data, seq, bones = _resolve_sequence(data, name, find_asset)
    targets = _targets(rig, bones)
    values = _pose(data, bones, seq, 0)
    for index, pose, inv_rest in targets:
        pose.matrix_basis = _basis(inv_rest, values[index])
    rig['sbsp_default_sequence'] = name


def animate_default_sequence(rig, data, name, scene, find_asset=None):
    """Create an action for a supported sequence, looping or holding at its end."""
    import bpy

    data, seq, bones = _resolve_sequence(data, name, find_asset)
    targets = _targets(rig, bones)
    _, fps, count, looping, *_ = seq
    if count < 2:
        return False
    if count * len(targets) > 120000:
        raise ValueError('Animation exceeds the playback import limit')
    samples = [[] for _ in targets]
    for frame in range(count):
        values = _pose(data, bones, seq, frame)
        for target, (index, pose, inv_rest) in enumerate(targets):
            matrix = _basis(inv_rest, values[index])
            pos, quat, _ = matrix.decompose()
            if samples[target] and samples[target][-1][1].dot(quat) < 0:
                quat.negate()
            samples[target].append((pos, quat))
    # Leave constant channels as their initialized pose instead of creating
    # redundant curves for every bone in a large character rig.
    animated = []
    for target, points in zip(targets, samples):
        first_pos, first_quat = points[0]
        if any((pos - first_pos).length > 1e-6 or
               abs(first_quat.dot(quat)) < 0.9999999 for pos, quat in points[1:]):
            animated.append((target, points))
    if not animated:
        return False
    fps_scene = scene.render.fps / scene.render.fps_base
    times = [scene.frame_start + frame * fps_scene / fps for frame in range(count)]
    previous_action = rig.animation_data.action if rig.animation_data else None
    action = bpy.data.actions.new('Source ' + name)
    try:
        rig.animation_data_create()
        rig.animation_data.action = action
        for (_, pose, _), points in animated:
            pose.rotation_mode = 'QUATERNION'
            for prop, size, component in (('location', 3, 0), ('rotation_quaternion', 4, 1)):
                path = pose.path_from_id(prop)
                for axis in range(size):
                    curve = action.fcurve_ensure_for_datablock(rig, path, index=axis, group_name=pose.name)
                    curve.keyframe_points.add(count)
                    coords = [item for time, point in zip(times, points) for item in (time, point[component][axis])]
                    curve.keyframe_points.foreach_set('co', coords)
                    for key in curve.keyframe_points:
                        key.interpolation = 'LINEAR'
                    curve.update()
                    if looping:
                        curve.modifiers.new('CYCLES')
    except Exception:
        rig.animation_data.action = previous_action
        bpy.data.actions.remove(action)
        raise
    return True
