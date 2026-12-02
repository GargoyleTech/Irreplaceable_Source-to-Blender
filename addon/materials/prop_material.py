"""Dispatch multi-material prop shaders (VertexLitGeneric, Unlit, Modulate, Refract, SolidEnergy)."""
import json

from . import lmg_material as lmg
from .texture_proxies import ShaderParameters, transform_proxies
from .vertexlit_material import build_vertex_material, layout_vertex_material, BAKED_PROPERTY


SUPPORTED_SHADERS = {'vertexlitgeneric', 'unlitgeneric', 'unlittwotexture', 'modulate', 'refract', 'solidenergy'}
UV_TRANSFORMS = {'$basetexturetransform', '$texture2transform', '$detailtexturetransform',
                 '$bumptransform', '$envmapmasktransform'}


def material_warnings(shader, values):
    """Report unsupported shaders/proxies instead of silently substituting them."""
    warnings = []
    if shader and shader not in SUPPORTED_SHADERS:
        warnings.append(f'unsupported prop shader {shader}; using VertexLitGeneric approximation')
    if shader == 'solidenergy':
        return ['SolidEnergy flow is approximated; interactive vortex and intensity proxies are not simulated']
    transforms, proxy_warnings = transform_proxies(values, shader_outputs=True)
    warnings.extend(proxy_warnings)
    for target, (name, _) in transforms.items():
        if target not in UV_TRANSFORMS or (target == '$texture2transform' and shader != 'unlittwotexture'):
            warnings.append(f'unsupported {name} target: {target}')
    return warnings


def _build_effect(material, base, shader, values, textures):
    nodes, links = material.node_tree.nodes, material.node_tree.links
    # This builder replaces the whole generated graph. Clear its node drivers
    # too, so rebuilding an animated material cannot accumulate stale curves.
    material.node_tree.animation_data_clear()
    nodes.clear()
    material['sbsp_vmt_parameters'] = json.dumps(values, sort_keys=True)
    for key in list(material.keys()):
        if key.startswith('sbsp_vmt_texture_') or key in {
                'sbsp_vertex_material_schema', 'sbsp_phong_schema', 'sbsp_normal_image',
                'sbsp_ssbump_image', 'sbsp_preview_lightmap'}:
            del material[key]
    for name, image in textures.items():
        if image is not None:
            material['sbsp_vmt_texture_' + name.lstrip('$')] = image
    if base is not None:
        material['sbsp_base_image'] = base
    elif 'sbsp_base_image' in material:
        del material['sbsp_base_image']
    uv = nodes.new('ShaderNodeUVMap'); uv.uv_map = 'material'
    albedo, alpha, *_ = lmg.surface_inputs(nodes, links, uv, base, None, None, values, textures,
                                          model_projection=True)
    if shader == 'unlittwotexture':
        material.surface_render_method = 'BLENDED'
        second = textures.get('$texture2')
        if second is not None:
            texture = lmg.texture(nodes, links, uv, second, '$texture2', values, '$texture2transform')
            albedo = lmg.mix_color(nodes, links, 'MULTIPLY', albedo, texture.outputs['Color'], name='Source two texture product')
        # SDK unlittwotexture_ps2x outputs alpha 1, even for RGBA textures.
        alpha = 1.0
    opacity_alpha = alpha
    if lmg.has_shader_proxy(values, '$alpha', '$alpha2') and not (
            lmg.number(values, '$translucent') or lmg.number(values, '$alphatest')):
        opacity_alpha = 1.0
    uses_base_mask = shader == 'unlitgeneric' and base is not None and lmg.number(values, '$basealphaenvmapmask')
    if uses_base_mask:
        # Source reserves base alpha for the reflection mask and disables
        # alpha testing; only the separate material alpha controls opacity.
        opacity_alpha = 1.0
    opacity = lmg.opacity_mask(nodes, links, opacity_alpha, values, use_alpha_test=not uses_base_mask)
    if shader == 'modulate':
        factor = 2.0 if lmg.number(values, '$mod2x') else 1.0
        clamped = nodes.new('ShaderNodeMixRGB'); clamped.blend_type = 'MULTIPLY'
        clamped.name = 'Source modulation range'; clamped.use_clamp = True
        clamped.inputs[0].default_value = 1
        lmg._set(links, clamped.inputs[1], albedo)
        clamped.inputs[2].default_value = (1, 1, 1, 1)
        modulation = lmg.mix_color(nodes, links, 'MULTIPLY', clamped.outputs[0], (factor, factor, factor, 1),
                                   name='$mod2x' if factor == 2 else 'Source modulation')
        modulation = lmg.mix_color(nodes, links, 'MIX', (1, 1, 1, 1), modulation, opacity, 'Source modulation alpha')
        transparent = nodes.new('ShaderNodeBsdfTransparent'); transparent.name = 'Source modulate transmission'
        links.new(modulation, transparent.inputs['Color']); surface = transparent.outputs[0]
    else:
        emission = nodes.new('ShaderNodeEmission'); emission.name = 'Source unlit surface'
        links.new(albedo, emission.inputs['Color'])
        diffuse = nodes.new('ShaderNodeBsdfDiffuse'); diffuse.name = 'Source unlit surface transport'
        lmg._set(links, diffuse.inputs['Color'], albedo)
        surface = lmg.camera_only_surface(nodes, links, emission.outputs[0], diffuse.outputs[0])
        if shader == 'unlitgeneric' and values.get('$envmap'):
            # Source's unlit shader can add a masked environment reflection.
            reflection_color = lmg.shader_color(values, '$envmaptint')
            envmask = textures.get('$envmapmask')
            if envmask is not None:
                mask = lmg.texture(nodes, links, uv, envmask, '$envmapmask', values, '$envmapmasktransform')
                reflection_color = lmg.mix_color(nodes, links, 'MULTIPLY', reflection_color,
                                                 mask.outputs['Color'], name='$envmapmask tint')
            elif lmg.number(values, '$basealphaenvmapmask'):
                mask = lmg.math_node(nodes, links, 'SUBTRACT', 1, alpha)
                reflection_color = lmg.mix_color(nodes, links, 'MULTIPLY', reflection_color,
                                                 mask, name='$basealphaenvmapmask')
            cube_faces = [textures.get(f'$envmap_face{i}') for i in range(6)]
            if all(cube_faces):
                from ..lighting import cubemap_nodes
                from ..lightmaps.lightmap_preview import _vector
                geometry = nodes.new('ShaderNodeNewGeometry')
                incoming = _vector(nodes, links, 'SCALE', geometry.outputs['Incoming'], -1.0)
                direction = _vector(nodes, links, 'REFLECT', incoming, geometry.outputs['Normal'])
                cube = nodes.new('ShaderNodeGroup'); cube.name = 'Source cubemap'
                cube.node_tree = cubemap_nodes.cubemap_group(cube_faces)
                links.new(direction, cube.inputs['Direction'])
                reflection_color = _vector(nodes, links, 'MULTIPLY', cube.outputs['Color'],
                    reflection_color[:3] if isinstance(reflection_color, tuple) else reflection_color)
                contrast = lmg.number(values, '$envmapcontrast', 0)
                if contrast:
                    squared = _vector(nodes, links, 'MULTIPLY', reflection_color, reflection_color)
                    reflection_color = _vector(nodes, links, 'ADD',
                        _vector(nodes, links, 'SCALE', reflection_color, 1 - contrast),
                        _vector(nodes, links, 'SCALE', squared, contrast))
                    reflection_color.node.label = '$envmapcontrast'
                saturation = lmg.number(values, '$envmapsaturation', 1)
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
                # env_cubemap and unavailable authored cubemaps use a live scene approximation.
                reflection = nodes.new('ShaderNodeBsdfGlossy')
                reflection.inputs['Roughness'].default_value = 0.0
            reflection.name = '$envmap'
            lmg._set(links, reflection.inputs['Color'], reflection_color)
            if all(cube_faces):
                lmg.camera_only_emission(nodes, links, reflection)
            add = nodes.new('ShaderNodeAddShader'); add.name = 'Source unlit environment reflection'
            links.new(surface, add.inputs[0]); links.new(reflection.outputs[0], add.inputs[1])
            surface = add.outputs[0]
        additive = bool(lmg.number(values, '$additive'))
        if (additive or lmg.number(values, '$translucent') or lmg.number(values, '$alphatest')
                or lmg.has_shader_proxy(values, '$alpha', '$alpha2')
                or lmg.number(values, '$alpha', 1) * lmg.number(values, '$alpha2', 1) < 1):
            surface = lmg.blend_surface(nodes, links, surface, opacity, additive)
    surface = lmg.cloak_surface(nodes, links, surface, values)
    output = nodes.new('ShaderNodeOutputMaterial')
    links.new(lmg.cull_surface(material, surface, values), output.inputs['Surface'])
    material['sbsp_prop_material'] = True
    material['sbsp_prop_unlit'] = True
    material['sbsp_use_game_lightmaps'] = False
    material[BAKED_PROPERTY] = False
    material['sbsp_game_lightmap_path'] = 'UNLIT'
    lmg.set_camera_only_glow(material)
    layout_vertex_material(material)


def build_prop_material(material, base=None, normal=None, *, ssbump=None, shader='vertexlitgeneric',
                        parameters=None, textures=None):
    """Build a material slot according to its own VMT shader, independent of skin."""
    shader = (shader or 'vertexlitgeneric').lower()
    values, images = parameters or {}, textures or {}
    if values.get('proxies'):
        values = ShaderParameters(material, values)
    if shader == 'solidenergy':
        from .solid_energy_material import build_solid_energy
        build_solid_energy(material, values, base, images)
        material['sbsp_prop_material'] = True
    elif shader == 'refract':
        from .refract_material import build_refract_material
        build_refract_material(material, values, normal=normal, base=base, textures=images)
        material['sbsp_prop_material'] = True
        material['sbsp_prop_unlit'] = True
        material['sbsp_use_game_lightmaps'] = False
        material[BAKED_PROPERTY] = False
    elif shader in {'unlitgeneric', 'unlittwotexture', 'modulate'}:
        _build_effect(material, base, shader, values, images)
    else:
        build_vertex_material(material, base, normal, ssbump=ssbump, parameters=values, textures=images)
    material['sbsp_vmt_shader'] = shader
    from ..baking.bake_materials import install_bake_modes
    install_bake_modes(material)
    return material
