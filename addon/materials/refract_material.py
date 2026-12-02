"""Transparent, shadow-passing approximation of Source's Refract shader."""
import json

from . import lmg_material as lmg


def build_refract_material(material, values, normal=None, base=None, textures=None):
    """Build thin tinted glass with live reflections and untinted shadow passthrough."""
    textures = textures or {}
    tree = material.node_tree
    tree.animation_data_clear()
    nodes, links = tree.nodes, tree.links
    nodes.clear()
    material['sbsp_refract_material'] = True
    material['sbsp_vmt_shader'] = 'refract'
    material['sbsp_vmt_parameters'] = json.dumps(values, sort_keys=True)
    material['sbsp_game_lightmap_path'] = 'REFRACT'
    for key in list(material.keys()):
        if key.startswith('sbsp_vmt_texture_'):
            del material[key]
    for key, image in (('sbsp_normal_image', normal), ('sbsp_base_image', base)):
        if image is not None:
            material[key] = image
        elif key in material:
            del material[key]
    for key, image in textures.items():
        if image is not None:
            material['sbsp_vmt_texture_' + key.lstrip('$')] = image

    uv = nodes.new('ShaderNodeUVMap'); uv.uv_map = 'material'; uv.location = (-850, 50)
    tint = lmg.shader_color(values, '$refracttint')
    tint_image = textures.get('$refracttinttexture')
    if tint_image is not None:
        image = lmg.texture(nodes, links, uv, tint_image, '$refracttinttexture', values, '$bumptransform')
        tint = lmg.mix_color(nodes, links, 'MULTIPLY', image.outputs['Color'], tint, name='Source refraction tint')
        tint = lmg.mix_color(nodes, links, 'MULTIPLY', tint, (2, 2, 2, 1), name='Source tint texture scale')
    if lmg.number(values, '$fadeoutonsilhouette'):
        # SDK refract_ps2x blends the warped tint toward the unmodified
        # background at silhouettes using the cubed view/normal dot product.
        geometry = nodes.new('ShaderNodeNewGeometry'); geometry.name = 'Source refract view direction'
        dot = nodes.new('ShaderNodeVectorMath'); dot.operation = 'DOT_PRODUCT'
        links.new(geometry.outputs['Incoming'], dot.inputs[0]); links.new(geometry.outputs['Normal'], dot.inputs[1])
        facing = lmg.math_node(nodes, links, 'ABSOLUTE', dot.outputs['Value'], 0)
        facing = lmg.math_node(nodes, links, 'MINIMUM', facing, 1)
        facing = lmg.math_node(nodes, links, 'POWER', facing, 3)
        tint = lmg.mix_color(nodes, links, 'MIX', (1, 1, 1, 1), tint, facing,
                             '$fadeoutonsilhouette')

    normal_image = None
    if normal is not None:
        normal_image = lmg.texture(nodes, links, uv, normal, '$normalmap', values, '$bumptransform')
        normal_image.location = (-650, -250)
    transmission = nodes.new('ShaderNodeBsdfTransparent'); transmission.name = 'Source refract transmission'
    transmission.location = (0, 100)
    lmg._set(links, transmission.inputs['Color'], tint)
    surface = transmission.outputs[0]
    if normal_image is not None and not values.get('$envmap'):
        # Without an environment map Source uses normal-map alpha as the
        # refractive layer's opacity; with one it masks reflection instead.
        surface = lmg.blend_surface(nodes, links, surface, normal_image.outputs['Alpha'])

    if values.get('$envmap'):
        reflection = nodes.new('ShaderNodeBsdfGlossy'); reflection.name = 'Source refract reflection'
        reflection.location = (0, -100)
        reflection.inputs['Roughness'].default_value = 0.0
        reflection_color = lmg.shader_color(values, '$envmaptint')
        if normal_image is not None:
            image = normal_image
            decoder = nodes.new('ShaderNodeNormalMap'); decoder.name = 'Source refract tangent normal'
            decoder.uv_map = 'material'; decoder.location = (-400, -250)
            if hasattr(decoder, 'convention'):
                decoder.convention = 'DIRECTX'
                links.new(image.outputs['Color'], decoder.inputs['Color'])
            else:
                invert = nodes.new('ShaderNodeRGBCurve'); invert.label = 'DirectX normal: invert green'
                invert.mapping.curves[1].points[0].location = (0, 1)
                invert.mapping.curves[1].points[1].location = (1, 0)
                invert.mapping.update()
                links.new(image.outputs['Color'], invert.inputs['Color'])
                links.new(invert.outputs['Color'], decoder.inputs['Color'])
            links.new(decoder.outputs['Normal'], reflection.inputs['Normal'])
            reflection_color = lmg.mix_color(nodes, links, 'MULTIPLY', reflection_color,
                                              image.outputs['Alpha'], name='Source refract reflection mask')
        lmg._set(links, reflection.inputs['Color'], reflection_color)
        add = nodes.new('ShaderNodeAddShader'); add.name = 'Source refract reflection and transmission'
        add.location = (250, 80)
        links.new(surface, add.inputs[0]); links.new(reflection.outputs[0], add.inputs[1])
        surface = add.outputs[0]

    shadow = nodes.new('ShaderNodeBsdfTransparent'); shadow.name = 'Source refract shadow pass'
    shadow.location = (250, -180)
    path = nodes.new('ShaderNodeLightPath'); path.location = (250, -360)
    mix = nodes.new('ShaderNodeMixShader'); mix.name = 'Source refract shadow visibility'
    mix.location = (500, 80)
    links.new(path.outputs['Is Shadow Ray'], mix.inputs[0])
    links.new(surface, mix.inputs[1]); links.new(shadow.outputs[0], mix.inputs[2])
    output = nodes.new('ShaderNodeOutputMaterial'); output.location = (750, 80)
    links.new(mix.outputs[0], output.inputs['Surface'])
    material.use_backface_culling = False
    if hasattr(material, 'surface_render_method'):
        material.surface_render_method = 'DITHERED'
    return material
