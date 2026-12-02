"""Import compiled Source detail sprites and models as Blender foliage."""
from pathlib import Path

import bpy
from mathutils import Matrix

from ..materials import lmg_material as lmg
from ..lightmaps.color_management import source_color
from .detail_data import detail_props, detail_lighting, sprite_quads
from .entity_data import entities_from_blob
from ..lightmaps.lightmap_preview import set_material_lighting
from ..models.prop_data import source_rotation
from ..lighting.skybox_assets import MaterialAssets
from ..assets.vtf_texture import TextureLoader
from ..assets.texture_import import _load_texture


def _sprite_material(image, values, game_lighting):
    material = bpy.data.materials.new('Source detail foliage')
    material.use_backface_culling = False
    material['sbsp_detail_material'] = True
    if image is not None:
        material['sbsp_base_image'] = image
    nodes, links = material.node_tree.nodes, material.node_tree.links
    nodes.clear()
    uv = nodes.new('ShaderNodeUVMap'); uv.uv_map = 'material'; uv.location = (-850, 200)
    if image:
        texture = nodes.new('ShaderNodeTexImage'); texture.image = image
        texture.name = 'Source detail sprite atlas'; texture.location = (-650, 200)
        links.new(uv.outputs['UV'], texture.inputs['Vector'])
        color, alpha = texture.outputs['Color'], texture.outputs['Alpha']
    else:
        color, alpha = (1.0, 1.0, 1.0, 1.0), 1.0
    diffuse = nodes.new('ShaderNodeBsdfDiffuse'); diffuse.name = 'Blender foliage lighting'
    diffuse.location = (-100, 220)
    lmg._set(links, diffuse.inputs['Color'], color)
    attribute = nodes.new('ShaderNodeAttribute'); attribute.attribute_name = 'SourceDetailLighting'
    attribute.label = 'Compiled detail lighting'; attribute.location = (-650, -100)
    baked_color = lmg.mix_color(nodes, links, 'MULTIPLY', color, attribute.outputs['Color'],
                                name='Source detail baked lighting')
    emission = nodes.new('ShaderNodeEmission'); emission.name = 'Game foliage lighting'
    emission.location = (-100, -50)
    links.new(baked_color, emission.inputs['Color'])
    switch = nodes.new('ShaderNodeValue'); switch.name = 'Use lightmap preview'
    switch.location = (-100, -250)
    mix = nodes.new('ShaderNodeMixShader'); mix.name = 'Foliage lighting mode'; mix.location = (150, 150)
    links.new(switch.outputs[0], mix.inputs[0])
    links.new(diffuse.outputs[0], mix.inputs[1])
    links.new(lmg.camera_only_surface(nodes, links, emission.outputs[0], diffuse.outputs[0]), mix.inputs[2])
    surface = lmg.blend_surface(nodes, links, mix.outputs[0], lmg.opacity_mask(nodes, links, alpha, values))
    output = nodes.new('ShaderNodeOutputMaterial'); output.location = (550, 150)
    links.new(surface, output.inputs['Surface'])
    set_material_lighting(material, game_lighting)
    lmg.set_camera_only_glow(material)
    return material


def _sprite_batch(details, sprites, collection, material, metadata, units_scale, uv_ratio, *, skybox=False):
    vertices, faces, uvs, colors, detail_indices = [], [], [], [], []
    for detail in details:
        color = source_color(detail_lighting(detail))
        for quad, quad_uvs in sprite_quads(detail, sprites[detail.model], units_scale, uv_ratio):
            start = len(vertices)
            vertices.extend(quad)
            faces.append((start, start + 1, start + 2, start + 3))
            for uv in quad_uvs:
                uvs.extend(uv)
                colors.extend(color)
            detail_indices.append(detail.index)
    if not faces:
        return None
    name = f'Source foliage {details[0].index:05d}'
    mesh = bpy.data.meshes.new(name)
    mesh.from_pydata(vertices, [], faces)
    mesh.update()
    mesh.uv_layers.new(name='material').data.foreach_set('uv', uvs)
    attribute = mesh.color_attributes.new(name='SourceDetailLighting', type='FLOAT_COLOR', domain='POINT')
    attribute.data.foreach_set('color', colors)
    mesh.attributes.new('SourceDetailIndex', 'INT', 'FACE').data.foreach_set('value', detail_indices)
    mesh.materials.append(material)
    obj = bpy.data.objects.new(name, mesh)
    collection.objects.link(obj)
    for key, value in metadata.items():
        obj['sbsp_' + key] = value
    obj['sbsp_detail_foliage'] = True
    obj['sbsp_detail_count'] = len(details)
    if skybox:
        obj['sbsp_skybox_detail'] = True
    # Source's detail objects do not cast dynamic shadows.
    obj.visible_shadow = False
    return obj


def _model_details(details, names, collection, metadata, game, document, mount,
                   load_textures, units_scale, warnings, sky_details=()):
    if not details:
        return 0
    from .entity_import import _instantiate_model
    from ..models.prop_import import _Models
    try:
        models = _Models(game, load_textures, document, mount, allow_dynamic=True)
    except Exception as error:
        warnings.append(f'Detail models: {error}')
        return 0
    created = 0
    failed = set()
    try:
        for detail in details:
            name = names[detail.model]
            if name in failed:
                continue
            root = bpy.data.objects.new(f'detail_{detail.index:05d}_{Path(name).stem}', None)
            collection.objects.link(root)
            for key, value in metadata.items():
                root['sbsp_' + key] = value
            root['sbsp_detail_index'] = detail.index
            root['sbsp_detail_model'] = name
            root['sbsp_detail_lighting'] = detail_lighting(detail)
            if detail.index in sky_details:
                root['sbsp_skybox_detail'] = True
            transform = Matrix(source_rotation(detail.angles)).to_4x4()
            transform.translation = tuple(value * units_scale for value in detail.origin)
            root.matrix_world = transform @ Matrix.Scale(units_scale, 4)
            try:
                objects = _instantiate_model(models, name, 0, 0, root, collection,
                                             {'classname': 'detail_prop'}, detail.index, metadata,
                                             cubemap=models.cubemap_at(detail.origin))
                for obj in objects:
                    obj.visible_shadow = False
                    obj['sbsp_detail_index'] = detail.index
                created += bool(objects)
            except Exception as error:
                failed.add(name)
                warnings.append(f'Detail model {name}: {error}')
                for child in list(root.children_recursive):
                    bpy.data.objects.remove(child, do_unlink=True)
                bpy.data.objects.remove(root, do_unlink=True)
    finally:
        models.cleanup()
        warnings.extend(models.warnings)
    return created


def import_detail_props(context, document, import_context, game_directory, *,
                        load_textures=True, load_models=True, mount=None, units_scale=1.0,
                        separate_skybox=False):
    names, sprites, details = detail_props(document)
    if not details:
        return {'total': 0, 'sprites': 0, 'models': 0, 'warnings': []}
    collection = bpy.data.collections.new('Source Foliage ' + import_context['import_id'][:8])
    context.scene.collection.children.link(collection)
    for key, value in import_context.items():
        collection['sbsp_' + key] = value
    sprite_details = [detail for detail in details if detail.kind != 0]
    model_details = [detail for detail in details if detail.kind == 0]
    warnings, image, values = [], None, {}
    sky_details = set()
    if separate_skybox:
        from ..lighting.skybox_data import SkyAreaIndex, sky_cameras_from_document
        try:
            cameras = sky_cameras_from_document(document, units_scale)
            if cameras:
                area = SkyAreaIndex(document, cameras[:1], units_scale)
                for detail in details:
                    try:
                        if area.contains_leaf(detail.leaf):
                            sky_details.add(detail.index)
                    except ValueError:
                        continue
        except (ValueError, KeyError):
            pass  # The sky setup reports unsupported area data separately.
    material_name = next((entity.get('detailmaterial') for entity in entities_from_blob(document.lump_bytes(0))
                          if entity.get('classname', '').casefold() == 'worldspawn'
                          and entity.get('detailmaterial')), 'detail/detailsprites')
    if sprite_details and load_textures:
        assets = None
        try:
            assets = MaterialAssets(document, game_directory, mount=mount)
            _, values = assets.material(material_name)
            reference = values.get('$basetexture')
            if not reference:
                raise ValueError('Detail sprite material has no base texture')
            image = _load_texture(assets, TextureLoader(), reference, 'base', {})
        except (ValueError, OSError, RuntimeError, KeyError, TypeError, AttributeError) as error:
            warnings.append(f'{material_name}: {error}')
        finally:
            if assets:
                assets.close()
    if sprite_details:
        material = _sprite_material(image, values, context.scene.sbsp_lighting_preview == 'GAME')
        material['sbsp_vmt_name'] = material_name
        # Source adjusts detail sprite V coordinates for a wide atlas.
        uv_ratio = max(1.0, image.size[0] / image.size[1]) if image and image.size[1] else 1.0
        groups = ((False, [item for item in sprite_details if item.index not in sky_details]),
                  (True, [item for item in sprite_details if item.index in sky_details]))
        for is_sky, group in groups:
            for offset in range(0, len(group), 2048):
                _sprite_batch(group[offset:offset + 2048], sprites, collection,
                              material, import_context, units_scale, uv_ratio, skybox=is_sky)
    model_count = (_model_details(model_details, names, collection, import_context, game_directory,
                                  document, mount, load_textures, units_scale, warnings, sky_details)
                   if load_models else 0)
    for warning in warnings:
        print('[Source BSP foliage] ' + warning)
    return {'total': len(details), 'sprites': len(sprite_details), 'models': model_count, 'warnings': warnings}
