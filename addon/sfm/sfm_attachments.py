"""Source MDL attachment points as bone-parented Blender empties."""
import struct

import bpy
from mathutils import Matrix


def make_attachments(raw_data, rig, collection):
    """Create bone-parented empties from MDL v44-49 mstudioattachment_t records -> {name: obj}."""
    if not rig or rig.type != 'ARMATURE':
        return {}
    data = bytes(raw_data)
    if len(data) < 248 or data[:4] != b'IDST':
        raise ValueError('Invalid Source MDL header')
    version = struct.unpack_from('<i', data, 4)[0]
    if not 44 <= version <= 49:
        raise ValueError('Unsupported Source MDL attachment version %s' % version)
    bone_count, bone_start = struct.unpack_from('<2i', data, 156)
    count, start = struct.unpack_from('<2i', data, 240)
    if (bone_count < 0 or count < 0 or bone_start < 0 or start < 0 or
            bone_start + bone_count * 216 > len(data) or start + count * 92 > len(data)):
        raise ValueError('Invalid MDL attachment or bone table')

    def cstring(pos):
        if not 0 <= pos < len(data):
            raise ValueError('Invalid MDL string offset')
        end = data.find(b'\0', pos, min(len(data), pos + 4096))
        if end < 0:
            raise ValueError('Unterminated MDL string')
        return data[pos:end].decode('utf-8', errors='replace')

    bones = []
    for i in range(bone_count):
        at = bone_start + i * 216
        bones.append(cstring(at + struct.unpack_from('<i', data, at)[0]))
    result = {}
    for i in range(count):
        at = start + i * 92
        relative_name, flags, bone_id = struct.unpack_from('<iIi', data, at)
        if not 0 <= bone_id < len(bones):
            continue
        bone_name = bones[bone_id]
        bone = rig.data.bones.get(bone_name)
        if bone is None:
            continue
        name = cstring(at + relative_name)
        values = struct.unpack_from('<12f', data, at + 12)
        local = Matrix((values[0:4], values[4:8], values[8:12], (0, 0, 0, 1)))
        obj = bpy.data.objects.new(name, None)
        collection.objects.link(obj)
        obj.empty_display_type = 'ARROWS'
        obj.empty_display_size = 2.0
        obj.parent = rig
        obj.parent_type = 'BONE'
        obj.parent_bone = bone_name
        # Blender bone-parented object space starts at the bone tail; Source
        # attachments are relative to the bone's origin at its head.
        obj.matrix_basis = Matrix.Translation((0, -bone.length, 0)) @ local
        obj['sfm_attachment'] = name
        obj['sfm_attachment_flags'] = flags
        result[name] = obj
    return result
