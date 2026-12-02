"""Binary MDL/VVD/VTX studio geometry reader (v44-49)."""
from dataclasses import dataclass
import struct


@dataclass(frozen=True)
class Vertex:
    position: tuple
    normal: tuple
    uv: tuple
    weights: tuple


@dataclass(frozen=True)
class Bone:
    name: str
    parent: int
    position: tuple
    quaternion: tuple  # x, y, z, w


@dataclass(frozen=True)
class Model:
    body_index: int
    model_index: int
    name: str
    vertices: tuple
    faces: tuple
    face_materials: tuple
    material_ids: tuple
    face_groups: tuple = ()  # Global VTX strip-group indices, including all LODs.
    source_vertices: tuple = ()  # Original model-local indices, including VTX duplicates.


@dataclass(frozen=True)
class ParsedModel:
    checksum: int
    flags: int
    materials: tuple
    material_paths: tuple
    skins: tuple
    models: tuple
    topology: tuple
    body_model_counts: tuple
    bones: tuple
    body_bases: tuple = ()
    illumination_position: tuple = (0.0, 0.0, 0.0)


class _Reader:
    def __init__(self, data, label):
        self.data = data
        self.label = label

    def unpack(self, fmt, offset):
        size = struct.calcsize(fmt)
        self.range(offset, 1, size)
        return struct.unpack_from(fmt, self.data, offset)

    def range(self, offset, count, stride):
        if offset < 0 or count < 0 or stride < 0 or offset + count * stride > len(self.data):
            raise ValueError(f'{self.label} record outside file bounds')
        return offset

    def string(self, offset):
        self.range(offset, 1, 1)
        end = self.data.find(b'\0', offset)
        if end < 0:
            raise ValueError(f'Unterminated {self.label} string')
        return self.data[offset:end].decode('utf-8', 'replace')

    def table(self, offset, count, stride):
        self.range(offset, count, stride)
        return (offset + i * stride for i in range(count))


def parse_model(mdl, vvd, vtx, *, lod=0):
    """Parse MDL/VVD/VTX, trying extended then standard VTX strip layout for v49."""
    if len(mdl) >= 8 and struct.unpack_from('<i', mdl, 4)[0] == 49:
        try:
            return _parse_model(mdl, vvd, vtx, extended=True, target_lod=lod)
        except ValueError as extended_error:
            try:
                return _parse_model(mdl, vvd, vtx, extended=False, target_lod=lod)
            except ValueError:
                raise extended_error
    return _parse_model(mdl, vvd, vtx, extended=False, target_lod=lod)


def _parse_model(mdl, vvd, vtx, extended, target_lod=0):
    """Extract bind-pose LOD geometry in VTX strip-group vertex order for direct VHV binding."""
    if not isinstance(target_lod, int) or not 0 <= target_lod < 8:
        raise ValueError('Invalid requested model LOD')
    m, d, x = _Reader(mdl, 'MDL'), _Reader(vvd, 'VVD'), _Reader(vtx, 'VTX')
    m.range(0, 1, 240)
    magic, version, checksum = m.unpack('<4sii', 0)
    if magic != b'IDST' or not 44 <= version <= 49:
        raise ValueError(f'Unsupported MDL signature/version {magic!r}/{version}')
    vmagic, vversion, vcheck, num_lods = d.unpack('<4siii', 0)
    if vmagic != b'IDSV' or vversion != 4:
        raise ValueError(f'Unsupported VVD signature/version {vmagic!r}/{vversion}')
    xversion, = x.unpack('<i', 0)
    xcheck, xlods, _, xbodycount, xbodyoffset = x.unpack('<5i', 16)
    if xversion != 7:
        raise ValueError(f'Unsupported VTX version {xversion}')
    if checksum != vcheck or checksum != xcheck:
        raise ValueError('MDL, VVD and VTX checksums differ')
    if not 1 <= num_lods <= 8 or not 1 <= xlods <= 8:
        raise ValueError('Invalid LOD count')
    lod_counts = d.unpack('<8i', 16)
    nfix, fix_start, vertex_start, _ = d.unpack('<4i', 48)
    d.range(vertex_start, lod_counts[0], 48)
    vertex_map = []
    if nfix:
        for fix in d.table(fix_start, nfix, 12):
            lod, start, count = d.unpack('<3i', fix)
            if not 0 <= lod < num_lods or start < 0 or count < 0 or start + count > lod_counts[0]:
                raise ValueError('Invalid VVD vertex fixup')
            vertex_map.extend(range(start, start + count))
        if len(vertex_map) != lod_counts[0]:
            raise ValueError('VVD fixup vertex count mismatch')
    else:
        vertex_map = list(range(lod_counts[0]))

    def vertex(index):
        if not 0 <= index < len(vertex_map):
            raise ValueError('VTX vertex references missing VVD vertex')
        off = vertex_start + vertex_map[index] * 48
        vals = d.unpack('<3f4B8f', off)
        count = vals[6]
        if count > 3:
            raise ValueError('Invalid VVD bone count')
        return Vertex(vals[7:10], vals[10:13], vals[13:15],
                      tuple((vals[3+i], vals[i]) for i in range(count)))

    bone_count, bone_offset = m.unpack('<2i', 156)
    bones = []
    for off in m.table(bone_offset, bone_count, 216):
        name, parent = m.unpack('<2i', off)
        posquat = m.unpack('<7f', off + 32)
        if parent < -1 or parent >= bone_count:
            raise ValueError('Invalid MDL bone parent')
        bones.append(Bone(m.string(off + name), parent, posquat[:3], posquat[3:]))

    tex_count, tex_offset, path_count, path_offset, skin_refs, skin_count, skin_offset, body_count, body_offset = m.unpack('<9i', 204)
    if skin_refs < 0 or skin_count < 0:
        raise ValueError('Invalid MDL skin table size')
    materials = tuple(m.string(off + m.unpack('<i', off)[0]) for off in m.table(tex_offset, tex_count, 64))
    paths = tuple(m.string(m.unpack('<i', off)[0]) for off in m.table(path_offset, path_count, 4))
    m.range(skin_offset, skin_refs * skin_count, 2)
    skins = tuple(m.unpack('<' + 'H' * skin_refs, skin_offset + i * skin_refs * 2) for i in range(skin_count))
    if xbodycount != body_count:
        raise ValueError('MDL and VTX bodypart counts differ')
    x.range(xbodyoffset, xbodycount, 8)
    models, topology, body_model_counts, body_bases = [], [], [], []
    for body_index, bo in enumerate(m.table(body_offset, body_count, 16)):
        _, nmodels, body_base, model_offset = m.unpack('<4i', bo)
        xbo = xbodyoffset + body_index * 8
        xnmodels, xmodel_offset = x.unpack('<2i', xbo)
        if nmodels != xnmodels:
            raise ValueError('MDL and VTX model counts differ')
        body_model_counts.append(nmodels)
        body_bases.append(body_base)
        x.range(xbo + xmodel_offset, xnmodels, 8)
        for model_index, mo in enumerate(m.table(bo + model_offset, nmodels, 148)):
            name = m.data[mo:mo + 64].split(b'\0', 1)[0].decode('utf-8', 'replace')
            nmeshes, mesh_offset, nverts, model_vertex_offset = m.unpack('<4i', mo + 72)
            if model_vertex_offset < 0 or model_vertex_offset % 48:
                raise ValueError('Invalid MDL vertex offset')
            xmo = xbo + xmodel_offset + model_index * 8
            nlods, lod_offset = x.unpack('<2i', xmo)
            if nlods < 1 or nlods > xlods:
                raise ValueError('Invalid VTX model LOD count')
            x.range(xmo + lod_offset, nlods, 12)
            m.range(mo + mesh_offset, nmeshes, 116)
            vertices, faces, face_materials, face_groups, group_topology, used_materials = [], [], [], [], [], set()
            source_vertices = []
            for lod in range(nlods):
                lo = xmo + lod_offset + lod * 12
                xnmeshes, xmesh_offset = x.unpack('<2i', lo)
                if xnmeshes != nmeshes:
                    raise ValueError('MDL and VTX mesh counts differ')
                x.range(lo + xmesh_offset, xnmeshes, 9)
                for mesh_index in range(nmeshes):
                    me = mo + mesh_offset + mesh_index * 116
                    material, _, mesh_nverts, mesh_vert_offset = m.unpack('<4i', me)
                    xm = lo + xmesh_offset + mesh_index * 9
                    ngroups, group_offset = x.unpack('<2i', xm)
                    # Some version 49 models add two topology integers to each
                    # optimized strip-group and strip record.
                    for group in x.table(xm + group_offset, ngroups, 33 if extended else 25):
                        nv, vo, ni, io, ns, so = x.unpack('<6i', group)
                        x.range(group + vo, nv, 9)
                        x.range(group + io, ni, 2)
                        strip_stride = 35 if extended else 27
                        x.range(group + so, ns, strip_stride)
                        group_topology.append((lod, nv))
                        if lod != target_lod:
                            continue
                        used_materials.add(material)
                        base = len(vertices)
                        for vi in range(nv):
                            orig, = x.unpack('<H', group + vo + vi * 9 + 4)
                            if orig >= mesh_nverts or mesh_vert_offset + orig >= nverts:
                                raise ValueError('VTX vertex outside MDL mesh')
                            vertices.append(vertex(model_vertex_offset // 48 + mesh_vert_offset + orig))
                            source_vertices.append(mesh_vert_offset + orig)
                        indices = x.unpack('<' + 'H' * ni, group + io)
                        for strip in x.table(group + so, ns, strip_stride):
                            nindices, first, _, _, _, flags = x.unpack('<4ihB', strip)
                            if nindices < 0 or first < 0 or first + nindices > ni:
                                raise ValueError('VTX strip outside index buffer')
                            seq = indices[first:first + nindices]
                            if any(i >= nv for i in seq):
                                raise ValueError('VTX index outside strip group')
                            if flags & 1:
                                if len(seq) % 3:
                                    raise ValueError('Invalid VTX triangle list')
                                tris = (seq[i:i + 3] for i in range(0, len(seq), 3))
                            elif flags & 2:
                                tris = ((seq[i + 1], seq[i], seq[i + 2]) if i & 1 else
                                        (seq[i], seq[i + 1], seq[i + 2]) for i in range(len(seq) - 2))
                            else:
                                raise ValueError('Unsupported VTX strip primitive')
                            for tri in tris:
                                if len(set(tri)) == 3:
                                    # Source VTX triangles use the opposite winding to Blender.
                                    faces.append(tuple(base + i for i in reversed(tri)))
                                    face_materials.append(material)
                                    face_groups.append(len(topology) + len(group_topology) - 1)
            if any(lod == 0 and count for lod, count in group_topology):
                owner = len(models)
                topology.extend((owner, lod, count) for lod, count in group_topology)
                models.append(Model(body_index, model_index, name, tuple(vertices), tuple(faces),
                                    tuple(face_materials), tuple(sorted(used_materials)), tuple(face_groups),
                                    tuple(source_vertices)))
    return ParsedModel(checksum, m.unpack('<I', 152)[0], materials, paths, skins, tuple(models), tuple(topology),
                       tuple(body_model_counts), tuple(bones), tuple(body_bases), m.unpack('<3f', 92))
