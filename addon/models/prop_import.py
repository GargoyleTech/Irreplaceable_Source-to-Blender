"""Source MDL geometry with per-instance BSP VHV color attributes."""
import math
from pathlib import Path

import bpy
from mathutils import Matrix, Quaternion, Vector

from .prop_data import static_props, pak_lighting, parse_vhv, match_vhv, parse_ppl, match_ppl, source_rotation
from ..assets.game_mount import GameAssets, GameMount
from ..assets.texture_import import _load_cubemap
from ..lighting.light_data import parse_cubemap_samples
from ..lighting.skybox_assets import MaterialAssets
from ..assets.vtf_texture import TextureLoader
from .prop_lighting import (BAKED_ATTRIBUTE, BAKED_KEY, LIGHTING_ATTRIBUTE, LIGHTING_KEY, PREVIEW_LAYER_BUDGET,
                            RAW_ATTRIBUTE, RAW_KEY, add_vertex_lighting, prop_color_attribute,
                            upgrade_vertex_lighting, create_prop_lightmaps, assign_prop_lightmaps)


def _shared_prop_mesh(template, groups, has_vhv, directional=False):
    mesh, used = groups.get(template, (template, 0))
    needed = 1 + (4 if directional else bool(has_vhv))  # Include the future bake layer.
    if used + needed > PREVIEW_LAYER_BUDGET:
        mesh = template.copy()
        prefixes = (LIGHTING_ATTRIBUTE + '_', RAW_ATTRIBUTE + '_')
        names = [attr.name for attr in mesh.color_attributes if attr.name.startswith(prefixes)]
        for name in names:
            mesh.color_attributes.remove(mesh.color_attributes[name])
        used = 0
    groups[template] = (mesh, used + needed)
    return mesh


def set_prop_preview(obj, mode):
    """Switch prop between Blender, VHV, or baked lighting (None keeps current mode and rebinds)."""
    from ..lightmaps.lightmap_preview import set_material_lighting
    from ..materials.vertexlit_material import BAKED_PROPERTY, SCHEMA, retarget_material_drivers, bind_directional_prop_lighting
    from ..materials.prop_material import build_prop_material
    if obj.type != 'MESH':
        return
    upgrade_vertex_lighting(obj.data)
    original = prop_color_attribute(obj, LIGHTING_KEY, LIGHTING_ATTRIBUTE)
    baked = prop_color_attribute(obj, BAKED_KEY, BAKED_ATTRIBUTE)
    bindings = {'Source prop vertex lighting': original.name if original else LIGHTING_ATTRIBUTE,
                'Source baked vertex lighting': baked.name if baked else BAKED_ATTRIBUTE}
    bases = ([original.name + f'_basis{i}' for i in range(3)] if original else [])
    if bases and not all(obj.data.color_attributes.get(name) for name in bases):
        bases = []
    basis = 'black_mesa' if obj.get('sbsp_prop_directional_basis') == 'black_mesa' else 'source'
    variants = {}
    for slot in obj.material_slots:
        material = slot.material
        if material is None or not material.get('sbsp_prop_material'):
            continue
        if material.get('sbsp_prop_unlit'):
            continue  # Unlit effect slots never receive irradiance.
        if material in variants:
            slot.link = 'OBJECT'
            slot.material = variants[material]
            continue
        game = bool(material.get('sbsp_use_game_lightmaps', False))
        previous_bake = bool(material.get(BAKED_PROPERTY, False))
        texture = material.node_tree.nodes.get('Source prop lightmap') if material.node_tree else None
        has_lightmap = texture is not None and texture.image is not None
        fallback = material.node_tree.nodes.get('Source prop lightmap fallback') if material.node_tree else None
        if fallback is not None:
            fallback.inputs[0].default_value = float(has_lightmap)
        use_original = (original is not None or has_lightmap) and (game if mode is None else mode == 'GAME')
        baked_texture = material.node_tree.nodes.get('Source baked prop lightmap') if material.node_tree else None
        has_baked_lightmap = baked_texture is not None and baked_texture.image is not None
        baked_fallback = material.node_tree.nodes.get('Source baked prop lightmap fallback') if material.node_tree else None
        if baked_fallback is not None and mode is not None:
            # Copy-on-write below protects other props using this material.
            wants_lightmap = float(mode == 'PPL' and has_baked_lightmap)
        else:
            wants_lightmap = baked_fallback.inputs[0].default_value if baked_fallback else 0
        use_baked = ((baked is not None or (has_baked_lightmap and wants_lightmap)) and previous_bake
                     if mode is None else (baked is not None and mode == 'BAKED') or
                     (has_baked_lightmap and mode == 'PPL'))
        needs_upgrade = use_baked and material.get('sbsp_vertex_material_schema') != SCHEMA
        nodes = material.node_tree.nodes if material.node_tree else {}
        directional = bool(bases and nodes.get('Source tangent normal') and not material.get('sbsp_ssbump_image'))
        directional_node = nodes.get('Source directional prop lighting')
        directional_changed = (directional != bool(directional_node) or
                               directional and directional_node and directional_node.node_tree.get('sbsp_rnm_basis', 'source') != basis or
                               directional and any(not nodes.get(f'Source prop basis {i}') or
                                   nodes[f'Source prop basis {i}'].attribute_name != name
                                   for i, name in enumerate(bases)))
        changed = (game != use_original or previous_bake != use_baked or
                   directional_changed or
                   (baked_fallback is not None and baked_fallback.inputs[0].default_value != wants_lightmap) or
                   any(node.type == 'ATTRIBUTE' and node.attribute_name != attribute
                       for name, attribute in bindings.items() if (node := nodes.get(name))))
        if mode is None and not changed and not needs_upgrade:
            continue
        shared = material.library or material.users > 1 or (slot.link == 'DATA' and obj.data.users > 1)
        if needs_upgrade or (changed and shared):
            source = material
            material = source.copy()
            variants[source] = material
            slot.link = 'OBJECT'
            slot.material = material
            if needs_upgrade:
                import json
                try:
                    parameters = json.loads(material.get('sbsp_vmt_parameters', '{}'))
                except (ValueError, TypeError):
                    parameters = {}
                textures = {'$' + key[len('sbsp_vmt_texture_'):]: material[key]
                            for key in material.keys() if key.startswith('sbsp_vmt_texture_')}
                build_prop_material(material, material.get('sbsp_base_image'),
                                    material.get('sbsp_normal_image'),
                                    ssbump=material.get('sbsp_ssbump_image'),
                                    shader=material.get('sbsp_vmt_shader', 'vertexlitgeneric'),
                                    parameters=parameters, textures=textures)
            else:
                retarget_material_drivers(material)
        if material.node_tree:
            bind_directional_prop_lighting(material, bases if directional else (), basis)
            baked_fallback = material.node_tree.nodes.get('Source baked prop lightmap fallback')
            if baked_fallback is not None:
                baked_fallback.inputs[0].default_value = wants_lightmap
            for name, attribute in bindings.items():
                node = material.node_tree.nodes.get(name)
                if node is not None and node.type == 'ATTRIBUTE' and node.attribute_name != attribute:
                    node.attribute_name = attribute
        if material.node_tree and material.node_tree.nodes.get('Use lightmap preview'):
            set_material_lighting(material, use_original)
        if material.get('sbsp_vertex_material_schema') == SCHEMA:
            material[BAKED_PROPERTY] = use_baked
            material.update_tag()


class _Models:
    def __init__(self, game, load_textures, document=None, mount=None, *, allow_dynamic=False):
        mount = mount or GameMount(game)
        self.provider = GameAssets(document, mount)
        self.assets = MaterialAssets(document, game, mount=mount)
        self.allow_dynamic = allow_dynamic
        self.cache = {}
        self.materials = {}
        self.loader = TextureLoader() if load_textures else None
        self.warnings = []
        self.cubemap_textures = {}
        self.local_cubemaps = {}
        map_path = getattr(document, 'path', '')
        self.map_cubemap_directory = f'maps/{Path(map_path).stem}' if map_path else ''
        self.cubemap_samples = ()
        if self.loader is not None and self.map_cubemap_directory:
            try:
                self.cubemap_samples = parse_cubemap_samples(document.lump_bytes(42))
            except ValueError as error:
                self.warnings.append(f'Could not read prop cubemap locations: {error}')

    def cubemap_at(self, origin):
        """Choose the nearest compiled cubemap to a model's Source lighting origin."""
        if not self.cubemap_samples or origin is None:
            return None
        nearest = min(self.cubemap_samples, key=lambda sample: math.dist(sample.origin, origin))
        x, y, z = nearest.origin
        return f'{self.map_cubemap_directory}/c{x}_{y}_{z}'

    def _local_cubemap(self, reference):
        if reference not in self.local_cubemaps:
            candidates = ([reference, self.map_cubemap_directory + '/cubemapdefault']
                          if self.map_cubemap_directory else ['editor/cubemap'])
            for candidate in (*candidates, 'engine/defaultcubemap'):
                if candidate is None:
                    continue
                try:
                    faces = _load_cubemap(self.assets, self.loader, candidate, self.cubemap_textures)
                except (ValueError, OSError, RuntimeError):
                    continue
                self.local_cubemaps[reference] = candidate, faces
                break
            else:
                self.local_cubemaps[reference] = None, ()
        return self.local_cubemaps[reference]

    def model(self, name):
        if name in self.cache:
            return self.cache[name]
        from types import SimpleNamespace
        from .mdl_mesh import parse_model

        before = set(bpy.data.objects)
        try:
            asset = self.provider.find(name)
            if asset is None:
                raise FileNotFoundError(f'MDL not found: {name}')
            stem = name.rsplit('.', 1)[0]
            vvd = self.provider.find(stem + '.vvd')
            if vvd is None:
                raise FileNotFoundError(f'VVD not found for {name}')
            vtx = None
            for suffix in ('.dx90.vtx', '.dx80.vtx', '.sw.vtx', '.vtx'):
                vtx = self.provider.find(stem + suffix)
                if vtx is not None:
                    break
            if vtx is None:
                raise FileNotFoundError(f'VTX not found for {name}')
            parsed = parse_model(asset.data, vvd.data, vtx.data)
            if not self.allow_dynamic and not parsed.flags & 0x10:
                raise ValueError('Model is not compiled as a static prop')

            names = {}
            for material in parsed.materials:
                candidates = [('/'.join((path.strip('/\\'), material.lstrip('/\\')))).strip('/')
                              for path in parsed.material_paths] or [material]
                names[material] = next((candidate for candidate in candidates
                                        if self.assets.find(candidate, '.vmt', cache_data=False)), candidates[0])

            # Keep the lightweight metadata interface shared by props, entities and details.
            mdl = SimpleNamespace(
                header=SimpleNamespace(checksum=parsed.checksum,
                    skin_reference_count=len(parsed.skins[0]) if parsed.skins else 0,
                    skin_family_count=len(parsed.skins)),
                materials=[SimpleNamespace(name=material) for material in parsed.materials],
                body_parts=[SimpleNamespace(models=[None] * count) for count in parsed.body_model_counts])
            container = SimpleNamespace(objects=[], attachments=[], armature=None)
            if self.allow_dynamic and parsed.bones and not parsed.flags & 0x10:
                container.armature = self._armature(name, parsed.bones)
            plans = []
            for model in parsed.models:
                mesh = bpy.data.meshes.new(model.name or Path(name).stem)
                obj = bpy.data.objects.new(model.name or Path(name).stem, mesh)
                container.objects.append(obj)
                mesh.from_pydata([vertex.position for vertex in model.vertices], [], model.faces)
                mesh.update()
                for material_id in model.material_ids:
                    selected = parsed.skins[0][material_id] if parsed.skins and material_id < len(parsed.skins[0]) else material_id
                    if not 0 <= selected < len(parsed.materials):
                        raise ValueError('Invalid MDL skin material index')
                    mesh.materials.append(self.material(names[parsed.materials[selected]], False))
                slots = {value: index for index, value in enumerate(model.material_ids)}
                for polygon, material_id in zip(mesh.polygons, model.face_materials):
                    polygon.material_index = slots[material_id]
                    polygon.use_smooth = True
                uv_layer = mesh.uv_layers.new(name='material')
                for loop in mesh.loops:
                    u, v = model.vertices[loop.vertex_index].uv
                    uv_layer.data[loop.index].uv = (u, 1.0 - v)
                if model.vertices:
                    mesh.normals_split_custom_set_from_vertices([vertex.normal for vertex in model.vertices])
                if container.armature:
                    groups = [obj.vertex_groups.new(name=bone.name) for bone in parsed.bones]
                    for index, vertex in enumerate(model.vertices):
                        for bone, weight in vertex.weights:
                            if weight > 0 and 0 <= bone < len(groups):
                                groups[bone].add([index], weight, 'REPLACE')
                    modifier = obj.modifiers.new('Source skeleton', 'ARMATURE')
                    modifier.object = container.armature
                plans.append((model.body_index, model.model_index, list(model.material_ids)))
            record = dict(container=container, mdl=mdl, topology=parsed.topology, plans=plans,
                          face_groups=[model.face_groups for model in parsed.models],
                          source_vertices=[model.source_vertices for model in parsed.models],
                          illumination_position=parsed.illumination_position,
                          body_bases=parsed.body_bases,
                          skins=tuple(value for family in parsed.skins for value in family), names=names)
            self.cache[name] = record
            return record
        except Exception:
            for obj in set(bpy.data.objects) - before:
                data = obj.data
                kind = obj.type
                bpy.data.objects.remove(obj, do_unlink=True)
                if data is not None and data.users == 0:
                    if kind == 'MESH':
                        bpy.data.meshes.remove(data)
                    elif kind == 'ARMATURE':
                        bpy.data.armatures.remove(data)
            raise

    def _armature(self, name, bones):
        """Build the Source bind hierarchy in model space for entity models."""
        data = bpy.data.armatures.new(Path(name).stem)
        obj = bpy.data.objects.new(Path(name).stem + '_rig', data)
        scene = bpy.context.scene
        scene.collection.objects.link(obj)
        view_layer = bpy.context.view_layer
        old_active = view_layer.objects.active
        selected = list(bpy.context.selected_objects)
        try:
            for item in selected:
                item.select_set(False)
            obj.select_set(True)
            view_layer.objects.active = obj
            bpy.ops.object.mode_set(mode='EDIT')
            matrices = [None] * len(bones)
            visiting = set()

            def bind_matrix(index):
                if matrices[index] is not None:
                    return matrices[index]
                if index in visiting:
                    raise ValueError('Cyclic MDL bone hierarchy')
                visiting.add(index)
                bone = bones[index]
                x, y, z, w = bone.quaternion
                local = Quaternion((w, x, y, z)).to_matrix().to_4x4()
                local.translation = bone.position
                if bone.parent >= 0:
                    local = bind_matrix(bone.parent) @ local
                visiting.remove(index)
                matrices[index] = local
                return local

            edits = []
            for index, bone in enumerate(bones):
                matrix = bind_matrix(index)
                edit = data.edit_bones.new(bone.name)
                edit.head = matrix.translation
                edit.tail = matrix @ Vector((0, 1, 0))
                edit.matrix = matrix
                edits.append(edit)
            for index, bone in enumerate(bones):
                if bone.parent >= 0:
                    edits[index].parent = edits[bone.parent]
            bpy.ops.object.mode_set(mode='OBJECT')
        finally:
            if obj.mode != 'OBJECT':
                bpy.ops.object.mode_set(mode='OBJECT')
            obj.select_set(False)
            scene.collection.objects.unlink(obj)
            for item in selected:
                item.select_set(True)
            view_layer.objects.active = old_active
        return obj

    def material(self, vmt, lit, *, cubemap=None):
        key = (vmt.lower(), bool(lit))
        local_key = (*key, cubemap)
        cached = self.materials.get(key) or self.materials.get(local_key)
        if cached is not None:
            return cached
        from ..materials.prop_material import build_prop_material, material_warnings
        base, normal, ssbump = None, None, None
        shader, values, textures = '', {}, {}
        if self.loader:
            try:
                shader, values = self.assets.material(vmt)
                environment = values.get('$envmap')
                if isinstance(environment, str) and environment.strip():
                    if environment.strip().casefold() == 'env_cubemap':
                        resolved, faces = self._local_cubemap(cubemap)
                        key = (*key, resolved)
                        if key in self.materials:
                            self.materials[local_key] = self.materials[key]
                            return self.materials[key]
                        if not faces and shader == 'vertexlitgeneric':
                            self.warnings.append(f'{vmt} $envmap: no local cubemap; cubemap reflection skipped')
                    else:
                        try:
                            faces = _load_cubemap(self.assets, self.loader, environment, self.cubemap_textures)
                        except (ValueError, OSError, RuntimeError) as error:
                            faces = ()
                            self.warnings.append(f'{vmt} $envmap: {error}')
                    textures.update({f'$envmap_face{i}': image for i, image in enumerate(faces)})
                if values.get('$basetexture'):
                    try:
                        # Modulate samples stored RGB without sRGB decoding.
                        role = 'mask' if shader == 'modulate' else 'base'
                        base = self.texture(values['$basetexture'], role)
                    except (ValueError, OSError, RuntimeError) as error:
                        self.warnings.append(f'{vmt} $basetexture: {error}')
                normal_key = '$normalmap' if shader == 'refract' else '$bumpmap'
                if values.get(normal_key):
                    is_ssbump = str(values.get('$ssbump', '0')) == '1'
                    try:
                        image = self.texture(values[normal_key], 'ssbump' if is_ssbump else 'normal')
                        if is_ssbump:
                            ssbump = image
                        else:
                            normal = image
                    except (ValueError, OSError, RuntimeError) as error:
                        self.warnings.append(f'{vmt} {normal_key}: {error}')
                roles = {'$detail': 'mask', '$envmapmask': 'mask', '$selfillummask': 'mask', '$texture2': 'base',
                         '$phongexponenttexture': 'mask'}
                if shader == 'refract':
                    roles['$refracttinttexture'] = 'base'
                if shader == 'solidenergy':
                    roles.update({'$flowmap': 'mask', '$flowbounds': 'mask', '$flow_noise_texture': 'mask'})
                try:
                    if int(float(values.get('$detailblendmode', '0'))) == 1:
                        roles['$detail'] = 'base'
                except (TypeError, ValueError, OverflowError):
                    pass
                for parameter, role in roles.items():
                    name = values.get(parameter)
                    if isinstance(name, str) and name.strip():
                        try:
                            textures[parameter] = self.texture(name, role)
                        except (ValueError, OSError, RuntimeError) as error:
                            self.warnings.append(f'{vmt} {parameter}: {error}')
                unsupported = [name for name in ('$lightwarptexture', '$phongwarptexture',
                               '$emissiveblendenabled', '$sheenpassenabled',
                               '$fleshinteriorenabled')
                               if values.get(name) and str(values[name]).strip() not in ('0', '0.0')]
                if shader == 'vertexlitgeneric':
                    from ..materials.lmg_material import number
                    if number(values, '$halflambert'):
                        unsupported.append('$halflambert')
                    if number(values, '$treesway'):
                        unsupported.append('$treesway')
                if unsupported:
                    self.warnings.append(f"{vmt}: unsupported VertexLitGeneric parameters: {', '.join(unsupported)}")
                if shader == 'refract' and str(values.get('$dudvmap', '')).strip():
                    self.warnings.append(f'{vmt}: $dudvmap refraction is unsupported')
                if values.get('$seamless_detail'):
                    from ..materials.lmg_material import number
                    from ..materials.texture_proxies import has_transform_proxy
                    if (number(values, '$seamless_detail') and
                            (has_transform_proxy(values, '$detailtexturetransform') or
                             has_transform_proxy(values, '$basetexturetransform'))):
                        self.warnings.append(f'{vmt}: animated seamless detail transform is unsupported')
                self.warnings.extend(f'{vmt}: {warning}' for warning in material_warnings(shader, values))
            except (ValueError, OSError, RuntimeError) as error:
                self.warnings.append(f'{vmt}: {error}')
        material = bpy.data.materials.new('Source prop ' + vmt)
        build_prop_material(material, base, normal, ssbump=ssbump, shader=shader,
                            parameters=values, textures=textures)
        material['sbsp_vmt_name'] = vmt
        material['sbsp_vmt_shader'] = shader
        material['sbsp_prop_original_available'] = bool(lit)
        self.materials[key] = material
        if key != local_key and len(key) == 3:
            self.materials[local_key] = material
        return material

    def texture(self, reference, role):
        asset = self.assets.find(reference, '.vtf', cache_data=False)
        if asset is None:
            raise FileNotFoundError(f'{reference}.vtf')
        return self.loader.load_bytes(asset.data, asset.source, role)

    def cleanup(self):
        self.provider.close()
        self.assets.close()
        for record in self.cache.values():
            container = record['container']
            for obj in [*container.attachments, *container.objects, *([container.armature] if container.armature else [])]:
                if obj.name not in bpy.data.objects:
                    continue
                mesh = obj.data if obj.type == 'MESH' else None
                armature = obj.data if obj.type == 'ARMATURE' else None
                bpy.data.objects.remove(obj, do_unlink=True)
                if mesh is not None and mesh.users == 0:
                    bpy.data.meshes.remove(mesh)
                if armature is not None and armature.users == 0:
                    bpy.data.armatures.remove(armature)


def import_static_props(context, document, import_context, game_directory,
                        load_textures=True, load_vertex_lighting=True, units_scale=1.0, mount=None):
    from ..assets.game_mount import game_directory as resolve_game_directory
    game = resolve_game_directory(game_directory).name.casefold()
    props = static_props(document, black_mesa=game == 'bms', csgo=game == 'csgo')
    if not props:
        return dict(total=0, imported=0, vertex_lit=0, lightmapped=0, warnings=[])
    models = _Models(game_directory, load_textures, document, mount)
    collection = bpy.data.collections.new('Source Static Props ' + import_context['import_id'][:8])
    context.scene.collection.children.link(collection)
    archive = None
    warnings = []
    if load_vertex_lighting:
        try:
            archive = pak_lighting(document)
        except ValueError as error:
            warnings.append(str(error))
    files = {name.replace('\\', '/').lower(): name for name in archive.namelist()} if archive else {}
    imported = lit_props = lightmapped_props = 0
    mesh_groups = {}
    try:
        for prop in props:
            if prop.tint != (255, 255, 255, 255):
                warnings.append(f'Prop {prop.index}: instance tint {prop.tint} is retained as metadata but not rendered')
            try:
                record = models.model(prop.model)
            except Exception as error:
                warnings.append(f'Prop {prop.index} {prop.model}: {error}')
                continue
            colors = {}
            skip_vertex_lighting = bool(prop.flags & 0x40) and game != 'csgo'
            lighting_status = 'NOT_REQUESTED' if not load_vertex_lighting else 'FLAG_DISABLED' if skip_vertex_lighting else 'MISSING'
            lighting_name = ('sp_hdr_' if document.mode == 'HDR' else 'sp_') + str(prop.index) + '.vhv'
            if load_vertex_lighting and not skip_vertex_lighting:
                if lighting_name in files:
                    try:
                        vhv = parse_vhv(archive.read(files[lighting_name]))
                        if vhv.checksum != record['mdl'].header.checksum & 0xffffffff:
                            lighting_status = 'CHECKSUM_MISMATCH'
                            warnings.append(f'Prop {prop.index} lighting: VHV checksum does not match the installed MDL; vertex colors disabled')
                        else:
                            colors = match_vhv(vhv, record['topology'])
                            lighting_status = 'MATCHED'
                    except (ValueError, OSError, RuntimeError) as error:
                        lighting_status = 'INVALID_VHV_LAYOUT'
                        warnings.append(f'Prop {prop.index} lighting: {error}')
                else:
                    warnings.append(f'Prop {prop.index}: no {lighting_name} in BSP')
            ppl_name = f'texelslighting_{prop.index}.ppl'
            ppl_images = {}
            ppl_status = 'MISSING'
            if load_vertex_lighting and not prop.flags & 0x100 and ppl_name in files:
                try:
                    ppl = parse_ppl(archive.read(files[ppl_name]))
                    groups = match_ppl(ppl, record['topology'], record['mdl'].header.checksum, prop.lightmap_size)
                    ppl_images = create_prop_lightmaps(ppl, groups, import_context, prop.index)
                    ppl_status = 'MATCHED'
                except (ValueError, OSError, RuntimeError) as error:
                    ppl_status = 'INVALID'
                    warnings.append(f'Prop {prop.index} lightmap: {error}; using vertex lighting')
            matrix = Matrix(source_rotation(prop.angles)).to_4x4()
            cubemap = None
            if models.cubemap_samples:
                lighting_origin = prop.lighting_origin
                if not prop.flags & 0x2 or not all(math.isfinite(value) for value in lighting_origin):
                    offset = Vector(record['illumination_position']) * prop.scale
                    lighting_origin = Vector(prop.origin) + matrix.to_3x3() @ offset
                cubemap = models.cubemap_at(lighting_origin)
            matrix.translation = tuple(value * units_scale for value in prop.origin)
            matrix = matrix @ Matrix.Scale(units_scale * prop.scale, 4)
            prop_lit = prop_lightmapped = False
            mdl = record['mdl']
            for index, (template, plan) in enumerate(zip(record['container'].objects, record['plans'])):
                body, model, material_ids = plan
                if model != 0:  # prop_static has no bodygroup selector; body value is 0.
                    continue
                bgra = colors.get(index)
                directional = bool(bgra) and len(bgra) == len(template.data.vertices) * 12
                mesh = _shared_prop_mesh(template.data, mesh_groups, bool(bgra), directional)
                original_attr = raw_attr = ''
                if bgra:
                    original_attr, raw_attr = add_vertex_lighting(mesh, bgra, instance=prop.index)
                    prop_lit = True
                obj = template.copy()
                if obj.data != mesh:
                    obj.data = mesh
                obj.name = f'prop_{prop.index:05d}_{Path(prop.model).stem}_{body}'
                obj.parent = None
                obj.matrix_world = matrix
                collection.objects.link(obj)
                for key, value in import_context.items():
                    obj['sbsp_' + key] = value
                obj['sbsp_schema'] = 1
                obj['sbsp_kind'] = 'prop_occluder'
                obj['sbsp_lightofs'] = -1
                obj['sbsp_prop_index'] = prop.index
                obj['sbsp_prop_model'] = prop.model
                obj['sbsp_prop_skin'] = prop.skin
                obj['sbsp_prop_flags'] = prop.flags
                obj['sbsp_prop_tint'] = list(prop.tint)
                obj['sbsp_prop_extra_flags'] = f'{prop.extra_flags:08x}'
                if directional:
                    obj['sbsp_prop_directional_basis'] = 'black_mesa' if game == 'bms' else 'source'
                obj['sbsp_prop_model_part'] = index
                obj['sbsp_prop_game_directory'] = str(game_directory)
                obj['sbsp_prop_lightmap_size'] = list(prop.lightmap_size)
                obj['sbsp_ppl_face_groups'] = list(record['face_groups'][index])
                if prop.leaves:
                    obj['sbsp_prop_leaves'] = list(prop.leaves)
                obj['sbsp_prop_lighting'] = lighting_name if bgra else ''
                obj[LIGHTING_KEY] = original_attr
                obj[RAW_KEY] = raw_attr
                obj['sbsp_prop_lighting_status'] = lighting_status
                obj['sbsp_prop_lightmap_status'] = ppl_status
                obj['sbsp_prop_lightmap'] = ppl_name if ppl_images else ''
                # Blender ID integer properties are signed 32-bit on this API.
                obj['sbsp_prop_model_checksum'] = f'{mdl.header.checksum & 0xffffffff:08x}'
                for slot, material_id in zip(obj.material_slots, material_ids):
                    selected = material_id
                    if mdl.header.skin_family_count:
                        skin = max(0, prop.skin)
                        if skin < mdl.header.skin_family_count and material_id < mdl.header.skin_reference_count:
                            selected = record['skins'][skin * mdl.header.skin_reference_count + material_id]
                        else:
                            warnings.append(f'Prop {prop.index}: skin/material index unavailable; using model default')
                    if not 0 <= selected < len(mdl.materials):
                        raise ValueError('Invalid MDL skin material index')
                    name = mdl.materials[selected].name
                    slot.link = 'OBJECT'
                    slot.material = models.material(record['names'][name], bgra is not None, cubemap=cubemap)
                if ppl_images:
                    prop_lightmapped |= bool(assign_prop_lightmaps(obj, ppl_images, record['face_groups'][index]))
                # Source's NODRAW bit is used for compile-time/static culling.
                obj.hide_render = bool(prop.flags & 4) if game != 'csgo' else False
                set_prop_preview(obj, getattr(context.scene, 'sbsp_lighting_preview', 'BLENDER'))
            imported += 1
            lit_props += prop_lit
            lightmapped_props += prop_lightmapped
    finally:
        models.cleanup()
        if archive:
            archive.close()
    warnings.extend(models.warnings)
    for warning in warnings:
        print('[Source BSP props] ' + warning)
    summary = dict(total=len(props), imported=imported, vertex_lit=lit_props, lightmapped=lightmapped_props, warnings=warnings)
    print('[Source BSP props] ' + str({key: value for key, value in summary.items() if key != 'warnings'}))
    return summary
