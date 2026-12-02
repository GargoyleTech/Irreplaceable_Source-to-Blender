"""Scene lighting switch and Source RNM display, independent of bake/export data."""
import hashlib
import json

import bpy

from ..materials import lmg_material as lmg
from ..lighting import cubemap_nodes
from ..materials.texture_proxies import clear_proxy_drivers
from .color_management import (SCENE_LINEAR_ENCODING, set_scene_linear_image, working_space,
                               scene_linear_pixels_to_source, source_pixels_to_scene_linear)
from .lightmap_data import RNM_BASIS, remapped_uv_transform
from .lightmap_atlas import (ATLAS_KIND, BAKED_ATLAS_KIND, AtlasRegion, original_images,
                            display_image, preview_matches)


SCHEMA = 1
LIGHTING_PROPERTY = 'sbsp_use_game_lightmaps'
_ACTIVE_BAKE_SCENES = set()
IDENTITY = ('sbsp_import_id', 'sbsp_source_sha256', 'sbsp_lighting_mode',
            'sbsp_lightofs', 'sbsp_style_slot', 'sbsp_style_id', 'sbsp_kind')


def is_bake_active(scene):
    return scene.as_pointer() in _ACTIVE_BAKE_SCENES


def set_bake_active(scene, active):
    # Runtime state must not leave a locked selector in a saved blend.
    if active:
        _ACTIVE_BAKE_SCENES.add(scene.as_pointer())
    else:
        _ACTIVE_BAKE_SCENES.discard(scene.as_pointer())


def original_image_index():
    result = {}
    for image in original_images():
        key = tuple(image.get(k) for k in IDENTITY[:-1]) + (image.get('sbsp_role'),)
        result.setdefault(key, []).append(image)
    # Page-level directional coefficients are shared by every material using
    # that atlas page, while object lookups above retain per-face identities.
    for image in bpy.data.images:
        if image.get('sbsp_kind') == ATLAS_KIND:
            key = tuple(image.get(k) for k in IDENTITY[:-1]) + (image.get('sbsp_role'),)
            result.setdefault(key, []).append(image)
    return result


def original_for_object(obj, index):
    key = tuple(obj.get(k) for k in IDENTITY[:-1]) + ('base',)
    images = index.get(key, ())
    return images[0] if len(images) == 1 else None


def directional_images(base, index=None):
    """Complete matching sets only; never substitute another import or bake job."""
    base = display_image(base)
    if base is None or base.get('sbsp_schema') != 1 or base.get('sbsp_units') != 'rgbexp32_normalized_255':
        return None
    if base.get('sbsp_kind') in ('baked', BAKED_ATLAS_KIND) and base.get('sbsp_job_state') != 'complete':
        return None
    identity = tuple(base.get(key) for key in IDENTITY)
    found = {}
    if index is not None and base.get('sbsp_kind') in ('original', ATLAS_KIND):
        key = tuple(base.get(k) for k in IDENTITY[:-1])
        candidates = [image for role in ('rnm0', 'rnm1', 'rnm2') for image in index.get(key + (role,), ())]
    else:
        candidates = bpy.data.images
    for image in candidates:
        role = image.get('sbsp_role')
        if role not in ('rnm0', 'rnm1', 'rnm2') or tuple(image.get(key) for key in IDENTITY) != identity:
            continue
        if base.get('sbsp_kind') in ('baked', BAKED_ATLAS_KIND) and (
                image.get('sbsp_job_id') != base.get('sbsp_job_id') or image.get('sbsp_job_state') != 'complete'):
            continue
        if role in found or tuple(image.size) != tuple(base.size) or not image.is_float:
            return None
        if image.get('sbsp_flip_v') != base.get('sbsp_flip_v'):
            return None
        found[role] = image
    return tuple(found[role] for role in ('rnm0', 'rnm1', 'rnm2')) if len(found) == 3 else None


def corrected_coefficients(base, directions, cache=None):
    """Build display-only linear RNM coefficients (C_i = Q_i * base / mean(Q)) in Rec.709."""
    import numpy as np
    if cache is None:
        cache = {}
    key = base.as_pointer()
    if key in cache:
        return cache[key]
    width, height = base.size
    arrays = []
    digest = hashlib.sha256(json.dumps((SCHEMA, SCENE_LINEAR_ENCODING, working_space(),
                                      tuple(base.get(k) for k in IDENTITY))).encode())
    for image in (base, *directions):
        pixels = np.empty(width * height * 4, np.float32)
        image.pixels.foreach_get(pixels)
        # Changing to a smaller working gamut can produce signed RGB values.
        # Keep them for display; only Source export clips unrepresentable colors.
        if not np.isfinite(pixels).all():
            raise ValueError('RNM lightmap pixels must be finite')
        digest.update(pixels.tobytes())
        # The per-channel base/mean correction belongs in Source's RGB basis;
        # its component-wise division does not commute with a gamut transform.
        arrays.append(scene_linear_pixels_to_source(pixels).reshape(-1, 4))
    signature = digest.hexdigest()
    if 'image_index' not in cache:
        cache['image_index'] = {}
        for image in bpy.data.images:
            saved_signature = image.get('sbsp_preview_rnm_signature')
            if saved_signature:
                cache['image_index'].setdefault(saved_signature, {})[image.get('sbsp_preview_rnm_role')] = image
    existing = cache['image_index'].get(signature, {})
    if all(role in existing for role in range(3)):
        cache[key] = tuple(existing[role] for role in range(3))
        return cache[key]
    mean = sum(a[:, :3].astype(np.float64) for a in arrays[1:]) / 3.0
    scale = np.divide(arrays[0][:, :3], mean, out=np.zeros_like(mean), where=mean != 0)
    coefficients = []
    try:
        for role in range(3):
            pixels = np.ones((width * height, 4), np.float32)
            corrected = arrays[role+1][:, :3] * scale
            if not np.isfinite(corrected).all() or (np.abs(corrected) > np.finfo(np.float32).max).any():
                raise ValueError('RNM coefficients exceed the float image display range')
            pixels[:, :3] = corrected
            image = bpy.data.images.new(f'Source RNM display {role} {signature[:8]}',
                                        width=width, height=height, alpha=True, float_buffer=True,
                                        is_data=True)
            set_scene_linear_image(image)
            coefficients.append(image)
            image.pixels.foreach_set(source_pixels_to_scene_linear(pixels.ravel()))
            image.update()
            image.pack()
            image['sbsp_kind'] = 'preview_rnm'
            image['sbsp_preview_rnm_signature'] = signature
            image['sbsp_preview_rnm_role'] = role
    except Exception:
        for image in coefficients:
            bpy.data.images.remove(image)
        raise
    cache[key] = tuple(coefficients)
    cache['image_index'][signature] = dict(enumerate(coefficients))
    return cache[key]


def _vector(nodes, links, operation, a, b=None):
    node = nodes.new('ShaderNodeVectorMath'); node.operation = operation
    if hasattr(a, 'is_output'):
        links.new(a, node.inputs[0])
    else:
        node.inputs[0].default_value = a
    if b is not None:
        socket = node.inputs['Scale'] if operation == 'SCALE' else node.inputs[1]
        if hasattr(b, 'is_output'):
            links.new(b, socket)
        else:
            socket.default_value = b
    return node.outputs['Value'] if operation == 'DOT_PRODUCT' else node.outputs['Vector']


def _math(nodes, links, operation, a, b):
    node = nodes.new('ShaderNodeMath'); node.operation = operation
    for socket, value in zip(node.inputs, (a, b)):
        if hasattr(value, 'is_output'):
            links.new(value, socket)
        else:
            socket.default_value = value
    return node.outputs[0]


def image_node(nodes, links, uv, image, name, position, vector=None):
    node = nodes.new('ShaderNodeTexImage'); node.image = image
    node.name = node.label = name; node.location = position
    links.new(vector if vector is not None else uv.outputs['UV'], node.inputs['Vector'])
    return node


def _rnm_group(ssbump, basis='source'):
    for group in bpy.data.node_groups:
        if (group.get('sbsp_rnm_group_schema') == SCHEMA and group.get('sbsp_rnm_ssbump') == ssbump
                and group.get('sbsp_rnm_basis', 'source') == basis):
            return group
    group = bpy.data.node_groups.new('Source SSBump Lighting' if ssbump else 'Source RNM Lighting', 'ShaderNodeTree')
    group['sbsp_rnm_group_schema'] = SCHEMA; group['sbsp_rnm_ssbump'] = ssbump
    group['sbsp_rnm_basis'] = basis
    group.interface.new_socket(name='Bump color', in_out='INPUT', socket_type='NodeSocketColor')
    for i in range(3):
        group.interface.new_socket(name=f'Coefficient {i}', in_out='INPUT', socket_type='NodeSocketColor')
    group.interface.new_socket(name='Lighting', in_out='OUTPUT', socket_type='NodeSocketColor')
    group.interface.new_socket(name='Normal color', in_out='OUTPUT', socket_type='NodeSocketColor')
    nodes, links = group.nodes, group.links
    inputs = nodes.new('NodeGroupInput'); output = nodes.new('NodeGroupOutput')
    color = inputs.outputs['Bump color']
    if ssbump:
        separate = nodes.new('ShaderNodeSeparateColor')
        links.new(color, separate.inputs['Color'])
        weights = list(separate.outputs)[:3]
    else:
        tangent_normal = _vector(nodes, links, 'ADD', _vector(nodes, links, 'SCALE', color, 2.0), (-1, -1, -1))
        weights = []
        vectors = (((0.0, 0.81649661064147949, 0.57735025882720947),
                    (-0.70710676908493042, -0.40824821591377258, 0.57735025882720947),
                    (0.70710676908493042, -0.40824821591377258, 0.57735025882720947))
                   if basis == 'black_mesa' else RNM_BASIS)
        for vector in vectors:
            dot = _vector(nodes, links, 'DOT_PRODUCT', tangent_normal, vector)
            clamped = _math(nodes, links, 'MINIMUM', _math(nodes, links, 'MAXIMUM', dot, 0.0), 1.0)
            weights.append(_math(nodes, links, 'MULTIPLY', clamped, clamped))
        denominator = _math(nodes, links, 'MAXIMUM', _math(nodes, links, 'ADD',
                            _math(nodes, links, 'ADD', weights[0], weights[1]), weights[2]), 1e-20)
        weights = [_math(nodes, links, 'DIVIDE', weight, denominator) for weight in weights]
    terms = []
    for role in range(3):
        terms.append(_vector(nodes, links, 'SCALE', inputs.outputs[f'Coefficient {role}'], weights[role]))
    lighting = _vector(nodes, links, 'ADD', _vector(nodes, links, 'ADD', terms[0], terms[1]), terms[2])
    links.new(lighting, output.inputs['Lighting'])
    normal_color = _normal_color_from_ssbump(nodes, links, color) if ssbump else color
    links.new(normal_color, output.inputs['Normal color'])
    # Lay out the shared math once; face materials retain a compact group node.
    columns = {inputs: 0}
    remaining = set(nodes) - {inputs}
    while remaining:
        ready = [node for node in remaining if all(link.from_node in columns for link in links if link.to_node == node)]
        if not ready:
            break
        for node in ready:
            columns[node] = 1 + max((columns[link.from_node] for link in links if link.to_node == node), default=0)
            remaining.remove(node)
    rows = {}
    for node in nodes:
        column = columns.get(node, 0); row = rows.get(column, 0); rows[column] = row+1
        node.location = (column*230, -row*170)
    return group


def _rnm_node(nodes, links, color, ssbump):
    node = nodes.new('ShaderNodeGroup'); node.node_tree = _rnm_group(ssbump)
    node.name = 'Source directional lightmaps'; node.location = (-150, -600)
    links.new(color, node.inputs['Bump color'])
    return node


def _rnm_lighting(nodes, links, color, coefficients, uv, ssbump, group_node=None, vector=None):
    group_node = group_node or _rnm_node(nodes, links, color, ssbump)
    for role, image in enumerate(coefficients):
        texture = image_node(nodes, links, uv, image, f'Source RNM {role}', (-650, -700-role*250), vector)
        texture.extension = 'EXTEND'
        links.new(texture.outputs['Color'], group_node.inputs[f'Coefficient {role}'])
    return group_node.outputs['Lighting']


def _normal_color_from_ssbump(nodes, links, color):
    separate = nodes.new('ShaderNodeSeparateColor'); links.new(color, separate.inputs['Color'])
    terms = [_vector(nodes, links, 'SCALE', basis, separate.outputs[i]) for i, basis in enumerate(RNM_BASIS)]
    summed = _vector(nodes, links, 'ADD', _vector(nodes, links, 'ADD', terms[0], terms[1]), terms[2])
    unit = _vector(nodes, links, 'NORMALIZE', summed)
    return _vector(nodes, links, 'ADD', _vector(nodes, links, 'SCALE', unit, 0.5), (0.5, 0.5, 0.5))


def ensure_material_lighting_control(material):
    """Bind the owned shader switch to a material property, including old graphs."""
    tree = material.node_tree
    switch = tree.nodes.get('Use lightmap preview') if tree else None
    if LIGHTING_PROPERTY not in material:
        # Preserve the displayed mode when attaching to an existing material.
        material[LIGHTING_PROPERTY] = bool(switch and switch.outputs[0].default_value >= 0.5)
        material.id_properties_ui(LIGHTING_PROPERTY).update(
            default=False,
            description='Use game lightmaps instead of Blender lighting when lightmap data is available')
    if switch is None:
        return
    socket = switch.outputs[0]
    data_path = socket.path_from_id('default_value')
    curve = tree.animation_data.drivers.find(data_path) if tree.animation_data else None
    property_path = f'["{LIGHTING_PROPERTY}"]'
    if curve is not None:
        driver = curve.driver
        variables = driver.variables
        if (driver.type == 'AVERAGE' and len(variables) == 1
                and variables[0].type == 'SINGLE_PROP'
                and variables[0].targets[0].id == material
                and variables[0].targets[0].data_path == property_path):
            return
    else:
        curve = socket.driver_add('default_value')
    driver = curve.driver
    driver.type = 'AVERAGE'
    for variable in list(driver.variables):
        driver.variables.remove(variable)
    variable = driver.variables.new()
    variable.name = 'use_game_lightmaps'
    variable.type = 'SINGLE_PROP'
    target = variable.targets[0]
    target.id_type = 'MATERIAL'
    target.id = material
    target.data_path = property_path


def set_material_lighting(material, use_game_lightmaps):
    """The material property is the control; the driver evaluates the shader."""
    ensure_material_lighting_control(material)
    material[LIGHTING_PROPERTY] = bool(use_game_lightmaps)
    material.update_tag()


def build_material(material, base=None, normal=None, lightmap=None, mode='MATERIAL', *, ssbump=None, cache=None,
                   parameters=None, textures=None, model_projection=False):
    """Build both lighting paths with a mix driven by the material property."""
    if cache is None:
        cache = {}
    if parameters is None:
        try:
            parameters = json.loads(material.get('sbsp_vmt_parameters', '{}'))
        except (ValueError, TypeError):
            parameters = {}
    else:
        material['sbsp_vmt_parameters'] = json.dumps(parameters, sort_keys=True)
    if textures is None:
        textures = {'$' + key[len('sbsp_vmt_texture_'):]: material[key]
                    for key in material.keys() if key.startswith('sbsp_vmt_texture_')}
    else:
        for key in list(material.keys()):
            if key.startswith('sbsp_vmt_texture_'):
                del material[key]
        for key, image in textures.items():
            if image is not None:
                material['sbsp_vmt_texture_' + key.lstrip('$')] = image
    region = lightmap if isinstance(lightmap, AtlasRegion) else None
    if region is not None:
        material['sbsp_bump_lit'] = lightmap.get('sbsp_bump_lit', False)
        lightmap = lightmap.image
    for key, image in (('sbsp_base_image', base), ('sbsp_normal_image', normal),
                       ('sbsp_ssbump_image', ssbump), ('sbsp_preview_lightmap', lightmap)):
        if image is not None:
            material[key] = image
        elif key in material:
            del material[key]
    nodes, links = material.node_tree.nodes, material.node_tree.links
    old_switch = nodes.get('Use lightmap preview')
    if old_switch and material.node_tree.animation_data:
        old_switch.outputs[0].driver_remove('default_value')
    clear_proxy_drivers(nodes)
    nodes.clear()
    uv = nodes.new('ShaderNodeUVMap'); uv.uv_map = 'material'; uv.location = (-1000, 100)
    albedo, alpha, bump_color, bump_texture, bump_alpha, blend = lmg.surface_inputs(
        nodes, links, uv, base, normal, ssbump, parameters, textures, model_projection=model_projection)
    diffuse = nodes.new('ShaderNodeBsdfDiffuse'); diffuse.name = 'Source basic diffuse'
    diffuse.location = (200, 250); diffuse.inputs['Color'].default_value = (0.5, 0.5, 0.5, 1)
    lmg._set(links, diffuse.inputs['Color'], albedo)
    bump_group = None
    normal_output = None
    if bump_color is not None:
        if ssbump:
            bump_group = _rnm_node(nodes, links, bump_color, True)
            decoded_color = bump_group.outputs['Normal color']
        else:
            decoded_color = bump_color
        decoder = nodes.new('ShaderNodeNormalMap'); decoder.name = 'Source tangent normal'
        decoder.uv_map = 'material'; decoder.location = (-100, 50)
        if hasattr(decoder, 'convention'):
            decoder.convention = 'DIRECTX'
        else:
            invert = nodes.new('ShaderNodeRGBCurve'); invert.label = 'DirectX normal: invert green'
            invert.mapping.curves[1].points[0].location = (0, 1)
            invert.mapping.curves[1].points[1].location = (1, 0)
            invert.mapping.update(); links.new(decoded_color, invert.inputs['Color'])
            decoded_color = invert.outputs['Color']
        links.new(decoded_color, decoder.inputs['Color']); normal_output = decoder.outputs['Normal']
        if not lmg.number(parameters, '$nodiffusebumplighting'):
            links.new(normal_output, diffuse.inputs['Normal'])
    surface = diffuse.outputs[0]
    reflection = None
    emissive = None
    mask = None
    cube_faces = [textures.get(f'$envmap_face{i}') for i in range(6)]
    has_cubemap = all(cube_faces)
    if parameters.get('$envmap') and (has_cubemap or not model_projection):
        reflection_color = lmg.shader_color(parameters, '$envmaptint')
        base_alpha_phong = lmg.number(parameters, '$basemapalphaphongmask') == 1
        skin_shader = model_projection and lmg.number(parameters, '$phong') and (
            bump_texture is not None or base_alpha_phong or parameters.get('$lightwarptexture'))
        reflection_normal = normal_output
        envmask = textures.get('$envmapmask')
        if skin_shader:
            # skin_ps20b uses base alpha directly unless the normal-alpha flag
            # selects the Phong mask. Local Phong boost is a separate term.
            strength = alpha
            invert_mask = bool(lmg.number(parameters, '$invertphongmask'))
            if lmg.number(parameters, '$normalmapalphaenvmapmask'):
                if lmg.number(parameters, '$selfillum') and lmg.number(parameters, '$selfillumfresnel'):
                    strength = float(invert_mask)
                elif not base_alpha_phong:
                    strength = bump_alpha
            if invert_mask:
                strength = lmg.math_node(nodes, links, 'SUBTRACT', 1, strength)
            reflection_color = _vector(nodes, links, 'SCALE', reflection_color[:3], strength)
            reflection_color.node.label = 'Source Phong cubemap mask'
            if base_alpha_phong:
                reflection_normal = None  # Skin uses a flat tangent-space normal in this mode.
        elif envmask:
            mask = lmg.texture(nodes, links, uv, envmask, '$envmapmask', parameters, '$envmapmasktransform')
            reflection_color = lmg.mix_color(nodes, links, 'MULTIPLY', reflection_color, mask.outputs['Color'], name='$envmapmask tint')
        elif lmg.number(parameters, '$basealphaenvmapmask'):
            reflection_color = _vector(nodes, links, 'SCALE', reflection_color[:3] if isinstance(reflection_color, tuple) else reflection_color, lmg.math_node(nodes, links, 'SUBTRACT', 1, alpha))
        elif lmg.number(parameters, '$normalmapalphaenvmapmask') and bump_texture:
            reflection_color = _vector(nodes, links, 'SCALE', reflection_color[:3] if isinstance(reflection_color, tuple) else reflection_color, bump_alpha)
        no_env1 = bool(lmg.number(parameters, '$basetexturenoenvmap'))
        no_env2 = bool(lmg.number(parameters, '$basetexture2noenvmap'))
        if no_env1 or no_env2:
            strength = (1.0 - float(no_env1)) if '$basetexture2' not in textures else lmg.math_node(
                nodes, links, 'ADD', 1.0-float(no_env1),
                lmg.math_node(nodes, links, 'MULTIPLY', float(no_env1)-float(no_env2), blend))
            reflection_color = _vector(nodes, links, 'SCALE', reflection_color[:3] if isinstance(reflection_color, tuple) else reflection_color, strength)
        if has_cubemap:
            geometry = nodes.new('ShaderNodeNewGeometry')
            incoming = _vector(nodes, links, 'SCALE', geometry.outputs['Incoming'], -1.0)
            direction = _vector(nodes, links, 'REFLECT', incoming,
                                reflection_normal if reflection_normal is not None else geometry.outputs['Normal'])
            cube = nodes.new('ShaderNodeGroup'); cube.name = 'Source cubemap'
            cube.node_tree = cubemap_nodes.cubemap_group(cube_faces)
            links.new(direction, cube.inputs['Direction'])
            reflection_color = _vector(nodes, links, 'MULTIPLY', cube.outputs['Color'],
                                       reflection_color[:3] if isinstance(reflection_color, tuple) else reflection_color)
            # Source adjusts the sampled, masked and tinted cubemap, not the
            # tint by itself: lerp(rgb, rgb*rgb, contrast), then saturation.
            contrast = 0 if skin_shader else lmg.number(parameters, '$envmapcontrast', 0)
            if contrast:
                squared = _vector(nodes, links, 'MULTIPLY', reflection_color, reflection_color)
                if contrast == 1:
                    reflection_color = squared
                else:
                    reflection_color = _vector(nodes, links, 'ADD',
                        _vector(nodes, links, 'SCALE', reflection_color, 1 - contrast),
                        _vector(nodes, links, 'SCALE', squared, contrast))
                reflection_color.node.label = '$envmapcontrast'
            saturation = 1 if skin_shader else lmg.number(parameters, '$envmapsaturation', 1)
            if saturation != 1:
                luminance = _vector(nodes, links, 'DOT_PRODUCT', reflection_color, (0.299, 0.587, 0.114))
                gray = nodes.new('ShaderNodeCombineXYZ')
                for component in ('X', 'Y', 'Z'):
                    links.new(luminance, gray.inputs[component])
                reflection_color = _vector(nodes, links, 'ADD',
                    _vector(nodes, links, 'SCALE', gray.outputs['Vector'], 1 - saturation),
                    _vector(nodes, links, 'SCALE', reflection_color, saturation))
                reflection_color.node.label = '$envmapsaturation'
            reflection = nodes.new('ShaderNodeEmission')
        else:
            # Brush previews can approximate an unresolved cubemap with scene reflections.
            reflection = nodes.new('ShaderNodeBsdfGlossy')
            reflection.inputs['Roughness'].default_value = 0.0
        reflection.name = '$envmap'
        env_fresnel = lmg.number(parameters, '$envmapfresnel') if skin_shader else 0
        if env_fresnel:
            geometry = nodes.new('ShaderNodeNewGeometry')
            dot = _vector(nodes, links, 'DOT_PRODUCT',
                          reflection_normal if reflection_normal is not None else geometry.outputs['Normal'],
                          geometry.outputs['Incoming'])
            facing = lmg.math_node(nodes, links, 'MINIMUM', lmg.math_node(nodes, links, 'MAXIMUM', dot, 0), 1)
            edge = lmg.math_node(nodes, links, 'POWER', lmg.math_node(nodes, links, 'SUBTRACT', 1, facing), 2)
            lo, mid, hi = lmg.shader_vector(parameters, '$phongfresnelranges', (0, .5, 1))
            low_width = lmg.math_node(nodes, links, 'SUBTRACT', mid, lo)
            high_width = lmg.math_node(nodes, links, 'SUBTRACT', hi, mid)
            low = lmg.math_node(nodes, links, 'ADD', lo, lmg.math_node(nodes, links, 'MULTIPLY', low_width,
                lmg.math_node(nodes, links, 'MULTIPLY', edge, 2)))
            high = lmg.math_node(nodes, links, 'ADD', mid, lmg.math_node(nodes, links, 'MULTIPLY', high_width,
                lmg.math_node(nodes, links, 'SUBTRACT', lmg.math_node(nodes, links, 'MULTIPLY', edge, 2), 1)))
            fresnel = lmg.math_node(nodes, links, 'ADD', low, lmg.math_node(nodes, links, 'MULTIPLY',
                lmg.math_node(nodes, links, 'SUBTRACT', high, low), lmg.math_node(nodes, links, 'GREATER_THAN', edge, .5)))
            fresnel = lmg.math_node(nodes, links, 'ADD', 1 - env_fresnel,
                                    lmg.math_node(nodes, links, 'MULTIPLY', env_fresnel, fresnel))
            reflection_color = _vector(nodes, links, 'SCALE', reflection_color[:3] if isinstance(reflection_color, tuple) else reflection_color, fresnel)
            reflection_color.node.label = '$envmapfresnel'
        fresnel_base = lmg.number(parameters, '$fresnelreflection', 1.0)
        if fresnel_base != 1.0 and not skin_shader:
            geometry = nodes.new('ShaderNodeNewGeometry')
            dot = _vector(nodes, links, 'DOT_PRODUCT',
                          normal_output if normal_output is not None else geometry.outputs['Normal'],
                          geometry.outputs['Incoming'])
            facing = lmg.math_node(nodes, links, 'ABSOLUTE', dot, 0)
            edge = lmg.math_node(nodes, links, 'POWER', lmg.math_node(nodes, links, 'SUBTRACT', 1, facing), 5)
            fresnel = lmg.math_node(nodes, links, 'ADD', fresnel_base, lmg.math_node(nodes, links, 'MULTIPLY', 1-fresnel_base, edge))
            reflection_color = _vector(nodes, links, 'SCALE', reflection_color[:3] if isinstance(reflection_color, tuple) else reflection_color, fresnel)
        lmg._set(links, reflection.inputs['Color'], reflection_color)
        if has_cubemap:
            lmg.camera_only_emission(nodes, links, reflection)
        if normal_output is not None and not has_cubemap:
            links.new(normal_output, reflection.inputs['Normal'])
        add = nodes.new('ShaderNodeAddShader'); add.name = 'Source environment reflection'
        links.new(surface, add.inputs[0]); links.new(reflection.outputs[0], add.inputs[1]); surface = add.outputs[0]
    if lmg.number(parameters, '$selfillum'):
        glow = nodes.new('ShaderNodeEmission'); glow.name = '$selfillum'
        emissive = lmg.mix_color(nodes, links, 'MULTIPLY', albedo, lmg.shader_color(parameters, '$selfillumtint'), name='$selfillumtint')
        lmg._set(links, glow.inputs['Color'], emissive)
        mask = alpha
        if lmg.number(parameters, '$selfillumfresnel'):
            # The SDK uses the interpolated vertex normal, not the normal map.
            low, high, exponent = lmg.shader_vector(parameters, '$selfillumfresnelminmaxexp', (0, 1, 1))
            geometry = nodes.new('ShaderNodeNewGeometry'); geometry.name = '$selfillumfresnel geometry'
            facing = nodes.new('ShaderNodeVectorMath'); facing.operation = 'DOT_PRODUCT'
            facing.name = '$selfillumfresnel facing'
            links.new(geometry.outputs['Normal'], facing.inputs[0])
            links.new(geometry.outputs['Incoming'], facing.inputs[1])
            cosine = lmg.math_node(nodes, links, 'MINIMUM',
                                   lmg.math_node(nodes, links, 'MAXIMUM', facing.outputs['Value'], 0), 1)
            dynamic_brightness = hasattr(low, 'is_output') or hasattr(high, 'is_output')
            bias = (lmg.math_node(nodes, links, 'DIVIDE', low, high)
                    if dynamic_brightness else low / high if high else 0)
            scale = lmg.math_node(nodes, links, 'SUBTRACT', 1, bias) if dynamic_brightness else 1 - bias
            angle = lmg.math_node(nodes, links, 'ADD',
                                  lmg.math_node(nodes, links, 'MULTIPLY',
                                      lmg.math_node(nodes, links, 'POWER', cosine, exponent), scale), bias)
            angle = lmg.math_node(nodes, links, 'MINIMUM', lmg.math_node(nodes, links, 'MAXIMUM', angle, 0), 1)
            mask = lmg.math_node(nodes, links, 'MULTIPLY', alpha, angle)
            brightness = high if hasattr(high, 'is_output') else (high, high, high, 1)
            emissive = lmg.mix_color(nodes, links, 'MULTIPLY', emissive, brightness,
                                     name='$selfillumfresnel brightness')
            lmg._set(links, glow.inputs['Color'], emissive)
        elif textures.get('$selfillummask'):
            mask_node = lmg.texture(nodes, links, uv, textures['$selfillummask'], '$selfillummask', parameters, '$basetexturetransform')
            mask = mask_node.outputs['Color']
        mix_glow = nodes.new('ShaderNodeMixShader'); mix_glow.name = '$selfillum mask'
        lmg._set(links, mix_glow.inputs[0], mask); links.new(surface, mix_glow.inputs[1])
        links.new(lmg.camera_only_surface(nodes, links, glow.outputs[0], surface), mix_glow.inputs[2]); surface = mix_glow.outputs[0]
    detail_emission = None
    detail_mode = int(lmg.number(parameters, '$detailblendmode'))
    detail_node = nodes.get('$detail')
    if detail_node is not None and detail_mode in (5, 6):
        detail_color = lmg.mix_color(nodes, links, 'MULTIPLY', detail_node.outputs['Color'], lmg.shader_color(parameters, '$detailtint'), name='$detailtint post lighting')
        factor = lmg.shader_number(parameters, '$detailblendfactor', 1)
        if detail_mode == 5:
            detail_color = _vector(nodes, links, 'SCALE', detail_color, factor)
        else:
            if hasattr(factor, 'is_output'):
                low = lmg.math_node(nodes, links, 'MULTIPLY', 4, factor)
                high = lmg.math_node(nodes, links, 'DIVIDE', 1,
                                     lmg.math_node(nodes, links, 'MAXIMUM', factor, 0.5))
                use_low = lmg.math_node(nodes, links, 'LESS_THAN', factor, 0.5)
                below_color = _vector(nodes, links, 'SCALE',
                                      _vector(nodes, links, 'SUBTRACT', detail_color, (0.5, 0.5, 0.5)), low)
                above_color = _vector(nodes, links, 'ADD', (1, 1, 1), _vector(
                    nodes, links, 'SCALE', _vector(nodes, links, 'SUBTRACT', detail_color, (1, 1, 1)), high))
                detail_color = lmg.mix_color(nodes, links, 'MIX', above_color, below_color, use_low,
                                             '$detailblendmode 6 threshold')
            else:
                multiplier = 1/factor if factor >= 0.5 else 4*factor
                offset = 1-multiplier if factor >= 0.5 else -0.5*multiplier
                detail_color = _vector(nodes, links, 'SCALE', detail_color, multiplier)
                detail_color = _vector(nodes, links, 'ADD', detail_color, (offset, offset, offset))
            detail_color = _vector(nodes, links, 'MINIMUM', _vector(nodes, links, 'MAXIMUM', detail_color, (0, 0, 0)), (1, 1, 1))
        detail_emission = nodes.new('ShaderNodeEmission'); detail_emission.name = '$detail post lighting'
        links.new(detail_color, detail_emission.inputs['Color'])
        lmg.camera_only_emission(nodes, links, detail_emission)
        add_detail = nodes.new('ShaderNodeAddShader'); add_detail.name = '$detail emission'
        links.new(surface, add_detail.inputs[0]); links.new(detail_emission.outputs[0], add_detail.inputs[1]); surface = add_detail.outputs[0]
    output = nodes.new('ShaderNodeOutputMaterial'); output.location = (800, 100)
    path = 'UNAVAILABLE'
    if lightmap:
        lm_uv = nodes.new('ShaderNodeUVMap'); lm_uv.uv_map = 'lightmap_atlas'; lm_uv.location = (-1000, -400)
        lm_vector = None
        tile = region if region is not None else lightmap
        if tile.get('sbsp_luxel_scale') and tile.get('sbsp_original_size') is not None:
            scale, offset = remapped_uv_transform(tile['sbsp_original_size'], tile.size,
                                                   tile['sbsp_luxel_scale'], tile.get('sbsp_flip_v', False))
            lm_vector = _vector(nodes, links, 'MULTIPLY', lm_uv.outputs['UV'], (*scale, 0))
            lm_vector = _vector(nodes, links, 'ADD', lm_vector, (*offset, 0))
        if lightmap.get('sbsp_kind') == ATLAS_KIND:
            lm_uv.uv_map = 'lightmap_display'
            lower = nodes.new('ShaderNodeAttribute'); lower.attribute_name = 'sbsp_lightmap_min'
            upper = nodes.new('ShaderNodeAttribute'); upper.attribute_name = 'sbsp_lightmap_max'
            lm_vector = _vector(nodes, links, 'MAXIMUM', lm_uv.outputs['UV'], lower.outputs['Vector'])
            lm_vector = _vector(nodes, links, 'MINIMUM', lm_vector, upper.outputs['Vector'])
        elif lightmap.get('sbsp_kind') == BAKED_ATLAS_KIND and region is not None:
            x, y, w, h = region.rect
            aw, ah = lightmap.size
            source_uv = lm_uv.outputs['UV'] if lm_vector is None else lm_vector
            lm_vector = _vector(nodes, links, 'MULTIPLY', source_uv, (w/aw, h/ah, 0))
            lm_vector = _vector(nodes, links, 'ADD', lm_vector, (x/aw, y/ah, 0))
            lm_vector = _vector(nodes, links, 'MAXIMUM', lm_vector, ((x+.5)/aw, (y+.5)/ah, 0))
            lm_vector = _vector(nodes, links, 'MINIMUM', lm_vector, ((x+w-.5)/aw, (y+h-.5)/ah, 0))
        texture = image_node(nodes, links, lm_uv, lightmap, 'Source base lightmap', (-750, -400), lm_vector)
        texture.extension = 'EXTEND'
        light_color = texture.outputs['Color']; path = 'BASE'
        directions = None
        if bump_color is not None and not lmg.number(parameters, '$nodiffusebumplighting') and (
                lightmap.get('sbsp_kind') not in (ATLAS_KIND, BAKED_ATLAS_KIND) or material.get('sbsp_bump_lit')):
            if lightmap.get('sbsp_kind') in ('original', ATLAS_KIND):
                if 'original_image_index' not in cache:
                    cache['original_image_index'] = original_image_index()
                directions = directional_images(lightmap, cache['original_image_index'])
            else:
                directions = directional_images(lightmap)
        if directions:
            try:
                coefficients = corrected_coefficients(lightmap, directions, cache)
                light_color = _rnm_lighting(nodes, links, bump_color, coefficients, lm_uv, ssbump is not None, bump_group, lm_vector)
                path = 'SSBUMP' if ssbump else 'RNM'
            except ValueError as error:
                material['sbsp_preview_fallback'] = str(error)
        light_color = _vector(nodes, links, 'MULTIPLY', light_color, albedo)
        if emissive is not None:
            light_color = lmg.mix_color(nodes, links, 'MIX', light_color, emissive, mask, '$selfillum lightmap')
        emission = nodes.new('ShaderNodeEmission'); emission.location = (200, -300)
        links.new(light_color, emission.inputs['Color'])
        switch = nodes.new('ShaderNodeValue'); switch.name = 'Use lightmap preview'
        switch.label = 'Material: ' + LIGHTING_PROPERTY; switch.location = (250, 500)
        mix = nodes.new('ShaderNodeMixShader'); mix.location = (550, 100)
        links.new(switch.outputs[0], mix.inputs[0]); links.new(surface, mix.inputs[1])
        game_surface = emission.outputs[0]
        if detail_emission is not None:
            detail_add = nodes.new('ShaderNodeAddShader'); detail_add.name = 'Source lightmap detail emission'
            links.new(game_surface, detail_add.inputs[0]); links.new(detail_emission.outputs[0], detail_add.inputs[1]); game_surface = detail_add.outputs[0]
        if reflection is not None:
            game_add = nodes.new('ShaderNodeAddShader'); game_add.name = 'Source lightmap reflection'
            links.new(game_surface, game_add.inputs[0]); links.new(reflection.outputs[0], game_add.inputs[1]); game_surface = game_add.outputs[0]
        links.new(lmg.camera_only_surface(nodes, links, game_surface, surface), mix.inputs[2]); links.new(mix.outputs[0], output.inputs['Surface'])
        nodes.active = texture
    else:
        links.new(surface, output.inputs['Surface'])
    # These features reserve base alpha for a mask rather than transparency.
    alpha_reserved = (lmg.number(parameters, '$selfillum') or
                      lmg.number(parameters, '$basealphaenvmapmask') or
                      lmg.number(parameters, '$blendtintbybasealpha'))
    texture_translucent = bool(lmg.number(parameters, '$translucent'))
    dynamic_opacity = lmg.has_shader_proxy(parameters, '$alpha', '$alpha2')
    authored_opacity = lmg.number(parameters, '$alpha', 1) * lmg.number(parameters, '$alpha2', 1)
    translucent = texture_translucent or dynamic_opacity or authored_opacity < 1
    additive = bool(lmg.number(parameters, '$additive'))
    alphatest = lmg.number(parameters, '$alphatest') and not alpha_reserved
    cull_backfaces = bool(translucent or alphatest or additive) and not lmg.number(parameters, '$nocull')
    # Blender's material setting covers Eevee and the viewport. Cycles needs
    # an explicit backface shader so opposing transparent faces do not stack.
    material.use_backface_culling = cull_backfaces
    if hasattr(material, 'use_backface_culling_shadow'):
        material.use_backface_culling_shadow = cull_backfaces
    if translucent or alphatest or additive:
        # WVT blends both alphas for reflection masks, but framebuffer opacity uses base1 alpha.
        opacity_alpha = alpha
        if textures.get('$basetexture2'):
            base_node = nodes.get('$basetexture')
            opacity_alpha = base_node.outputs['Alpha'] if base_node else 1.0
        if dynamic_opacity and not (texture_translucent or alphatest):
            opacity_alpha = 1.0
        opacity = lmg.math_node(nodes, links, 'MULTIPLY', 1.0 if alpha_reserved else opacity_alpha,
                                lmg.material_alpha(nodes, links, parameters))
        opacity = lmg.math_node(nodes, links, 'MINIMUM', lmg.math_node(nodes, links, 'MAXIMUM', opacity, 0), 1)
        if alphatest:
            opacity = lmg.math_node(nodes, links, 'GREATER_THAN', opacity, lmg.shader_number(parameters, '$alphatestreference', 0.5) or 0.5)
        prior = output.inputs['Surface'].links[0].from_socket
        if additive:
            # Source adds the lit surface to the destination. Transmission
            # must stay at full strength, including where the blend is black.
            blended = lmg.blend_surface(nodes, links, prior, opacity, additive=True)
            transparent = nodes.get('Source effect transparency')
            links.new(blended, output.inputs['Surface'])
        else:
            transparent = nodes.new('ShaderNodeBsdfTransparent'); transparent.name = 'Source transparency'
            opacity_mix = nodes.new('ShaderNodeMixShader'); opacity_mix.name = 'Source opacity'
            links.new(transparent.outputs[0], opacity_mix.inputs[1]); links.new(prior, opacity_mix.inputs[2])
            links.new(opacity, opacity_mix.inputs[0])
            blended = opacity_mix.outputs[0]
            links.new(blended, output.inputs['Surface'])
        if cull_backfaces:
            geometry = nodes.new('ShaderNodeNewGeometry'); geometry.name = 'Source face orientation'
            backface_mix = nodes.new('ShaderNodeMixShader'); backface_mix.name = 'Source backface culling'
            links.new(geometry.outputs['Backfacing'], backface_mix.inputs[0])
            links.new(blended, backface_mix.inputs[1])
            links.new(transparent.outputs[0], backface_mix.inputs[2])
            links.new(backface_mix.outputs[0], output.inputs['Surface'])
    material['sbsp_preview_schema'] = SCHEMA
    material['sbsp_game_lightmap_path'] = path
    material['sbsp_texture_preview_mode'] = mode
    set_material_lighting(material, mode not in ('MATERIAL', 'BLENDER'))
    lmg.set_camera_only_glow(material)
    if not model_projection:  # Prop builders still need the bare surface output.
        from ..baking.bake_materials import install_bake_modes
        install_bake_modes(material)


def set_scene_lighting(scene, mode=None):
    """Apply to imported BSPs in this scene, independent of current selection."""
    if is_bake_active(scene):
        return 0
    mode = mode or scene.sbsp_lighting_preview
    index = original_image_index()
    coefficient_cache = {'original_image_index': index}
    materials = set()
    counts = dict(objects=0, directional=0, ordinary=0, unavailable=0)
    for obj in scene.objects:
        if obj.type == 'MESH' and (obj.get('sbsp_overlay') or obj.get('sbsp_detail_foliage')):
            for slot in obj.material_slots:
                material = slot.material
                if material and material.node_tree and material.node_tree.nodes.get('Use lightmap preview'):
                    set_material_lighting(material, mode == 'GAME')
            continue
        if (obj.type != 'MESH' or obj.get('sbsp_schema') != 1
                or obj.get('sbsp_skybox_role')):
            continue
        if 'sbsp_prop_index' in obj:
            from ..models.prop_import import set_prop_preview
            set_prop_preview(obj, mode)
            continue
        original = original_for_object(obj, index)
        original_display = display_image(original)
        for slot in obj.material_slots:
            material = slot.material
            if material is None:
                continue
            if (material.get('sbsp_water_material') or material.get('sbsp_reflective_material')
                    or material.get('sbsp_refract_material')
                    or material.get('sbsp_brush_unlit_material')):
                # These Source surfaces use their own effect graphs.
                materials.add(material)
                continue
            if material not in materials:
                directions = directional_images(original, index) if mode == 'GAME' else None
                bump = material.get('sbsp_ssbump_image') or material.get('sbsp_normal_image')
                try:
                    saved_parameters = json.loads(material.get('sbsp_vmt_parameters', '{}'))
                except (ValueError, TypeError):
                    saved_parameters = {}
                wants_directional = bool(directions and bump and not lmg.number(saved_parameters, '$nodiffusebumplighting') and (
                    not isinstance(original, AtlasRegion) or obj.get('sbsp_bump_lit')))
                has_directional = material.get('sbsp_game_lightmap_path') in ('RNM', 'SSBUMP')
                rebuild = (material.get('sbsp_preview_schema') != SCHEMA
                           or not preview_matches(material, original)
                           or (mode == 'GAME' and wants_directional != has_directional))
                if rebuild:
                    build_material(material, material.get('sbsp_base_image'), material.get('sbsp_normal_image'), original,
                                   mode, ssbump=material.get('sbsp_ssbump_image'), cache=coefficient_cache)
                elif wants_directional:
                    # Refresh display coefficients when returning to game mode,
                    # including edits to a source image. Graphs stay reusable.
                    try:
                        coefficients = corrected_coefficients(original_display, directions, coefficient_cache)
                        for role, image in enumerate(coefficients):
                            node = material.node_tree.nodes.get(f'Source RNM {role}')
                            if node is not None and node.image != image:
                                node.image = image
                    except ValueError:
                        build_material(material, material.get('sbsp_base_image'), material.get('sbsp_normal_image'), original,
                                       mode, ssbump=material.get('sbsp_ssbump_image'), cache=coefficient_cache)
                set_material_lighting(material, mode == 'GAME')
                material['sbsp_texture_preview_mode'] = 'MATERIAL' if mode == 'BLENDER' else 'ORIGINAL'
                materials.add(material)
        counts['objects'] += 1
        path = obj.material_slots[0].material.get('sbsp_game_lightmap_path') if obj.material_slots and obj.material_slots[0].material else None
        counts['directional' if path in ('RNM', 'SSBUMP') else 'ordinary' if path == 'BASE' else 'unavailable'] += 1
    scene['sbsp_lighting_status'] = f"{counts['directional']} directional / {counts['ordinary']} ordinary"
    from ..lighting.dynamic_shadows import update_dynamic_shadows
    update_dynamic_shadows(scene)
    return counts['objects']


def lighting_mode_updated(scene, context):
    set_scene_lighting(scene)
