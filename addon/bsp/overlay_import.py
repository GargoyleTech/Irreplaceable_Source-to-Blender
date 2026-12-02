"""Build clipped, textured Source overlays on imported BSP surfaces."""
import math

import bpy
from mathutils import Vector
from mathutils.bvhtree import BVHTree

from .overlay_data import Overlay, overlay_basis, parse_overlays, project_polygon
from ..lighting.skybox_assets import MaterialAssets
from ..assets.vtf_texture import TextureLoader
from ..assets.texture_import import _load_texture
from ..lightmaps.lightmap_preview import build_material, original_for_object, original_image_index
from ..materials.prop_material import build_prop_material


def _entity_origin(value):
    try:
        values = tuple(float(x) for x in value.split())
        return values if len(values) == 3 and all(math.isfinite(x) for x in values) else None
    except (AttributeError, ValueError):
        return None


def _nearest_decal_face(origin, faces, scale):
    """Find a nearby compiled brush face for an infodecal's origin."""
    point = Vector(origin) * scale
    best = None
    for face in faces:
        verts = face.get('verts', ())
        if len(verts) < 3 or face.get('dispinfo', -1) >= 0 or face.get('flags', 0) & (0x6 | 0x80):
            continue
        if any(point[i] < min(v[i] for v in verts) - 8 * scale or
               point[i] > max(v[i] for v in verts) + 8 * scale for i in range(3)):
            continue
        normal = Vector(face.get('normal', (0, 0, 0)))
        if normal.length_squared < 1e-12:
            continue
        normal.normalize()
        distance = (point - verts[0]).dot(normal)
        if abs(distance) > 8 * scale:
            continue
        projected = point - normal * distance
        sides = [(verts[(i + 1) % len(verts)] - v).cross(projected - v).dot(normal)
                 for i, v in enumerate(verts)]
        if min(sides) < -0.01 and max(sides) > 0.01:
            continue
        candidate = (abs(distance), face['index'], normal)
        if best is None or candidate[0] < best[0]:
            best = candidate
    return best


def _decal_overlay(index, entity, face_index, normal, width, height):
    # Align vertical markings with world up, and horizontal markings with X.
    n = Vector(normal).normalized()
    u = Vector((1, 0, 0)) if abs(n.z) > 0.99 else Vector((0, 0, 1)).cross(n).normalized()
    return Overlay(index, index, -1, (face_index,), 0, (0, 1), (1, 0),
                   ((-width/2, -height/2, u.x), (-width/2, height/2, u.y),
                    (width/2, height/2, u.z), (width/2, -height/2, 0)),
                   _entity_origin(entity.get('origin', '')), tuple(n))


def _decal_bvh(targets, faces):
    """Index actual brush and displacement geometry once for static decals."""
    vertices, polygons, owners = [], [], []
    for face_index, target in targets.items():
        if not isinstance(face_index, int) or not 0 <= face_index < len(faces):
            continue
        face = faces[face_index]
        if face.get('flags', 0) & (0x6 | 0x80) or target.get('vmt_name', '').casefold().startswith('tools/'):
            continue
        start = len(vertices)
        vertices.extend(tuple(target.matrix_world @ vertex.co) for vertex in target.data.vertices)
        for polygon in target.data.polygons:
            if len(polygon.vertices) >= 3:
                polygons.append(tuple(start + index for index in polygon.vertices))
                owners.append(face_index)
    return (BVHTree.FromPolygons(vertices, polygons, all_triangles=False), owners) if polygons else (None, owners)


def _polygon_data(target, polygon):
    mesh = target.data
    atlas = mesh.uv_layers.get('lightmap_atlas')
    display = mesh.uv_layers.get('lightmap_display')
    for loop_index in polygon.loop_indices:
        loop = mesh.loops[loop_index]
        position = target.matrix_world @ mesh.vertices[loop.vertex_index].co
        a = atlas.data[loop_index].uv if atlas else (0, 0)
        d = display.data[loop_index].uv if display else a
        yield tuple(position), (a[0], a[1], d[0], d[1])


def _build_surface(target, overlay, name, collection, material, import_context, scale):
    vertices, polygons, uvs, lm_uvs, display_uvs = [], [], [], [], []
    _, _, basis_normal = overlay_basis(overlay)
    direction = Vector(basis_normal)
    for polygon in target.data.polygons:
        source = list(_polygon_data(target, polygon))
        for piece in project_polygon(overlay, source, scale):
            if len(piece) < 3:
                continue
            a, b, c = (Vector(piece[i][0]) for i in range(3))
            if (b - a).cross(c - a).dot(direction) < 0:
                piece.reverse()
            start = len(vertices)
            offset = direction * (0.05 + 0.01 * overlay.order) * scale
            for position, uv, payload in piece:
                vertices.append(tuple(Vector(position) + offset))
                uvs.extend(uv)
                lm_uvs.extend(payload[:2])
                display_uvs.extend(payload[2:4])
            polygons.append(tuple(range(start, len(vertices))))
    if not polygons:
        return None
    mesh = bpy.data.meshes.new(name + '_mesh')
    mesh.from_pydata(vertices, [], polygons)
    mesh.update()
    mesh.uv_layers.new(name='material').data.foreach_set('uv', uvs)
    mesh.uv_layers.new(name='lightmap_atlas').data.foreach_set('uv', lm_uvs)
    mesh.uv_layers.new(name='lightmap_display').data.foreach_set('uv', display_uvs)
    for name_attr in ('sbsp_lightmap_min', 'sbsp_lightmap_max'):
        source_attr = target.data.attributes.get(name_attr)
        if source_attr and len(source_attr.data):
            attr = mesh.attributes.new(name_attr, 'FLOAT_VECTOR', 'FACE')
            value = tuple(source_attr.data[0].vector)
            attr.data.foreach_set('vector', list(value) * len(mesh.polygons))
    mesh.materials.append(material)
    obj = bpy.data.objects.new(name, mesh)
    collection.objects.link(obj)
    obj.parent = target
    obj.matrix_parent_inverse = target.matrix_world.inverted_safe()
    obj.visible_shadow = False
    for key, value in import_context.items():
        obj['sbsp_' + key] = value
    obj['sbsp_overlay'] = True
    obj['sbsp_overlay_id'] = overlay.overlay_id
    obj['sbsp_overlay_order'] = overlay.order
    obj['sbsp_overlay_target_face'] = target.get('sbsp_face_index', -1)
    obj['sbsp_overlay_water'] = overlay.water
    obj['vmt_name'] = material.get('sbsp_vmt_name', '')
    return obj


def import_overlays(context, document, faces, texinfos, import_context, game_directory,
                    *, load_textures=True, mount=None, units_scale=1.0):
    """Import compiled overlays and static infodecal entities as clipped meshes."""
    from .entity_data import entities_from_blob
    overlays = parse_overlays(document.lump_bytes(45))
    overlays += parse_overlays(document.lump_bytes(50), water=True)
    entities = entities_from_blob(document.lump_bytes(0))
    static_decals = [(index, entity) for index, entity in enumerate(entities)
                     if entity.get('classname', '').casefold() == 'infodecal' and not entity.get('targetname')]
    if not overlays and not static_decals:
        return {'overlays': 0, 'decals': 0, 'warnings': []}
    targets = {obj.get('sbsp_face_index'): obj for obj in context.scene.objects
               if obj.type == 'MESH' and obj.get('sbsp_schema') == 1
               and obj.get('sbsp_import_id') == import_context['import_id']
               and 'sbsp_face_index' in obj}
    assets = MaterialAssets(document, game_directory, mount=mount)
    loader = TextureLoader() if load_textures else None
    texture_cache, material_cache, warnings = {}, {}, []
    index = original_image_index()
    collection = bpy.data.collections.new('Source Decals ' + import_context['import_id'][:8])
    context.scene.collection.children.link(collection)

    def material(name, target):
        original = original_for_object(target, index)
        key = (name.casefold(), target.get('sbsp_lightofs', -1))
        if key in material_cache:
            return material_cache[key]
        mat = bpy.data.materials.new('Source decal ' + name)
        mat['sbsp_vmt_name'] = name
        if loader is None:
            material_cache[key] = mat
            return mat
        try:
            shader, values = assets.material(name)
            values = dict(values)
            base_ref = values.get('$basetexture')
            base = _load_texture(assets, loader, base_ref, 'base', texture_cache) if base_ref else None
            normal_ref = values.get('$bumpmap')
            normal = _load_texture(assets, loader, normal_ref, 'normal', texture_cache) if normal_ref else None
            # Decal materials use their texture alpha even when no explicit
            # translucent flag is present in the VMT.
            if values.get('$decal') and '$alphatest' not in values and '$translucent' not in values:
                values['$translucent'] = '1'
            if shader in ('unlitgeneric', 'unlittwotexture', 'modulate'):
                build_prop_material(mat, base, normal, shader=shader, parameters=values)
            else:
                build_material(mat, base, normal, original,
                               'ORIGINAL' if context.scene.sbsp_lighting_preview == 'GAME' else 'MATERIAL',
                               parameters=values)
            mat['sbsp_vmt_shader'] = shader
        except (ValueError, OSError, RuntimeError, KeyError, TypeError, AttributeError) as error:
            warnings.append(f'{name}: {error}')
        material_cache[key] = mat
        return mat

    created = 0
    try:
        for overlay in overlays:
            if not 0 <= overlay.texinfo < len(texinfos):
                warnings.append(f'Overlay {overlay.overlay_id}: invalid material index')
                continue
            name = texinfos[overlay.texinfo].get('tex_name', '')
            if not name:
                warnings.append(f'Overlay {overlay.overlay_id}: missing material name')
                continue
            try:
                for face_index in dict.fromkeys(overlay.faces):
                    target = targets.get(face_index)
                    if target is None:
                        continue
                    mat = material(name, target)
                    obj = _build_surface(target, overlay, f'overlay_{overlay.overlay_id:05d}_{face_index}',
                                         collection, mat, import_context, units_scale)
                    created += obj is not None
            except (ValueError, IndexError, TypeError) as error:
                warnings.append(f'Overlay {overlay.overlay_id}: {error}')

        decal_count = 0
        decal_tree, decal_faces = _decal_bvh(targets, faces) if static_decals else (None, ())
        for entity_index, entity in static_decals:
            name = entity.get('texture', '')
            origin = _entity_origin(entity.get('origin', ''))
            if not name or origin is None:
                continue
            nearest = decal_tree.find_nearest(Vector(origin) * units_scale, 8 * units_scale) if decal_tree else None
            if nearest is None or nearest[2] is None:
                warnings.append(f'Decal {entity_index}: no nearby surface')
                continue
            face_index = decal_faces[nearest[2]]
            normal = nearest[1]
            try:
                shader, values = assets.material(name)
                ref = values.get('$basetexture')
                source = assets.find(ref, '.vtf', cache_data=False) if ref else None
                if source is None or len(source.data) < 20 or source.data[:4] != b'VTF\0':
                    raise ValueError('decal texture is unavailable')
                import struct
                width, height = struct.unpack_from('<HH', source.data, 16)
                decal_scale = float(values.get('$decalscale', 0.25))
                if not width or not height or not math.isfinite(decal_scale) or decal_scale <= 0:
                    raise ValueError('invalid decal dimensions or scale')
                overlay = _decal_overlay(entity_index, entity, face_index, normal,
                                         width * decal_scale, height * decal_scale)
                target = targets[face_index]
                obj = _build_surface(target, overlay, f'decal_{entity_index:05d}', collection,
                                     material(name, target), import_context, units_scale)
                if obj:
                    obj['sbsp_entity_index'] = entity_index
                    obj['sbsp_entity_class'] = 'infodecal'
                    decal_count += 1
            except (ValueError, OSError, RuntimeError, KeyError, TypeError, AttributeError) as error:
                warnings.append(f'Decal {entity_index} {name}: {error}')
    finally:
        assets.close()
    for warning in warnings:
        print('[Source BSP decals] ' + warning)
    return {'overlays': created, 'decals': decal_count, 'warnings': warnings}
