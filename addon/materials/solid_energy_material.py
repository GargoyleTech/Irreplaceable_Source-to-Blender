"""Approximate Portal 2 SolidEnergy as an animated additive flow surface."""
import json
import math

from . import lmg_material as lmg
from .texture_proxies import _time


def build_solid_energy(material, values, base, textures):
    material.node_tree.animation_data_clear()
    nodes, links = material.node_tree.nodes, material.node_tree.links
    nodes.clear()
    material['sbsp_vmt_parameters'] = json.dumps(values, sort_keys=True)
    material['sbsp_vmt_shader'] = 'solidenergy'
    material['sbsp_solid_energy'] = True
    material['sbsp_prop_unlit'] = True
    material['sbsp_use_game_lightmaps'] = False
    if base is not None:
        material['sbsp_base_image'] = base
    for key in list(material.keys()):
        if key.startswith('sbsp_vmt_texture_'):
            del material[key]
    for key, image in textures.items():
        if image is not None:
            material['sbsp_vmt_texture_' + key.lstrip('$')] = image

    uv = nodes.new('ShaderNodeUVMap'); uv.uv_map = 'material'; uv.name = 'Fizzler surface UV'
    geometry = nodes.new('ShaderNodeNewGeometry'); geometry.name = 'Fizzler world position'
    world = nodes.new('ShaderNodeVectorMath'); world.operation = 'SCALE'; world.name = 'Flow world UV scale'
    links.new(geometry.outputs['Position'], world.inputs[0])
    world.inputs['Scale'].default_value = lmg.number(values, '$flow_worlduvscale', .008)

    def image_node(name, image, vector):
        node = nodes.new('ShaderNodeTexImage'); node.name = node.label = name
        node.image = image
        links.new(vector, node.inputs['Vector'])
        return node

    flow = image_node('Fizzler flow map', textures.get('$flowmap'), uv.outputs['UV'])
    centered = nodes.new('ShaderNodeVectorMath'); centered.operation = 'SUBTRACT'; centered.name = 'Flow direction'
    links.new(flow.outputs['Color'], centered.inputs[0]); centered.inputs[1].default_value = (.5, .5, .5)
    time = _time(nodes)
    interval = max(0.001, lmg.number(values, '$flow_timeintervalinseconds', 1))
    phase = lmg.math_node(nodes, links, 'DIVIDE', time, interval)
    noise_image = textures.get('$flow_noise_texture')
    if noise_image:
        noise = image_node('Fizzler flow noise', noise_image, uv.outputs['UV'])
        noise_value = nodes.new('ShaderNodeRGBToBW')
        links.new(noise.outputs['Color'], noise_value.inputs['Color'])
        phase = lmg.math_node(nodes, links, 'ADD', phase,
                              lmg.math_node(nodes, links, 'MULTIPLY', noise_value.outputs[0],
                                            lmg.number(values, '$flow_noise_scale', .005)))
    phase = lmg.math_node(nodes, links, 'FRACT', phase, 0)
    other = lmg.math_node(nodes, links, 'FRACT', lmg.math_node(nodes, links, 'ADD', phase, .5), 0)
    samples = []
    for index, step in enumerate((phase, other)):
        offset = nodes.new('ShaderNodeVectorMath'); offset.operation = 'SCALE'; offset.name = f'Flow offset {index + 1}'
        links.new(centered.outputs['Vector'], offset.inputs[0])
        links.new(lmg.math_node(nodes, links, 'MULTIPLY', step, 2 * lmg.number(values, '$flow_uvscrolldistance', .5)), offset.inputs['Scale'])
        coord = nodes.new('ShaderNodeVectorMath'); coord.operation = 'ADD'; coord.name = f'Flow coordinates {index + 1}'
        links.new(world.outputs['Vector'], coord.inputs[0]); links.new(offset.outputs[0], coord.inputs[1])
        samples.append(image_node(f'Fizzler ripples {index + 1}', base, coord.outputs['Vector']))
    blend = lmg.math_node(nodes, links, 'MULTIPLY', phase, 2 * math.pi)
    blend = lmg.math_node(nodes, links, 'COSINE', blend, 0)
    blend = lmg.math_node(nodes, links, 'ADD', lmg.math_node(nodes, links, 'MULTIPLY', blend, .5), .5)
    ripples = lmg.mix_color(nodes, links, 'MIX', samples[0].outputs['Color'], samples[1].outputs['Color'], blend, 'Flow phase blend')
    intensity = nodes.new('ShaderNodeRGBToBW'); intensity.name = 'Ripple intensity'
    links.new(ripples, intensity.inputs['Color'])
    tint = lmg.color(values, '$flow_color', (.1, .2, .4))
    color = lmg.mix_color(nodes, links, 'MULTIPLY', intensity.outputs[0], tint, name='Fizzler color')
    emission = nodes.new('ShaderNodeEmission'); emission.name = 'Fizzler glow'
    links.new(color, emission.inputs['Color'])
    emission.inputs['Strength'].default_value = max(0, lmg.number(values, '$totalintensity', 1))
    lmg.camera_only_emission(nodes, links, emission)
    bounds_image = textures.get('$flowbounds')
    if bounds_image:
        bounds = image_node('Fizzler bounds', bounds_image, uv.outputs['UV'])
        channels = nodes.new('ShaderNodeSeparateColor'); channels.name = 'Bounds mask channels'
        links.new(bounds.outputs['Color'], channels.inputs['Color'])
        opacity = channels.outputs['Blue']
    else:
        opacity = 1.0
    surface = lmg.blend_surface(nodes, links, emission.outputs[0], opacity, additive=True)
    # A field of energy must not block illumination passing through it.
    path = nodes.new('ShaderNodeLightPath')
    transparent = nodes.new('ShaderNodeBsdfTransparent')
    shadow = nodes.new('ShaderNodeMixShader'); shadow.name = 'Fizzler shadow passthrough'
    links.new(path.outputs['Is Shadow Ray'], shadow.inputs[0])
    links.new(surface, shadow.inputs[1]); links.new(transparent.outputs[0], shadow.inputs[2])
    output = nodes.new('ShaderNodeOutputMaterial')
    links.new(lmg.cull_surface(material, shadow.outputs[0], values), output.inputs['Surface'])
    if hasattr(material, 'surface_render_method'):
        material.surface_render_method = 'DITHERED'
    lmg.set_camera_only_glow(material)
    return material
