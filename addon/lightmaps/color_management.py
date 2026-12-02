"""Convert between Source's linear Rec.709 and Blender's working space."""
from mathutils import Color


SCENE_LINEAR_ENCODING = 'scene_linear_v1'


def working_space():
    import bpy
    return bpy.data.colorspace.working_space


def set_scene_linear_image(image):
    """Tag packed float image with the concrete working space so reloads preserve primaries."""
    image.colorspace_settings.name = working_space()
    image['sbsp_color_encoding'] = SCENE_LINEAR_ENCODING


def _convert_pixels(pixels, method):
    import numpy as np

    values = np.array(pixels, dtype=np.float32, copy=True).reshape(-1, 4)
    if working_space() != 'Linear Rec.709':
        # Derive linear primary/white-adaptation matrix from Blender's active OCIO config.
        matrix = np.asarray([getattr(Color(axis), method)() for axis in
                             ((1, 0, 0), (0, 1, 0), (0, 0, 1))], np.float32)
        values[:, :3] = values[:, :3] @ matrix
    return values.ravel()


def source_pixels_to_scene_linear(pixels):
    """Copy flat Rec.709 RGBA to scene linear without changing alpha or HDR."""
    return _convert_pixels(pixels, 'from_rec709_linear_to_scene_linear')


def scene_linear_pixels_to_source(pixels):
    """Copy flat scene-linear RGBA to Rec.709, retaining out-of-gamut negatives."""
    return _convert_pixels(pixels, 'from_scene_linear_to_rec709_linear')


def source_color(rgb):
    """Convert linear Rec.709 RGB(A) to the active working space, preserving alpha and HDR."""
    rgb = tuple(rgb)
    if rgb[0] == rgb[1] == rgb[2]:
        return rgb
    converted = Color(rgb[:3]).from_rec709_linear_to_scene_linear()
    return (*converted, *rgb[3:])


def source_shader_to_scene_linear(material, socket, prefix):
    """Convert decoded Rec.709 shader values, after gamma and texture filtering."""
    nodes, links = material.node_tree.nodes, material.node_tree.links
    combine = nodes.get(prefix + ' combine')
    if combine is None:
        combine = nodes.new('ShaderNodeCombineXYZ')
        combine.name = prefix + ' combine'
        for index in range(3):
            dot = nodes.new('ShaderNodeVectorMath')
            dot.name = prefix + f' row {index}'
            dot.operation = 'DOT_PRODUCT'
            links.new(socket, dot.inputs[0])
            links.new(dot.outputs['Value'], combine.inputs[index])
    columns = [source_color(axis) for axis in ((1, 0, 0), (0, 1, 0), (0, 0, 1))]
    for index in range(3):
        nodes[prefix + f' row {index}'].inputs[1].default_value = tuple(column[index] for column in columns)
    return combine.outputs[0]
