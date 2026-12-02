"""VMT/VTF material loading for imported brush surfaces."""
import json
import zipfile
import bpy

from .vtf_texture import TextureLoader
from .texture_data import material_reference, materials_directory
from ..lightmaps.lightmap_preview import build_material
from ..lighting.skybox_assets import MaterialAssets




def wire_basic_material(material, base, normal=None, lightmap=None, mode='MATERIAL', *, ssbump=None, cache=None,
                        parameters=None, textures=None):
    """Build reusable Blender-lit and original directional-lightmap branches."""
    if parameters is not None:
        material['sbsp_vmt_parameters'] = json.dumps(parameters, sort_keys=True)
    if textures is not None:
        for key in list(material.keys()):
            if key.startswith('sbsp_vmt_texture_'):
                del material[key]
        for name, image in textures.items():
            if image is not None:
                material['sbsp_vmt_texture_' + name.lstrip('$')] = image
    build_material(material, base, normal, lightmap, mode, ssbump=ssbump, cache=cache,
                   parameters=parameters, textures=textures)


# WorldVertexTransition shares the LightmappedGeneric surface inputs, including
# displacement alpha, blend modulation and the second normal/SSBump texture.
_LIGHTMAPPED_SHADERS = {'lightmappedgeneric', 'worldvertextransition'}

# Color textures use the same sRGB/linear conversion as the base texture.
# Masks, blend controls and tangent-space vectors contain data, not colors.
_LIGHTMAPPED_TEXTURE_ROLES = {
    '$basetexture2': 'base',
    '$detail': 'mask',
    '$bumpmap2': 'normal',
    '$bumpmask': 'normal',
    '$envmapmask': 'mask',
    '$selfillummask': 'mask',
    '$blendmodulatetexture': 'mask',
}

# Other brush shaders use the basic fallback graph, but these common Source
# flags still determine transparency and whether their backs should render.
_BASIC_ALPHA_PARAMETERS = (
    '$translucent', '$additive', '$alphatest', '$alphatestreference', '$alpha', '$alpha2',
    '$nocull', '$selfillum', '$basealphaenvmapmask',
)


def object_textures(obj):
    for slot in obj.material_slots:
        if slot.material is not None:
            base = slot.material.get('sbsp_base_image')
            if isinstance(base, bpy.types.Image):
                return base, slot.material.get('sbsp_normal_image')
    return None, None


def _load_texture(assets, loader, reference, role, cache):
    key = (material_reference(reference, '.vtf').casefold(), role)
    if key in cache:
        return cache[key]
    asset = assets.find(reference, '.vtf', cache_data=False)
    if asset is None:
        raise FileNotFoundError(f'{reference}.vtf')
    image = loader.load_bytes(asset.data, asset.source, role)
    cache[key] = image
    return image


def _load_cubemap(assets, loader, reference, cache):
    name = material_reference(reference, '.vtf')
    key = name.casefold()
    if key in cache:
        return cache[key]
    candidates = [name]
    if getattr(assets.document, 'mode', '') == 'HDR' and not name.lower().endswith('.hdr.vtf'):
        candidates.insert(0, name[:-4] + '.hdr.vtf')
    errors = []
    for candidate in candidates:
        try:
            asset = assets.find(candidate, '.vtf', cache_data=False)
            if asset is not None:
                cache[key] = loader.load_cubemap_bytes(asset.data, asset.source)
                return cache[key]
        except (ValueError, OSError, RuntimeError, KeyError, TypeError, AttributeError, zipfile.BadZipFile) as error:
            errors.append(f'{candidate}: {error}')
    if errors:
        raise ValueError('; '.join(errors))
    raise FileNotFoundError(name)


def assign_vmt_textures_to_objects(material_folder, objects=None, *, document=None, mount=None):
    """Assign this import only, cache VMTs/images, and report recoverable misses."""
    root = materials_directory(material_folder)
    assets = MaterialAssets(document, material_folder, mount=mount)
    try:
        return _assign_vmt_textures_to_objects(root, assets, objects)
    finally:
        assets.close()


def _assign_vmt_textures_to_objects(root, assets, objects):
    loader = TextureLoader()
    objects = list(bpy.context.selected_objects if objects is None else objects)
    cache, wired, warnings, texture_cache, cubemap_cache = {}, {}, [], {}, {}
    assigned = 0
    coefficient_cache = {}
    for obj in objects:
        name = obj.get('vmt_name', '')
        if obj.type != 'MESH' or not name or obj.get('sbsp_sky'):
            continue
        key = name.replace('\\', '/').lower()
        if key not in cache:
            try:
                shader, values = assets.material(name)
                lightmapped = shader in _LIGHTMAPPED_SHADERS
                water = shader == 'water'
                reflective = shader == 'lightmappedreflective'
                refract = shader == 'refract'
                solid_energy = shader == 'solidenergy'
                base_name = values.get('$basetexture')
                bump_name = (values.get('$normalmap', 'dev/water_normal') if water or reflective
                             else values.get('$normalmap') if refract
                             else values.get('$bumpmap'))
                if not isinstance(base_name, str) and not lightmapped and not water and not reflective and not refract:
                    raise ValueError('No root $basetexture')
                base = None
                if isinstance(base_name, str):
                    try:
                        base = _load_texture(assets, loader, base_name, 'base', texture_cache)
                    except (ValueError, OSError, RuntimeError, KeyError, TypeError, AttributeError, zipfile.BadZipFile) as error:
                        if not refract:
                            raise
                        warnings.append(f'{name} $basetexture: {error}; using transparent refraction approximation')
                normal = None
                ssbump_image = None
                is_ssbump = str(values.get('$ssbump', '0')) == '1'
                if isinstance(bump_name, str):
                    try:
                        image = _load_texture(assets, loader, bump_name, 'ssbump' if is_ssbump else 'normal', texture_cache)
                        if is_ssbump:
                            ssbump_image = image
                        else:
                            normal = image
                    except (ValueError, OSError, RuntimeError, KeyError, TypeError, AttributeError, zipfile.BadZipFile) as error:
                        warnings.append(f'{name} bumpmap: {error}')
                textures = {}
                if base is not None:
                    textures['$basetexture'] = base
                if normal is not None or ssbump_image is not None:
                    textures['$bumpmap'] = normal or ssbump_image
                if refract and isinstance(values.get('$refracttinttexture'), str):
                    try:
                        textures['$refracttinttexture'] = _load_texture(
                            assets, loader, values['$refracttinttexture'], 'base', texture_cache)
                    except (ValueError, OSError, RuntimeError, KeyError, TypeError, AttributeError, zipfile.BadZipFile) as error:
                        warnings.append(f'{name} $refracttinttexture: {error}')
                if solid_energy:
                    for parameter in ('$flowmap', '$flowbounds', '$flow_noise_texture'):
                        reference = values.get(parameter)
                        if isinstance(reference, str) and reference.strip():
                            try:
                                textures[parameter] = _load_texture(assets, loader, reference, 'mask', texture_cache)
                            except (ValueError, OSError, RuntimeError, KeyError, TypeError, AttributeError, zipfile.BadZipFile) as error:
                                warnings.append(f'{name} {parameter}: {error}')
                if lightmapped:
                    for parameter, role in _LIGHTMAPPED_TEXTURE_ROLES.items():
                        reference = values.get(parameter)
                        if not isinstance(reference, str) or not reference.strip():
                            continue
                        if parameter == '$bumpmap2' and is_ssbump:
                            role = 'ssbump'
                        if parameter == '$detail':
                            # The DX9 shader samples mode 1 in sRGB; mode 0 and
                            # the other combine modes use unconverted values.
                            try:
                                if int(float(values.get('$detailblendmode', '0'))) == 1:
                                    role = 'base'
                            except (ValueError, TypeError, OverflowError):
                                pass
                        try:
                            textures[parameter] = _load_texture(assets, loader, reference, role, texture_cache)
                        except (ValueError, OSError, RuntimeError, KeyError, TypeError, AttributeError, zipfile.BadZipFile) as error:
                            warnings.append(f'{name} {parameter}: {error}')
                    environment = values.get('$envmap')
                    if (isinstance(environment, str) and environment.strip() and
                            environment.strip().casefold() != 'env_cubemap'):
                        try:
                            faces = _load_cubemap(assets, loader, environment, cubemap_cache)
                            textures.update({f'$envmap_face{i}': image for i, image in enumerate(faces)})
                        except (ValueError, OSError, RuntimeError, KeyError, TypeError, AttributeError, zipfile.BadZipFile) as error:
                            warnings.append(f'{name} $envmap: {error}; using scene reflections')
                if lightmapped:
                    unsupported = []
                    checks = [('$seamless_scale', 0), ('$softedges', 0), ('$outline', 0)]
                    if '$envmap_face0' not in textures:
                        checks.extend((('$envmapcontrast', 0), ('$envmapsaturation', 1)))
                    for parameter, default in checks:
                        try:
                            if parameter in values and float(values[parameter]) != default:
                                unsupported.append(parameter)
                        except (TypeError, ValueError):
                            unsupported.append(parameter)
                    if values.get('$lightwarptexture'):
                        unsupported.append('$lightwarptexture')
                    if unsupported:
                        warnings.append(f"{name}: unsupported shader parameters: {', '.join(unsupported)}")
                cache[key] = (shader, base, normal, ssbump_image,
                              values if lightmapped or water or reflective or refract or solid_energy or shader == 'unlitgeneric' else
                              {key: values[key] for key in _BASIC_ALPHA_PARAMETERS if key in values}, textures)
            except (ValueError, OSError, RuntimeError, KeyError, TypeError, AttributeError, zipfile.BadZipFile) as error:
                warnings.append(f'{name}: {error}')
                cache[key] = None
        if cache[key] is None:
            continue
        shader, base, normal, ssbump_image, values, textures = cache[key]
        for slot in obj.material_slots:
            material = slot.material
            if material is None:
                continue
            # Older imports can share a generic occluder material. Split it by
            # VMT before assigning so different textures do not overwrite it.
            material_key = (material.as_pointer(), key)
            if material_key not in wired:
                material_name = material.get('sbsp_vmt_name', '').replace('\\', '/').lower()
                if material.get('sbsp_schema') != 1 and material_name != key:
                    material = material.copy()
                lightmaps = [node.image for node in material.node_tree.nodes
                             if node.type == 'TEX_IMAGE' and node.image
                             and node.image.get('sbsp_role') == 'base'
                             and node.image.get('sbsp_style_slot') == 0]
                if shader == 'water':
                    from ..materials.water_material import build_water_material
                    build_water_material(material, values, normal=normal, base=base)
                elif shader == 'lightmappedreflective':
                    from ..materials.reflective_material import build_reflective_material
                    build_reflective_material(material, values, normal=normal, base=base)
                elif shader == 'refract':
                    from ..materials.refract_material import build_refract_material
                    build_refract_material(material, values, normal=normal, base=base, textures=textures)
                elif shader == 'solidenergy':
                    from ..materials.solid_energy_material import build_solid_energy
                    build_solid_energy(material, values, base, textures)
                    material['sbsp_brush_unlit_material'] = True
                    if 'sbsp_prop_unlit' in material:
                        del material['sbsp_prop_unlit']
                elif shader == 'unlitgeneric':
                    from ..materials.prop_material import build_prop_material
                    build_prop_material(material, base, normal, shader=shader, parameters=values)
                    material['sbsp_brush_unlit_material'] = True
                    for prop_key in ('sbsp_prop_material', 'sbsp_prop_unlit'):
                        if prop_key in material:
                            del material[prop_key]
                else:
                    wire_basic_material(material, base, normal, lightmaps[0] if lightmaps else None,
                                        ssbump=ssbump_image, cache=coefficient_cache,
                                        parameters=values, textures=textures)
                material['sbsp_vmt_name'] = name
                material['sbsp_vmt_shader'] = shader
                material['sbsp_materials_root'] = str(root)
                wired[material_key] = material
            slot.material = wired[material_key]
        assigned += 1
    summary = {'objects': assigned, 'materials': len(cache), 'dds': loader.dds_count,
               'decoded': loader.fallback_count, 'warnings': warnings}
    for warning in warnings:
        print('[Source BSP textures] ' + warning)
    print('[Source BSP textures] ' + str({k: v for k, v in summary.items() if k != 'warnings'}))
    return summary
