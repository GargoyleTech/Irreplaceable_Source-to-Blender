"""Approximate Source Water with refractive Blender surface nodes."""
import json

from . import lmg_material as lmg


def build_water_material(material, values, normal=None, base=None):
    """Build a thin reflective/transmissive water shader from a Source Water VMT."""
    tree = material.node_tree
    tree.animation_data_clear()
    nodes, links = tree.nodes, tree.links
    nodes.clear()
    material['sbsp_water_material'] = True
    material['sbsp_vmt_shader'] = 'water'
    material['sbsp_vmt_parameters'] = json.dumps(values, sort_keys=True)
    material['sbsp_game_lightmap_path'] = 'WATER'
    if normal:
        material['sbsp_normal_image'] = normal
    elif 'sbsp_normal_image' in material:
        del material['sbsp_normal_image']
    if base:
        material['sbsp_base_image'] = base
    elif 'sbsp_base_image' in material:
        del material['sbsp_base_image']
    uv = nodes.new('ShaderNodeUVMap'); uv.uv_map = 'material'; uv.location = (-800, 80)
    water = nodes.new('ShaderNodeBsdfPrincipled'); water.name = 'Source water'
    water.label = 'Source water (refractive approximation)'
    water.location = (0, 80)
    water.inputs['IOR'].default_value = 1.333
    water.inputs['Roughness'].default_value = 0.035
    water.inputs['Transmission Weight'].default_value = 1.0
    tint = lmg.color(values, '$refracttint')
    if '$fogcolor' in values:
        fog = lmg.color(values, '$fogcolor')
        # No volume is available for a single compiled water face. A restrained
        # surface tint hints at its authored fog without making it opaque.
        tint = tuple(tint[i] * (0.7 + 0.3 * max(0.0, min(1.0, fog[i]))) for i in range(3)) + (1.0,)
    water.inputs['Base Color'].default_value = tint
    if base:
        image = lmg.texture(nodes, links, uv, base, '$basetexture', values, '$basetexturetransform')
        image.location = (-550, 300)
        color = lmg.mix_color(nodes, links, 'MULTIPLY', image.outputs['Color'], tint,
                              name='Source water tint')
        links.new(color, water.inputs['Base Color'])
    if normal:
        image = lmg.texture(nodes, links, uv, normal, '$normalmap', values, '$bumptransform')
        image.location = (-550, -100)
        decoder = nodes.new('ShaderNodeNormalMap'); decoder.name = 'Source water tangent normal'
        decoder.uv_map = 'material'; decoder.location = (-250, -100)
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
        links.new(decoder.outputs['Normal'], water.inputs['Normal'])
    output = nodes.new('ShaderNodeOutputMaterial'); output.location = (350, 80)
    links.new(water.outputs['BSDF'], output.inputs['Surface'])
    material.use_backface_culling = False
    if hasattr(material, 'use_raytrace_refraction'):
        material.use_raytrace_refraction = True
    return material
