"""Prop VHV vertex color and PPL lightmap attributes, plus legacy encoding repair."""
import bpy
from bpy.app.handlers import persistent

from .prop_data import decode_vhv_bgra


LIGHTING_ATTRIBUTE = 'SourcePropLighting'
RAW_ATTRIBUTE = 'SourcePropLightingRaw'
BAKED_ATTRIBUTE = 'SourcePropBakedLighting'
LIGHTING_KEY = 'sbsp_prop_lighting_attribute'
RAW_KEY = 'sbsp_prop_lighting_raw_attribute'
BAKED_KEY = 'sbsp_prop_bake_attribute'
LIGHTMAP_KEY = 'sbsp_prop_lightmap_image'
BAKED_LIGHTMAP_KEY = 'sbsp_prop_baked_lightmap_image'
# Leave room in Eevee's 16-buffer mesh draw cache for positions, normals,
# UVs, tangents and generated coordinates alongside the lighting layers.
PREVIEW_LAYER_BUDGET = 10
SCHEMA = 2
OLD_ENCODING = 'BGRA8888; raw via color_srgb; display RGB^2.2'
ENCODING = 'BGRA8888; raw via color_srgb; linear RGB=(2*encoded/255)^2.2'


def prop_color_attribute(obj, key, legacy_name):
    """Resolve an instance binding, with the old mesh-wide name for saved scenes."""
    name = obj.get(key, legacy_name)
    return obj.data.color_attributes.get(name) if name else None


def _write_display(mesh, bgra, name=LIGHTING_ATTRIBUTE):
    attr = mesh.color_attributes.get(name)
    if attr is None:
        attr = mesh.color_attributes.new(name=name, type='FLOAT_COLOR', domain='POINT')
    elif attr.data_type != 'FLOAT_COLOR' or attr.domain != 'POINT':
        raise ValueError('Source prop lighting must be a float point-color attribute')
    attr.data.foreach_set('color', decode_vhv_bgra(bgra))
    mesh['sbsp_prop_lighting_encoding'] = ENCODING
    mesh['sbsp_prop_lighting_schema'] = SCHEMA
    mesh.update()
    return attr


def add_vertex_lighting(mesh, bgra, *, instance=None):
    """Keep source bytes and derive a flat-normal preview of the lighting."""
    import numpy as np
    count = len(mesh.vertices)
    if len(bgra) not in (count * 4, count * 12) or not count:
        raise ValueError('VHV colors do not match the imported render vertex count')
    suffix = '' if instance is None else f'_{instance}'
    raw_name = RAW_ATTRIBUTE + suffix
    streams = len(bgra) // (count * 4)
    rgba = np.frombuffer(bgra, np.uint8).reshape(count, streams, 4)[:, :, [2, 1, 0, 3]]
    for stream in range(streams):
        name = raw_name if stream == 0 else raw_name + f'_basis{stream + 1}'
        raw = mesh.color_attributes.get(name)
        if raw is None:
            raw = mesh.color_attributes.new(name=name, type='BYTE_COLOR', domain='POINT')
        elif raw.data_type != 'BYTE_COLOR' or raw.domain != 'POINT':
            raise ValueError('Raw Source prop lighting must be a byte point-color attribute')
        raw.data.foreach_set('color_srgb', (rgba[:, stream, :].astype(np.float32) / 255.0).ravel())
        if stream == 0:
            raw_name = raw.name
    if streams == 1:
        display = _write_display(mesh, bgra, LIGHTING_ATTRIBUTE + suffix)
    else:
        display = mesh.color_attributes.get(LIGHTING_ATTRIBUTE + suffix)
        if display is None:
            display = mesh.color_attributes.new(name=LIGHTING_ATTRIBUTE + suffix, type='FLOAT_COLOR', domain='POINT')
        elif display.data_type != 'FLOAT_COLOR' or display.domain != 'POINT':
            raise ValueError('Source prop lighting must be a float point-color attribute')
        linear = rgba.astype(np.float32) / 255.0
        linear[:, :, :3] = (2.0 * linear[:, :, :3]) ** 2.2
        for stream in range(3):
            name = LIGHTING_ATTRIBUTE + suffix + f'_basis{stream}'
            basis = mesh.color_attributes.get(name)
            if basis is None:
                basis = mesh.color_attributes.new(name=name, type='FLOAT_COLOR', domain='POINT')
            elif basis.data_type != 'FLOAT_COLOR' or basis.domain != 'POINT':
                raise ValueError('Source directional lighting must be a float point-color attribute')
            basis.data.foreach_set('color', linear[:, stream, :].ravel())
        display.data.foreach_set('color', linear.mean(axis=1).ravel())
        mesh['sbsp_prop_lighting_encoding'] = 'three BGRA8888 bases; flat-normal linear average'
        mesh['sbsp_prop_lighting_schema'] = SCHEMA
        mesh.update()
    if instance is None:
        mesh.color_attributes.active_color = display
    return display.name, raw_name


def create_prop_lightmaps(lighting, groups, import_context, prop_index):
    """Pack raw PPL mip bytes as Non-Color DDS; shader applies (2*rgb)^2.2 after filtering."""
    from pathlib import Path
    import tempfile
    from ..assets.texture_data import wrap_dds

    images, shared = {}, {}
    try:
        with tempfile.TemporaryDirectory(prefix='source_bsp_ppl_') as directory:
            for group, mesh in groups.items():
                key = (mesh.width, mesh.height, mesh.mips)
                image = shared.get(key)
                if image is None:
                    payload = wrap_dds(mesh.width, mesh.height, lighting.format, mesh.mips)
                    path = Path(directory) / f'prop_{prop_index}_{group}.dds'
                    path.write_bytes(payload)
                    image = bpy.data.images.load(str(path), check_existing=False)
                    shared[key] = image
                    if tuple(image.size) != (mesh.width, mesh.height):
                        raise ValueError('Blender could not decode the prop lightmap')
                    image.name = f'Prop_{prop_index:05d}_lightmap_{group}'
                    image.colorspace_settings.name = 'Non-Color'
                    image.alpha_mode = 'CHANNEL_PACKED'
                    image.pack()
                    if image.packed_file is None or bytes(image.packed_file.data) != payload:
                        raise ValueError('Blender did not retain the original prop lightmap mip data')
                    for name, value in import_context.items():
                        image['sbsp_' + name] = value
                    image['sbsp_kind'] = 'prop_lightmap'
                    image['sbsp_prop_index'] = prop_index
                    image['sbsp_prop_lightmap_file'] = f'texelslighting_{prop_index}.ppl'
                    image['sbsp_prop_lightmap_format'] = lighting.format
                    image['sbsp_prop_model_checksum'] = f'{lighting.checksum:08x}'
                    image['sbsp_prop_lightmap_encoding'] = 'sample encoded RGB, then (2*RGB)^2.2'
                    image.use_fake_user = True
                images[group] = image
        return images
    except Exception:
        for image in shared.values():
            bpy.data.images.remove(image)
        raise


def assign_prop_lightmaps(obj, images, face_groups, *, baked=False):
    """Bind instance lightmaps, splitting slots only when a material spans images."""
    from ..materials.vertexlit_material import bind_prop_lightmap, bind_baked_prop_lightmap, retarget_material_drivers

    if len(face_groups) != len(obj.data.polygons) or any(group not in images for group in face_groups):
        raise ValueError('PPL groups do not cover the imported model faces')
    sources = [slot.material for slot in obj.material_slots]
    assignments = [(polygon.material_index, images[group])
                   for polygon, group in zip(obj.data.polygons, face_groups)]
    per_slot = {}
    for index, image in assignments:
        per_slot.setdefault(index, set()).add(image)
    if any(len(values) > 1 for values in per_slot.values()):
        # Instance-specific slot remapping must never alter another prop's mesh.
        obj.data = obj.data.copy()
        obj.data.materials.clear()
        slots = dict.fromkeys(assignments)
        for index, key in enumerate(slots):
            slots[key] = index
            obj.data.materials.append(sources[key[0]])
        obj.data.polygons.foreach_set('material_index', [slots[key] for key in assignments])
        bindings = [(sources[index], image) for index, image in slots]
    else:
        bindings = [(source, next(iter(per_slot[index])) if index in per_slot else None)
                    for index, source in enumerate(sources)]
    variants, count = {}, 0
    for slot, (source, image) in zip(obj.material_slots, bindings):
        if source is None or source.get('sbsp_prop_unlit') or image is None:
            continue
        key = (source, image)
        material = variants.get(key)
        if material is None:
            material = source.copy()
            material.name = source.name + f' lightmap {obj["sbsp_prop_index"]}'
            retarget_material_drivers(material)
            (bind_baked_prop_lightmap if baked else bind_prop_lightmap)(material, image)
            variants[key] = material
        slot.link = 'OBJECT'
        slot.material = material
        count += 1
    return count


def upgrade_vertex_lighting(mesh):
    """Repair only the known old conversion, using its lossless raw byte layer."""
    if (mesh.library is not None or mesh.get('sbsp_prop_lighting_schema') == SCHEMA
            or mesh.get('sbsp_prop_lighting_encoding') != OLD_ENCODING):
        return False
    raw = mesh.color_attributes.get(RAW_ATTRIBUTE)
    display = mesh.color_attributes.get(LIGHTING_ATTRIBUTE)
    if (raw is None or raw.domain != 'POINT' or raw.data_type != 'BYTE_COLOR'
            or display is None or display.domain != 'POINT' or display.data_type != 'FLOAT_COLOR'
            or len(raw.data) != len(mesh.vertices) or len(display.data) != len(mesh.vertices)):
        return False
    import numpy as np
    values = np.empty(len(raw.data) * 4, np.float32)
    raw.data.foreach_get('color_srgb', values)
    rgba = np.rint(values.reshape(-1, 4) * 255).clip(0, 255).astype(np.uint8)
    bgra = rgba[:, [2, 1, 0, 3]].tobytes()
    # Regenerate only the derived display layer, preserving raw and baked data.
    _write_display(mesh, bgra)
    return True


@persistent
def upgrade_vertex_lighting_meshes(_unused=None):
    upgraded = sum(upgrade_vertex_lighting(mesh) for mesh in getattr(bpy.data, 'meshes', ()))
    if upgraded:
        print(f'[Source BSP props] Corrected VHV overbright conversion on {upgraded} meshes')
    return upgraded


upgrade_vertex_lighting_meshes.sbsp_vertex_lighting_handler = True


def _deferred_upgrade():
    if not hasattr(bpy.data, 'meshes'):
        return 0.1
    upgrade_vertex_lighting_meshes()
    return None


_ppl_working_space = None


@persistent
def refresh_prop_lightmap_colors(_unused=None, _depsgraph=None):
    """Non-Color PPL samples need a new shader matrix after working-space changes."""
    from ..lightmaps.color_management import working_space, source_shader_to_scene_linear
    global _ppl_working_space
    space = working_space()
    if _depsgraph is not None and _ppl_working_space == space:
        return
    _ppl_working_space = space
    for material in bpy.data.materials:
        if (material.get(LIGHTMAP_KEY) is None or material.node_tree is None
                or material.get('sbsp_ppl_working_space') == space):
            continue
        nodes, links = material.node_tree.nodes, material.node_tree.links
        gamma = nodes.get('Source prop lightmap to linear')
        switch = nodes.get('Source prop lightmap fallback')
        if gamma is not None and switch is not None:
            color = source_shader_to_scene_linear(material, gamma.outputs['Color'], 'Source prop lightmap Rec.709')
            links.new(color, switch.inputs[2])
            material['sbsp_ppl_working_space'] = space


refresh_prop_lightmap_colors.sbsp_ppl_color_handler = True


def register():
    for handlers in (bpy.app.handlers.load_post, bpy.app.handlers.depsgraph_update_post):
        for handler in tuple(handlers):
            if getattr(handler, 'sbsp_ppl_color_handler', False):
                handlers.remove(handler)
        handlers.append(refresh_prop_lightmap_colors)
    for handler in tuple(bpy.app.handlers.load_post):
        if getattr(handler, 'sbsp_vertex_lighting_handler', False):
            bpy.app.handlers.load_post.remove(handler)
    bpy.app.handlers.load_post.append(upgrade_vertex_lighting_meshes)
    if hasattr(bpy.data, 'meshes'):
        upgrade_vertex_lighting_meshes()
    elif not bpy.app.timers.is_registered(_deferred_upgrade):
        bpy.app.timers.register(_deferred_upgrade, first_interval=0.0)


def unregister():
    for handlers in (bpy.app.handlers.load_post, bpy.app.handlers.depsgraph_update_post):
        for handler in tuple(handlers):
            if getattr(handler, 'sbsp_ppl_color_handler', False):
                handlers.remove(handler)
    if bpy.app.timers.is_registered(_deferred_upgrade):
        bpy.app.timers.unregister(_deferred_upgrade)
    for handler in tuple(bpy.app.handlers.load_post):
        if getattr(handler, 'sbsp_vertex_lighting_handler', False):
            bpy.app.handlers.load_post.remove(handler)
