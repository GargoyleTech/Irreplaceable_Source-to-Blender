"""Build map geometry from validated BSP lumps and face records."""
import struct

from mathutils import Vector

from .bsp_lightmap_io import read_document, read_lump
from .displacement_normals import decode_neighbor_records
from .entity_data import entities_from_blob, vector
from ..lighting.skybox_data import sky_cameras_from_blob


LUMP_ENTITIES               = 0
LUMP_PLANES                 = 1
LUMP_TEXDATA                = 2
LUMP_VERTICES               = 3
LUMP_EDGES                  = 12
LUMP_SURFEDGES              = 13
LUMP_MODELS                 = 14
LUMP_DISPINFO               = 26
LUMP_DISP_VERTS             = 33
LUMP_TEXDATA_STRING_DATA    = 43
LUMP_TEXDATA_STRING_TABLE   = 44

UNITS_SCALE = 1.0
# Source SDK physics treats one Hammer unit as one inch.
METERS_PER_HAMMER_UNIT = 0.0254


def parse_texdata(texdata_blob):
    texdata = []
    if not texdata_blob:
        return texdata
    if len(texdata_blob) % 32 != 0:
        print(f"[WARN] texdata lump size {len(texdata_blob)} is not multiple of 32")
    count = len(texdata_blob) // 32
    for i in range(count):
        base = i * 32
        _r, _g, _b, name_id = struct.unpack_from("<fffI", texdata_blob, base)
        width, height, _vw, _vh = struct.unpack_from("<IIII", texdata_blob, base + 16)
        texdata.append({
            "name_id": name_id,
            "width": width if width > 0 else 512,
            "height": height if height > 0 else 512,
        })
    return texdata



def build_tex_string_table(string_data_blob, string_table_blob, use_alt_mode):
    if not string_data_blob:
        print("[INFO] No TEXDATA_STRING_DATA blob; material names unavailable.")
        return lambda _id: ""

    offsets = []
    if string_table_blob and not use_alt_mode:
        if len(string_table_blob) % 4 != 0:
            print(f"[WARN] TEXDATA_STRING_TABLE size {len(string_table_blob)} not multiple of 4")
        table_count = len(string_table_blob) // 4
        table_struct = struct.Struct("<I")
        for i in range(table_count):
            offset = table_struct.unpack_from(string_table_blob, i * 4)[0]
            offsets.append(offset)

    def read_c_string(offset: int) -> str:
        if offset < 0 or offset >= len(string_data_blob):
            return ""
        end = offset
        data_len = len(string_data_blob)
        while end < data_len and string_data_blob[end] != 0:
            end += 1
        try:
            return string_data_blob[offset:end].decode("ascii", errors="ignore")
        except Exception:
            return ""

    def name_for_id(name_id: int) -> str:
        if name_id < 0:
            return ""
        if use_alt_mode or not offsets:
            return read_c_string(name_id)
        if name_id >= len(offsets):
            return ""
        return read_c_string(offsets[name_id])

    return name_for_id


def parse_dispinfo_and_verts(dispinfo_data, dispverts_data):
    dispinfos = []
    dispverts = []

    if dispinfo_data:
        dispinfo_size = 176
        if len(dispinfo_data) % dispinfo_size != 0:
            raise ValueError(f'DISPINFO size is not a multiple of {dispinfo_size}')
        count = len(dispinfo_data) // dispinfo_size
        print(f"[INFO] dispinfo entries: {count}")
        for i in range(count):
            base = i * dispinfo_size
            sx, sy, sz = struct.unpack_from("<fff", dispinfo_data, base + 0)
            dispVertStart, dispTriStart, power, minTess = struct.unpack_from(
                "<iiii", dispinfo_data, base + 12
            )
            smoothingAngle = struct.unpack_from("<f", dispinfo_data, base + 28)[0]
            contents = struct.unpack_from("<i", dispinfo_data, base + 32)[0]
            mapFace = struct.unpack_from("<H", dispinfo_data, base + 36)[0]
            edge_neighbors, corner_neighbors = decode_neighbor_records(dispinfo_data, base, count)

            dispinfos.append({
                "index": i,
                "start_pos": Vector(
                    (sx * UNITS_SCALE, sy * UNITS_SCALE, sz * UNITS_SCALE)
                ),
                "disp_vert_start": dispVertStart,
                "power": power,
                "map_face": mapFace,
                "contents": contents,
                "smoothing_angle": smoothingAngle,
                "disp_tri_start": dispTriStart,
                "min_tess": minTess,
                "edge_neighbors": edge_neighbors,
                "corner_neighbors": corner_neighbors,
            })
    else:
        print("[INFO] No dispinfo data.")

    if dispverts_data:
        dv_struct = struct.Struct("<fffff")
        if len(dispverts_data) % dv_struct.size != 0:
            print(
                f"[WARN] dispverts lump size {len(dispverts_data)} "
                f"is not a multiple of {dv_struct.size}"
            )
        count = len(dispverts_data) // dv_struct.size
        print(f"[INFO] dispverts entries: {count}")
        for i in range(count):
            vx, vy, vz, dist, alpha = dv_struct.unpack_from(
                dispverts_data, i * dv_struct.size
            )
            dispverts.append({
                "vec": Vector((vx, vy, vz)),
                "dist": dist,
                "alpha": alpha,
            })
    else:
        print("[INFO] No dispverts data.")

    return dispinfos, dispverts

def parse_models(models_blob):
    """Parse 48-byte dmodel_t brush model records."""
    models = []
    if not models_blob:
        return models

    model_struct = struct.Struct("<" + "f" * 9 + "i" * 3)  # 9 floats + 3 ints = 48 bytes
    if len(models_blob) % model_struct.size != 0:
        print(f"[WARN] MODELS lump size {len(models_blob)} not multiple of {model_struct.size}")

    count = len(models_blob) // model_struct.size
    for i in range(count):
        vals = model_struct.unpack_from(models_blob, i * model_struct.size)
        mins = Vector(vals[0:3])
        maxs = Vector(vals[3:6])
        origin = Vector(vals[6:9])
        headnode = vals[9]
        firstface = vals[10]
        numfaces = vals[11]

        models.append({
            "index": i,
            "mins": mins,
            "maxs": maxs,
            "origin": origin,
            "headnode": headnode,
            "firstface": firstface,
            "numfaces": numfaces,
        })
    print(f"[INFO] Parsed {len(models)} brush models")
    return models


def parse_sky_cameras(path, units_scale=UNITS_SCALE):
    """Read sky cameras even when a map contains no lightmaps."""
    cameras = sky_cameras_from_blob(read_lump(path, LUMP_ENTITIES), units_scale)
    return [dict(camera, origin=Vector(camera['origin'])) for camera in cameras]


def parse_entity_model_origins(entities_blob):
    """Return explicit Hammer origins keyed by BSP brush model index."""
    origins = {}
    for entity in entities_from_blob(entities_blob):
        model = entity.get('model', '')
        if model.startswith('*') and model[1:].isdigit():
            origin = vector(entity, 'origin', None)
            if origin is not None:
                origins[int(model[1:])] = Vector(origin)
    return origins


def parse_faces_and_lightmaps(path, units_scale=UNITS_SCALE,
                              use_alt_texstring_mode=False, lighting_mode='AUTO',
                              document=None):
    document = document or read_document(path, lighting_mode)
    read = document.lump_bytes
    verts_data = read(LUMP_VERTICES)
    edges_data = read(LUMP_EDGES)
    surfedges_data = read(LUMP_SURFEDGES)
    if not verts_data or not edges_data or not surfedges_data or not document.faces:
        raise ValueError("Missing required geometry lumps (verts/edges/surfedges/faces)")
    planes_data = read(LUMP_PLANES)
    lighting_data = document.lighting
    dispinfo_data = read(LUMP_DISPINFO)
    dispverts_data = read(LUMP_DISP_VERTS)
    models = parse_models(read(LUMP_MODELS))
    model_origins = parse_entity_model_origins(read(LUMP_ENTITIES))
    texdata_blob = read(LUMP_TEXDATA)
    texstring_data = read(LUMP_TEXDATA_STRING_DATA)
    texstring_table = read(LUMP_TEXDATA_STRING_TABLE)
    texinfos = [
        dict(info, texdata_idx=info['texdataidx'], texU=Vector(info['texU']),
             texV=Vector(info['texV']), lmU=Vector(info['lmU']), lmV=Vector(info['lmV']))
        for info in document.texinfos
    ]
    texdata  = parse_texdata(texdata_blob)
    name_for_id = build_tex_string_table(
        texstring_data, texstring_table, use_alt_mode=use_alt_texstring_mode
    )
    
    for ti in texinfos:
        idx = ti["texdata_idx"]
        if 0 <= idx < len(texdata):
            td = texdata[idx]
            ti["width"]  = td["width"]
            ti["height"] = td["height"]
            ti["tex_name"] = name_for_id(td["name_id"])
        else:
            ti["width"]  = 512
            ti["height"] = 512
            ti["tex_name"] = ""
    

    dispinfos, dispverts = parse_dispinfo_and_verts(dispinfo_data, dispverts_data)

    vert_struct = struct.Struct("<fff")
    if len(verts_data) % vert_struct.size != 0:
        print(
            f"[WARN] vertices lump size {len(verts_data)} "
            f"is not a multiple of {vert_struct.size}"
        )
    num_verts = len(verts_data) // vert_struct.size
    print(f"[INFO] vertex count: {num_verts}")

    verts = []
    for i in range(num_verts):
        x, y, z = vert_struct.unpack_from(verts_data, i * vert_struct.size)
        verts.append(Vector((x * units_scale, y * units_scale, z * units_scale)))

    edge_struct = struct.Struct("<HH")
    if len(edges_data) % edge_struct.size != 0:
        print(
            f"[WARN] edges lump size {len(edges_data)} "
            f"is not a multiple of {edge_struct.size}"
        )
    num_edges = len(edges_data) // edge_struct.size
    print(f"[INFO] edge count: {num_edges}")
    edges = []
    for i in range(num_edges):
        v0, v1 = edge_struct.unpack_from(edges_data, i * edge_struct.size)
        edges.append((v0, v1))

    surfedge_struct = struct.Struct("<i")
    if len(surfedges_data) % surfedge_struct.size != 0:
        print(
            f"[WARN] surfedges lump size {len(surfedges_data)} "
            f"is not a multiple of {surfedge_struct.size}"
        )
    num_surfedges = len(surfedges_data) // surfedge_struct.size
    print(f"[INFO] surfedge count: {num_surfedges}")

    def get_surfedge(idx):
        if idx < 0 or idx >= num_surfedges:
            return None
        offset = idx * surfedge_struct.size
        return surfedge_struct.unpack_from(surfedges_data, offset)[0]

    num_faces = len(document.faces)

    if len(planes_data) % 20:
        raise ValueError("Invalid PLANES lump size")
    plane_normals = [Vector(struct.unpack_from('<3f', planes_data, i))
                     for i in range(0, len(planes_data), 20)]
    brush_faces = []
    all_faces = []

    face_model_index = [0] * num_faces  # default: worldspawn model 0

    for m in models:
        mi = m["index"]
        ff = m["firstface"]
        nf = m["numfaces"]
        if nf <= 0:
            continue
        start = max(ff, 0)
        end   = min(ff + nf, num_faces)
        for fi in range(start, end):
            face_model_index[fi] = mi


    for fi, face in enumerate(document.faces):
        planenum = face['planenum']
        firstedge, numedges = face['firstedge'], face['numedges']
        texinfo_index, dispinfo, lightofs = face['texinfo'], face['dispinfo'], face['lightofs']

        model_index = face_model_index[fi]
        origin_offset = model_origins.get(model_index, None)

        ok = True
        face_verts = []

        for j in range(numedges):
            surfedge_index = firstedge + j
            if surfedge_index < 0 or surfedge_index >= num_surfedges:
                ok = False
                break

            e_index = get_surfedge(surfedge_index)
            if abs(e_index) >= len(edges):
                ok = False
                break

            v0, v1 = edges[abs(e_index)]
            vtx = v1 if e_index < 0 else v0

            if vtx < 0 or vtx >= len(verts):
                ok = False
                break

            v = verts[vtx]

            if origin_offset is not None and model_index != 0:
                p = v + origin_offset
            else:
                p = v

            face_verts.append(p)

        if 0 <= texinfo_index < len(texinfos):
            tex_name = texinfos[texinfo_index].get("tex_name", "")
        else:
            tex_name = ""

        if not 0 <= planenum < len(plane_normals):
            raise ValueError(f"Face {fi} has invalid plane index {planenum}")
        # VBSP writes the already-oriented plane index; do not flip by side again.
        normal = plane_normals[planenum]
        record = dict(face)
        record.update({
            "index": fi,
            "verts": face_verts if (ok and len(face_verts) >= 3) else [],
            "tex_name": tex_name,
            "model_index": model_index,
            "normal": tuple(normal),
            "origin_offset": tuple(origin_offset) if origin_offset is not None else (0, 0, 0),
            "units_scale": units_scale,
            "lm_group": document.layout.get(lightofs),
        })
        group = record["lm_group"]
        record["lm_block_count"] = group.block_count if group else 0
        record["lm_extra_ofs"] = [group.range_for(0, role)[0]
                                  for role in ('rnm0', 'rnm1', 'rnm2')] if group and group.block_count == 4 else []
        all_faces.append(record)
        if ok and dispinfo == -1 and len(face_verts) >= 3:
            brush_faces.append(record)

    print(f"[Source BSP] Parsed {num_faces} faces, {len(brush_faces)} valid brush faces, "
          f"and {len(dispinfos)} displacement records")
    return brush_faces, texinfos, lighting_data, all_faces, dispinfos, dispverts
