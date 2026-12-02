import bpy
from bpy.app.handlers import persistent
from mathutils import Vector
from mathutils.geometry import normal as polygon_normal


from .lightmap_data import decode_rgbexp32_block, pixel_digest
from .color_management import set_scene_linear_image, source_pixels_to_scene_linear
from ..bsp.displacement_normals import stitch_displacement_normals
from .lightmap_preview import build_material
from .lightmap_atlas import create_atlases, add_display_uvs, ATLAS_KIND


_TRIGGER_VISIBILITY_VERSION = 1
_NON_CAMERA_RAYS = ('visible_diffuse', 'visible_glossy', 'visible_transmission',
                    'visible_volume_scatter', 'visible_shadow')


def _is_trigger_material(name):
    if not isinstance(name, str):
        return False
    name = name.strip().replace('\\', '/').lower()
    return name.removeprefix('materials/').removesuffix('.vmt') == 'tools/toolstrigger'


def _set_trigger_visibility(obj):
    """Keep trigger faces visible to the camera but out of light transport."""
    obj.visible_camera = True
    for attribute in _NON_CAMERA_RAYS:
        setattr(obj, attribute, False)
    obj['sbsp_trigger_visibility_version'] = _TRIGGER_VISIBILITY_VERSION


@persistent
def upgrade_trigger_visibility(_unused=None):
    """Update older imported faces once, without overriding later user edits."""
    upgraded = 0
    for obj in getattr(bpy.data, 'objects', ()):
        if (obj.type != 'MESH' or not obj.is_editable or obj.get('sbsp_schema') != 1
                or 'sbsp_face_index' not in obj or obj.get('sbsp_is_displacement')
                or obj.get('sbsp_trigger_visibility_version') == _TRIGGER_VISIBILITY_VERSION
                or not _is_trigger_material(obj.get('vmt_name'))):
            continue
        _set_trigger_visibility(obj)
        upgraded += 1
    if upgraded:
        print(f'[Source BSP] Updated ray visibility on {upgraded} trigger faces')
    return upgraded


upgrade_trigger_visibility.sbsp_trigger_visibility_handler = True


def _deferred_trigger_upgrade():
    if not hasattr(bpy.data, 'objects'):
        return 0.1
    upgrade_trigger_visibility()
    return None


def register():
    for handler in tuple(bpy.app.handlers.load_post):
        if getattr(handler, 'sbsp_trigger_visibility_handler', False):
            bpy.app.handlers.load_post.remove(handler)
    bpy.app.handlers.load_post.append(upgrade_trigger_visibility)
    if hasattr(bpy.data, 'objects'):
        upgrade_trigger_visibility()
    elif not bpy.app.timers.is_registered(_deferred_trigger_upgrade):
        bpy.app.timers.register(_deferred_trigger_upgrade, first_interval=0.0)


def unregister():
    if bpy.app.timers.is_registered(_deferred_trigger_upgrade):
        bpy.app.timers.unregister(_deferred_trigger_upgrade)
    for handler in tuple(bpy.app.handlers.load_post):
        if getattr(handler, 'sbsp_trigger_visibility_handler', False):
            bpy.app.handlers.load_post.remove(handler)


def _tag(datablock, metadata):
    for key, value in metadata.items():
        datablock["sbsp_" + key] = value


def face_metadata(face, texinfos, import_context, flip_v=False):
    ti = texinfos[face["texinfo"]] if 0 <= face["texinfo"] < len(texinfos) else {}
    group = face.get("lm_group")
    metadata = dict(import_context or {})
    metadata.update({
        "schema": 1, "face_index": face["index"], "lightofs": face["lightofs"],
        "model_index": face.get("model_index", 0),
        "model_origin": face.get("origin_offset", (0, 0, 0)),
        "width": face["lm_size"][0] + 1, "height": face["lm_size"][1] + 1,
        "style_slot": 0, "style_id": group.styles[0] if group else -1,
        "style_count": len(group.styles) if group else 0,
        "role": "base", "kind": "original" if group else "occluder",
        "flip_v": bool(flip_v), "units": "rgbexp32_normalized_255",
        "is_displacement": face.get("dispinfo", -1) >= 0,
        "bump_lit": bool(group and group.block_count == 4),
        "tex_u": tuple(ti.get("texU", (1, 0, 0))[:3]),
        "tex_v": tuple(ti.get("texV", (0, 1, 0))[:3]),
        "normal": tuple(face.get("normal", (0, 0, 1))),
        "sky": bool(ti.get("flags", 0) & 0x0006),
    })
    return metadata


def prepare_lightmap_atlases(brush_faces, all_faces, dispinfos, dispverts, texinfos,
                           lighting_blob, cache, import_context, flip_v=False):
    faces = list(brush_faces)
    for disp in dispinfos:
        fi, power, start = disp['map_face'], disp['power'], disp['disp_vert_start']
        if (0 <= fi < len(all_faces) and power in (2, 3, 4)
                and len(all_faces[fi]['verts']) == 4
                and 0 <= start and start + ((1 << power) + 1)**2 <= len(dispverts)):
            faces.append(all_faces[fi])
    entries = [(face['lm_group'], face_metadata(face, texinfos, import_context, flip_v))
               for face in faces if face.get('lm_group') and len(face['verts']) >= 3]
    return create_atlases(entries, lighting_blob, cache, import_context)


def _lightmap_image(face, lighting_blob, cache, metadata, slot=0, role='base'):
    group = face['lm_group']
    key = (group.lightofs, slot, role)
    images = cache.setdefault('images', {})
    if key in images:
        return images[key]
    start, length = group.range_for(slot, role)
    image = bpy.data.images.new(
        f"LM_{group.lightofs}_{group.width}x{group.height}_{slot}_{role}",
        width=group.width, height=group.height, alpha=True, float_buffer=True,
        is_data=True)
    set_scene_linear_image(image)
    source_pixels = decode_rgbexp32_block(lighting_blob, start, group.width, group.height)
    image.pixels.foreach_set(source_pixels_to_scene_linear(source_pixels))
    image.update()
    props = dict(metadata)
    props.update(style_slot=slot, style_id=group.styles[slot], role=role,
                 block_offset=start, block_length=length)
    _tag(image, props)
    image['sbsp_pixel_digest'] = pixel_digest(source_pixels)
    image.use_fake_user = True
    image.pack()
    images[key] = image
    return image


def get_or_create_lightmap_material(face, lighting_blob, lm_cache, metadata, tex_name=''):
    if not lm_cache.get('load_lightmap_images', True):
        return None, _occluder_material(lm_cache, tex_name, trigger=_is_trigger_material(tex_name))
    atlas = lm_cache.get('images', {}).get((face['lightofs'], 0, 'base'))
    key = ((atlas.as_pointer(), tex_name, bool(metadata['bump_lit']))
           if atlas is not None and atlas.get('sbsp_kind') == ATLAS_KIND
           else (face['lightofs'], tex_name))
    materials = lm_cache.setdefault('materials', {})
    if key in materials:
        return materials[key]
    image = _lightmap_image(face, lighting_blob, lm_cache, metadata)
    mat = bpy.data.materials.new(f"{tex_name}:LM_{face['lightofs']}")
    _tag(mat, metadata)
    # Preserve all original style/RNM images. build_material creates the final
    # graph, so there is no need to construct and then discard a raw graph.
    group = face['lm_group']
    for slot in range(len(group.styles)):
        roles = ('base', 'rnm0', 'rnm1', 'rnm2') if group.block_count == 4 else ('base',)
        for role in roles:
            if (slot, role) == (0, 'base'):
                continue
            _lightmap_image(face, lighting_blob, lm_cache, metadata, slot, role)
    build_material(mat, lightmap=image, mode='MATERIAL')
    materials[key] = (image, mat)
    return image, mat


def _occluder_material(cache, tex_name='', *, trigger=False):
    materials = cache.setdefault('occluder_materials', {})
    key = None if trigger else tex_name.replace('\\', '/').lower()
    if key not in materials:
        mat = bpy.data.materials.new('Source trigger' if trigger else tex_name or 'Source unknown material')
        if tex_name and not trigger:
            mat['sbsp_vmt_name'] = tex_name
        nodes = mat.node_tree.nodes
        nodes.clear()
        diffuse = nodes.new('ShaderNodeBsdfDiffuse')
        diffuse.inputs['Color'].default_value = (0.5, 0.5, 0.5, 1)
        out = nodes.new('ShaderNodeOutputMaterial')
        mat.node_tree.links.new(diffuse.outputs[0], out.inputs['Surface'])
        materials[key] = mat
    return materials[key]


def _trigger_collection(parent):
    """Reuse our trigger collection without resetting a user's visibility choices."""
    for child in parent.children:
        if child.get('sbsp_collection_role') == 'trigger_faces':
            return child
    collection = bpy.data.collections.new('Source BSP Triggers')
    collection['sbsp_collection_role'] = 'trigger_faces'
    collection.hide_viewport = True
    collection.hide_render = True
    parent.children.link(collection)
    return collection


def create_face_objects_with_lightmaps(
    context,
    faces_out,
    texinfos,
    lighting_blob,
    lm_cache: dict,
    collection_name="TF2_Faces_Lightmapped",
    flip_lightmap_v=False,
    import_context=None,
):
    print(
        f"[INFO] Creating brush face objects from {len(faces_out)} "
        f"parsed brush faces"
    )

    scene = context.scene
    root_collection = scene.collection

    collection = bpy.data.collections.get(collection_name)
    if collection is None:
        collection = bpy.data.collections.new(collection_name)
        root_collection.children.link(collection)

    imported_count = 0
    with_lightmap_count = 0
    objects = []
    trigger_objects = []

    for face in faces_out:
        fi = face["index"]
        verts_vec = face["verts"]
        texinfo_index = face["texinfo"]
        lightofs = face["lightofs"]
        lm_min_x, lm_min_y = face["lm_mins"]
        lm_size_x, lm_size_y = face["lm_size"]
        tex_name = face.get("tex_name", "")

        lm_width = lm_size_x + 1 if lm_size_x >= 0 else 0
        lm_height = lm_size_y + 1 if lm_size_y >= 0 else 0

        has_lightmap = (
            lighting_blob
            and lightofs >= 0
            and lm_width > 0
            and lm_height > 0
        )

        metadata = face_metadata(face, texinfos, import_context, flip_lightmap_v)
        verts = [tuple(v) for v in verts_vec]
        if len(verts) < 3:
            continue

        # Source surfedge winding is typically CW vs Blender's CCW front faces.
        order = tuple(range(len(verts)))
        if polygon_normal(verts_vec).dot(Vector(metadata['normal'])) < 0:
            order = (0, *range(len(verts) - 1, 0, -1))
        faces_idx = [order]

        mesh = bpy.data.meshes.new(f"face_{fi:05d}_mesh")
        mesh.from_pydata(verts, [], faces_idx)

        uv_mat = mesh.uv_layers.new(name="material")
        uv_lm = mesh.uv_layers.new(name="lightmap_atlas")

        if 0 <= texinfo_index < len(texinfos):
            ti = texinfos[texinfo_index]
            texU = ti["texU"]
            texV = ti["texV"]
            lmU = ti["lmU"]
            lmV = ti["lmV"]
            tex_w = float(ti.get("width", 512))
            tex_h = float(ti.get("height", 512))
        else:
            texU = Vector((1, 0, 0, 0))
            texV = Vector((0, 1, 0, 0))
            lmU = Vector((1, 0, 0, 0))
            lmV = Vector((0, 1, 0, 0))
            tex_w = 512.0
            tex_h = 512.0

        poly = mesh.polygons[0]
        for li, vid in zip(
            range(poly.loop_start, poly.loop_start + poly.loop_total),
            poly.vertices,
        ):
            p = (Vector(verts[vid]) - Vector(face.get('origin_offset', (0, 0, 0)))) / face.get('units_scale', 1.0)

            u = (p.dot(texU.xyz) + texU.w) / tex_w
            v = (p.dot(texV.xyz) + texV.w) / tex_h
            uv_mat.data[li].uv = (u, -v)

            su = p.dot(lmU.xyz) + lmU.w
            sv = p.dot(lmV.xyz) + lmV.w

            u_at = (su - lm_min_x + 0.5) / float(lm_width) if lm_width > 0 else 0.0
            v_at = (sv - lm_min_y + 0.5) / float(lm_height) if lm_height > 0 else 0.0

            if flip_lightmap_v:
                uv_lm.data[li].uv = (u_at, 1.0 - v_at)
            else:
                uv_lm.data[li].uv = (u_at, v_at)

        obj = bpy.data.objects.new(f"face_{fi:05d}", mesh)
        is_trigger = _is_trigger_material(tex_name)
        (trigger_objects if is_trigger else objects).append(obj)
        _tag(obj, metadata)

        if tex_name:
            obj["vmt_name"] = tex_name
            if is_trigger:
                _set_trigger_visibility(obj)

        imported_count += 1
        if has_lightmap and face.get('lm_group'):
            with_lightmap_count += int(lm_cache.get('load_lightmap_images', True))
            _image, mat = get_or_create_lightmap_material(
                face, lighting_blob, lm_cache, metadata, tex_name=tex_name)
        else:
            mat = _occluder_material(lm_cache, tex_name, trigger=is_trigger)
        mesh.materials.append(mat)
        add_display_uvs(mesh, face, lm_cache)
        mesh.uv_layers.active = uv_lm

    # Finish datablocks before exposing them to the scene's dependency graph.
    for obj in objects:
        collection.objects.link(obj)
    if trigger_objects:
        trigger_collection = _trigger_collection(collection)
        for obj in trigger_objects:
            trigger_collection.objects.link(obj)

    print("=== BRUSH IMPORT SUMMARY ===")
    print(f"  face objects created (with lightmaps) : {imported_count}")
    print(f"  faces with lightmaps                  : {with_lightmap_count}")
    print("========================================")


def lerp_vec(a: Vector, b: Vector, t: float) -> Vector:
    return a + (b - a) * t


def create_displacement_objects(
    context,
    all_faces,
    dispinfos,
    dispverts,
    texinfos,
    lighting_blob,
    lm_cache: dict,
    flip_lightmap_v=False,
    collection_name="TF2_Displacements",
    import_context=None,
):
    print(f"[INFO] Creating displacement objects from {len(dispinfos)} dispinfos")

    if not dispinfos or not dispverts:
        print("[INFO] No displacements to create.")
        return

    scene = context.scene
    root_collection = scene.collection

    collection = bpy.data.collections.get(collection_name)
    if collection is None:
        collection = bpy.data.collections.new(collection_name)
        root_collection.children.link(collection)

    created = 0
    skipped = 0
    normal_patches = {}
    normal_objects = {}

    for disp in dispinfos:
        idx = disp["index"]
        mapFace = disp["map_face"]
        power = disp["power"]
        disp_vert_start = disp["disp_vert_start"]
        start_pos = disp["start_pos"]

        if mapFace < 0 or mapFace >= len(all_faces):
            print(f"[WARN] disp {idx}: mapFace {mapFace} out of range")
            skipped += 1
            continue

        base_face = all_faces[mapFace]
        metadata = face_metadata(base_face, texinfos, import_context, flip_lightmap_v)
        base_verts = base_face["verts"]
        texinfo_index = base_face["texinfo"]
        lightofs = base_face["lightofs"]
        lm_size_x, lm_size_y = base_face["lm_size"]
        tex_name = base_face.get("tex_name", "")

        if len(base_verts) != 4:
            print(
                f"[WARN] disp {idx}: base face has {len(base_verts)} "
                f"verts, expected 4. Skipping."
            )
            skipped += 1
            continue

        lm_width = lm_size_x + 1 if lm_size_x >= 0 else 0
        lm_height = lm_size_y + 1 if lm_size_y >= 0 else 0

        has_lightmap = (
            lighting_blob
            and lightofs >= 0
            and lm_width > 0
            and lm_height > 0
        )
        verts = base_verts
        sp = start_pos
        idx0_corner = min(
            range(4),
            key=lambda i: (verts[i] - sp).length_squared,
        )
        corners = [verts[(idx0_corner + j) % 4] for j in range(4)]
        c0, c1, c2, c3 = corners

        if power not in (2, 3, 4):
            print(f"[WARN] disp {idx}: invalid power {power}")
            skipped += 1
            continue
        side = (2 ** power) + 1

        num_verts = side * side
        if disp_vert_start < 0 or disp_vert_start + num_verts > len(dispverts):
            print(f"[WARN] disp {idx}: dispVertStart out of range")
            skipped += 1
            continue

        if 0 <= texinfo_index < len(texinfos):
            ti = texinfos[texinfo_index]
            texU = ti["texU"]
            texV = ti["texV"]
            tex_w = float(ti.get("width", 512))
            tex_h = float(ti.get("height", 512))
        else:
            texU = Vector((1, 0, 0, 0))
            texV = Vector((0, 1, 0, 0))
            tex_w = 512.0
            tex_h = 512.0

        base_positions = []
        disp_positions = []
        disp_alphas = []

        # Build grid positions and alpha per vertex
        for y in range(side):
            ty = y / (side - 1)
            edge0 = lerp_vec(c0, c1, ty)
            edge1 = lerp_vec(c3, c2, ty)
            for x in range(side):
                tx = x / (side - 1)
                base_pos = lerp_vec(edge0, edge1, tx)

                dvidx = disp_vert_start + (y * side) + x
                dv = dispverts[dvidx]
                offset = dv["vec"] * dv["dist"]
                pos = base_pos + offset

                base_positions.append(base_pos)
                disp_positions.append(pos)
                disp_alphas.append(dv["alpha"])

        vert_list = [tuple(v) for v in disp_positions]
        normal_patches[idx] = {
            'positions': vert_list, 'power': power,
            'edge_neighbors': disp.get('edge_neighbors', ((None, None),) * 4),
            'corner_neighbors': disp.get('corner_neighbors', ((),) * 4),
            'units_scale': base_face.get('units_scale', 1.0),
        }
        # Unlit displacements still contribute to neighbor normals.
        if not has_lightmap:
            print(f"[INFO] disp {idx}: no valid lightmap; retained for neighbor normals only.")
            skipped += 1
            continue

        faces_idx = []
        for y in range(side - 1):
            for x in range(side - 1):
                i0 = y * side + x
                i1 = i0 + 1
                i2 = i0 + side
                i3 = i2 + 1

                if (x + y) % 2 == 0:
                    faces_idx.append([i0, i1, i3])
                    faces_idx.append([i0, i3, i2])
                else:
                    faces_idx.append([i0, i1, i2])
                    faces_idx.append([i1, i3, i2])

        mesh = bpy.data.meshes.new(f"disp_{idx}")
        obj = bpy.data.objects.new(mesh.name, mesh)
        _tag(obj, metadata)
        obj['sbsp_displacement_index'] = idx
        obj['sbsp_displacement_power'] = power

        if tex_name:
            obj["vmt_name"] = tex_name

        mesh.from_pydata(vert_list, [], faces_idx)
        mesh.polygons.foreach_set('use_smooth', [True] * len(faces_idx))
        loop_vertices = [vi for triangle in faces_idx for vi in triangle]

        # Displacement alpha is stored on 0..255; write scalar layer plus legacy color layer.
        if disp_alphas:
            blend_attr = mesh.attributes.get("disp_blend")
            if blend_attr is None:
                blend_attr = mesh.attributes.new(
                    name="disp_blend",
                    type="FLOAT",
                    domain="CORNER",
                )

            alphas = [max(0.0, min(1.0, a / 255.0)) for a in disp_alphas]
            blend_attr.data.foreach_set('value', [alphas[vi] for vi in loop_vertices])
            color_attr = mesh.color_attributes.new(
                name="Source blend", type="FLOAT_COLOR", domain="CORNER")
            color_attr.data.foreach_set(
                'color', [channel for vi in loop_vertices for channel in (alphas[vi],) * 4])

        uv_color = mesh.uv_layers.new(name="material")
        uv_light = mesh.uv_layers.new(name="lightmap_atlas")
        color_uvs, light_uvs = [], []
        for vi, baseco in enumerate(base_positions):
            u = (baseco.dot(texU.xyz) + texU.w) / tex_w
            v = (baseco.dot(texV.xyz) + texV.w) / tex_h
            color_uvs.append((u, -v))
            ty = (vi // side) / (side - 1)
            tx = (vi % side) / (side - 1)
            u_at = (tx * lm_size_x + 0.5) / float(lm_width) if lm_width > 0 else 0.0
            v_at = (ty * lm_size_y + 0.5) / float(lm_height) if lm_height > 0 else 0.0
            light_uvs.append((u_at, 1.0 - v_at if flip_lightmap_v else v_at))
        uv_color.data.foreach_set('uv', [v for vi in loop_vertices for v in color_uvs[vi]])
        uv_light.data.foreach_set('uv', [v for vi in loop_vertices for v in light_uvs[vi]])

        _image, mat = get_or_create_lightmap_material(
            base_face, lighting_blob, lm_cache, metadata, tex_name=tex_name)
        mesh.materials.append(mat)
        add_display_uvs(mesh, base_face, lm_cache)
        mesh.uv_layers.active = uv_light
        normal_objects[idx] = obj
        created += 1

    if normal_patches:
        units_scale = next(iter(normal_patches.values()))['units_scale']
        result = stitch_displacement_normals(normal_patches, tolerance=0.1 * abs(units_scale))
        for index, obj in normal_objects.items():
            obj.data.normals_split_custom_set_from_vertices(result.normals[index])
            obj.data.update()
            obj['sbsp_normal_source'] = 'source_grid_and_bsp_neighbors'
        for warning in result.warnings:
            print('[WARN] ' + warning)
        print('[INFO] Displacement custom normals:', result.stats)

    for obj in normal_objects.values():
        collection.objects.link(obj)

    print("=== DISPLACEMENT IMPORT SUMMARY ===")
    print(f"  displacement objects created            : {created}")
    print(f"  displacement entries skipped            : {skipped}")
    print("===================================")
