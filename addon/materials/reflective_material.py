"""Approximate Source's LightmappedReflective screen-space shader."""
import json

from . import lmg_material as lmg


def build_reflective_material(material, values, normal=None, base=None):
    """Use live Blender reflection for Source's reflection/refraction targets."""
    tree = material.node_tree
    tree.animation_data_clear()
    nodes, links = tree.nodes, tree.links
    nodes.clear()
    material['sbsp_reflective_material'] = True
    material['sbsp_vmt_shader'] = 'lightmappedreflective'
    material['sbsp_vmt_parameters'] = json.dumps(values, sort_keys=True)
    material['sbsp_game_lightmap_path'] = 'REFLECTIVE'
    for key, image in (('sbsp_normal_image', normal), ('sbsp_base_image', base)):
        if image is not None:
            material[key] = image
        elif key in material:
            del material[key]

    uv = nodes.new('ShaderNodeUVMap'); uv.uv_map = 'material'; uv.location = (-900, 50)
    geometry = nodes.new('ShaderNodeNewGeometry'); geometry.location = (-900, -350)
    normal_socket = geometry.outputs['Normal']
    if normal is not None:
        image = lmg.texture(nodes, links, uv, normal, '$normalmap', values, '$bumptransform')
        image.location = (-700, -50)
        decoder = nodes.new('ShaderNodeNormalMap'); decoder.name = 'Source reflective tangent normal'
        decoder.uv_map = 'material'; decoder.location = (-450, -50)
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
        normal_socket = decoder.outputs['Normal']

    dot = nodes.new('ShaderNodeVectorMath'); dot.operation = 'DOT_PRODUCT'; dot.location = (-450, -360)
    links.new(geometry.outputs['Incoming'], dot.inputs[0]); links.new(normal_socket, dot.inputs[1])
    facing = lmg.math_node(nodes, links, 'ABSOLUTE', dot.outputs['Value'], 0)
    facing = lmg.math_node(nodes, links, 'MINIMUM', facing, 1)
    grazing = lmg.math_node(nodes, links, 'SUBTRACT', 1, facing)
    power = max(0.0, lmg.number(values, '$fresnelpower', 5))
    minimum = min(1.0, max(0.0, lmg.number(values, '$minreflectivity', 0)))
    maximum = min(1.0, max(0.0, lmg.number(values, '$maxreflectivity', 1)))
    factor = lmg.math_node(nodes, links, 'POWER', grazing, power)
    factor = lmg.math_node(nodes, links, 'ADD', lmg.math_node(nodes, links, 'MULTIPLY', factor, maximum - minimum), minimum)

    reflection = nodes.new('ShaderNodeBsdfGlossy'); reflection.name = 'Source live reflection'
    reflection.location = (-80, 100)
    reflection.inputs['Color'].default_value = lmg.color(values, '$reflecttint')
    reflection.inputs['Roughness'].default_value = 0.0
    links.new(normal_socket, reflection.inputs['Normal'])
    transmission = nodes.new('ShaderNodeBsdfTransparent'); transmission.name = 'Source refraction approximation'
    transmission.location = (-80, -100)
    transmission.inputs['Color'].default_value = lmg.color(values, '$refracttint')
    mix = nodes.new('ShaderNodeMixShader'); mix.name = 'Source reflective Fresnel'; mix.location = (180, 70)
    links.new(factor, mix.inputs[0])
    links.new(transmission.outputs[0], mix.inputs[1]); links.new(reflection.outputs[0], mix.inputs[2])
    surface = mix.outputs[0]
    if base is not None:
        image = lmg.texture(nodes, links, uv, base, '$basetexture', values, '$basetexturetransform')
        diffuse = nodes.new('ShaderNodeBsdfDiffuse'); diffuse.name = 'Source reflective base approximation'
        links.new(image.outputs['Color'], diffuse.inputs['Color']); links.new(normal_socket, diffuse.inputs['Normal'])
        add = nodes.new('ShaderNodeAddShader'); add.name = 'Source reflective base and reflection'
        links.new(surface, add.inputs[0]); links.new(diffuse.outputs[0], add.inputs[1])
        surface = add.outputs[0]
    output = nodes.new('ShaderNodeOutputMaterial'); output.location = (480, 70)
    links.new(surface, output.inputs['Surface'])
    material.use_backface_culling = False
    return material
