"""Bake material modes: white/normal receiver at ray depth 0, scene transport after."""

from collections import Counter
from contextlib import ExitStack

import bpy

from ..materials import lmg_material as lmg


BAKE_MODE_ATTRIBUTE = 'sbsp_bake_shader_mode'
TRANSPORT_MODE = 1.0
RECEIVER_MODE = 2.0
_MODE_GROUP = 'sbsp_bake_mode_group'
_PREVIEW_SWITCHES = ('Use lightmap preview', 'Use baked vertex preview')


def _is_mode_group(node, kind):
    return (node.type == 'GROUP' and not node.mute and node.node_tree is not None
            and node.node_tree.get(_MODE_GROUP) == kind)


def _linked_socket(socket):
    link = next(iter(socket.links), None)
    return link.from_socket if link and link.is_valid and not link.is_muted else None


def _mode_group(kind):
    name = {'preview': 'Source Bake Preview Gate', 'receiver': 'Source Bake Surface'}[kind]
    group = bpy.data.node_groups.get(name)
    if group is not None and group.get(_MODE_GROUP) == kind:
        return group
    group = next((tree for tree in bpy.data.node_groups if tree.get(_MODE_GROUP) == kind), None)
    if group is not None:
        return group
    group = bpy.data.node_groups.new(name, 'ShaderNodeTree')
    group[_MODE_GROUP] = kind
    socket_type = 'NodeSocketFloat' if kind == 'preview' else 'NodeSocketShader'
    socket_name = 'Preview' if kind == 'preview' else 'Surface'
    for direction in ('INPUT', 'OUTPUT'):
        group.interface.new_socket(name=socket_name, in_out=direction, socket_type=socket_type)
    nodes, links = group.nodes, group.links
    source = nodes.new('NodeGroupInput')
    source.location = (-420, 120)
    output = nodes.new('NodeGroupOutput')
    output.location = (400, 120)
    mode = nodes.new('ShaderNodeAttribute')
    mode.attribute_type = 'VIEW_LAYER'
    mode.attribute_name = BAKE_MODE_ATTRIBUTE
    mode.location = (-640, -90)
    if kind == 'preview':
        display = lmg.math_node(nodes, links, 'LESS_THAN', mode.outputs['Fac'], 0.5)
        display.node.location = (-400, -90)
        factor = lmg.math_node(nodes, links, 'MULTIPLY', source.outputs['Preview'], display)
        factor.node.location = (-120, 120)
        links.new(factor, output.inputs['Preview'])
    else:
        enabled = lmg.math_node(nodes, links, 'GREATER_THAN', mode.outputs['Fac'], 1.5)
        enabled.node.location = (-400, -90)
        path = nodes.new('ShaderNodeLightPath')
        path.location = (-640, -310)
        primary = lmg.math_node(nodes, links, 'LESS_THAN', path.outputs['Ray Depth'], 0.5)
        primary.node.location = (-400, -310)
        factor = lmg.math_node(nodes, links, 'MULTIPLY', enabled, primary)
        factor.node.location = (-140, -90)
        white = nodes.new('ShaderNodeBsdfDiffuse')
        white.inputs['Color'].default_value = (1, 1, 1, 1)
        white.location = (-140, -330)
        surface = nodes.new('ShaderNodeMixShader')
        surface.location = (130, 120)
        links.new(factor, surface.inputs[0])
        links.new(source.outputs['Surface'], surface.inputs[1])
        links.new(white.outputs[0], surface.inputs[2])
        links.new(surface.outputs[0], output.inputs['Surface'])
    return group


def has_bake_modes(material):
    tree = material.node_tree if material else None
    output = tree.get_output_node('CYCLES') if tree else None
    surface = _linked_socket(output.inputs['Surface']) if output else None
    if surface is None or not _is_mode_group(surface.node, 'receiver'):
        return False
    for name in _PREVIEW_SWITCHES:
        switch = tree.nodes.get(name)
        if switch is not None and (switch.type != 'VALUE' or any(
                not _is_mode_group(link.to_node, 'preview') for link in switch.outputs[0].links)):
            return False
    envmap = tree.nodes.get('$envmap')
    if envmap is not None and envmap.type == 'EMISSION':
        strength = _linked_socket(envmap.inputs['Strength'])
        return strength is not None and _is_mode_group(strength.node, 'preview')
    return True


def install_bake_modes(material):
    """Add bake controls around the live graph without replacing its shading nodes."""
    if (material.library or not material.node_tree or has_bake_modes(material)
            or material.get('sbsp_preview')):
        return False
    tree = material.node_tree
    nodes, links = tree.nodes, tree.links
    output = tree.get_output_node('CYCLES')
    surface = _linked_socket(output.inputs['Surface']) if output else None
    if surface is None:
        return False

    gates = []
    for name in _PREVIEW_SWITCHES:
        switch = nodes.get(name)
        if switch is None:
            continue
        if switch.type != 'VALUE':
            return False
        for link in switch.outputs[0].links:
            if _is_mode_group(link.to_node, 'preview'):
                continue  # A user can rewire the output after an earlier upgrade.
            if (not link.is_valid or link.is_muted or link.to_node.type != 'MIX_SHADER'
                    or link.to_socket != link.to_node.inputs[0]
                    or _linked_socket(link.to_node.inputs[1]) is None):
                return False  # Unrecognized use of a legacy preview control.
            gates.append((link.to_socket, link.from_socket))
    envmap = nodes.get('$envmap')
    if envmap is not None and envmap.type == 'EMISSION':
        strength = envmap.inputs['Strength']
        previous = _linked_socket(strength)
        if previous is None:
            animation = tree.animation_data
            if strength.is_linked or (animation and (animation.action or animation.nla_tracks or any(
                    driver.data_path == strength.path_from_id('default_value') for driver in animation.drivers))):
                return False
        if previous is None or not _is_mode_group(previous.node, 'preview'):
            gates.append((strength, previous))

    active = nodes.active
    try:
        with ExitStack() as rollback:
            for target, source in gates:
                gate = nodes.new('ShaderNodeGroup')
                rollback.callback(nodes.remove, gate)
                gate.node_tree = _mode_group('preview')
                gate.label = 'Suppress stored lighting during bakes'
                gate.location = (target.node.location.x - 190, target.node.location.y - 95)
                gate.hide = True
                gate.select = False
                if source is None:
                    gate.inputs[0].default_value = target.default_value
                else:
                    links.new(source, gate.inputs[0])
                    rollback.callback(links.new, source, target)
                links.new(gate.outputs[0], target)
            if not _is_mode_group(surface.node, 'receiver'):
                mode = nodes.new('ShaderNodeGroup')
                rollback.callback(nodes.remove, mode)
                mode.node_tree = _mode_group('receiver')
                mode.location = (output.location.x - 190, output.location.y + 120)
                mode.hide = True
                mode.select = False
                links.new(surface, mode.inputs[0])
                rollback.callback(links.new, surface, output.inputs['Surface'])
                links.new(mode.outputs[0], output.inputs['Surface'])
            rollback.pop_all()
    finally:
        if nodes.active != active:
            nodes.active = active
    return True


def _transport_input(node, sources):
    if _is_mode_group(node, 'receiver'):
        return node.inputs['Surface']
    if node.type == 'MIX_SHADER' and any(_is_mode_group(socket.node, 'preview')
                                         for socket in sources(node.inputs[0])):
        return node.inputs[1]
    return None


_MERGEABLE_NODES = {
    'ADD_SHADER', 'BSDF_ANISOTROPIC', 'BSDF_DIFFUSE', 'BSDF_GLOSSY', 'BSDF_TRANSPARENT',
    'COMBXYZ', 'EMISSION', 'GROUP_INPUT', 'LIGHT_PATH', 'MAPPING', 'MAP_RANGE', 'MATH',
    'MIX', 'MIX_RGB', 'MIX_SHADER', 'NORMAL_MAP', 'REROUTE', 'RGB', 'CURVE_RGB',
    'SEPXYZ', 'SEPARATE_COLOR', 'TEX_IMAGE', 'VALUE', 'VECTOR_ROTATE', 'VECT_MATH',
    'VECT_TRANSFORM',
}


def can_merge_transport(material, *, world_space=False):
    """Accept shaders whose live inputs survive copying geometry and UVs."""
    output = material.node_tree.get_output_node('CYCLES')
    if (output is None or not output.inputs['Surface'].is_linked
            or output.inputs['Volume'].is_linked or output.inputs['Displacement'].is_linked):
        return False
    # Socket.links scans the tree's entire link collection on every access.
    # Index once: imported prop graphs can have hundreds of links each.
    incoming = {}

    def sources(socket):
        tree = socket.id_data
        if tree not in incoming:
            by_socket = {}
            for link in tree.links:
                by_socket.setdefault(link.to_socket, []).append(link.from_socket)
            incoming[tree] = by_socket
        return incoming[tree].get(socket, ())

    pending = list(sources(output.inputs['Surface']))
    visited = set()
    while pending:
        socket = pending.pop()
        if socket in visited:
            continue
        visited.add(socket)
        node = socket.node
        transport = _transport_input(node, sources)
        if transport is not None:
            pending.extend(sources(transport))
            continue
        if (node.type == 'EMISSION' and node.name == '$envmap'
                and any(_is_mode_group(link.node, 'preview') for link in sources(node.inputs['Strength']))):
            continue
        if node.type == 'GROUP' and node.node_tree:
            group_output = next((n for n in node.node_tree.nodes if n.type == 'GROUP_OUTPUT'
                                 and n.is_active_output), None)
            group_socket = next((s for s in group_output.inputs if s.identifier == socket.identifier),
                                None) if group_output else None
            if group_socket is None:
                return False
            pending.extend(sources(group_socket))
        elif node.type == 'TEX_COORD':
            if socket.identifier != 'UV' or node.from_instancer:
                return False
        elif node.type == 'UVMAP':
            if node.from_instancer:
                return False
        elif node.type == 'NEW_GEOMETRY':
            if socket.identifier in {'Pointiness', 'Random Per Island', 'Tangent'}:
                return False
        elif node.type not in _MERGEABLE_NODES:
            return False
        if world_space and ((node.type == 'VECT_TRANSFORM' and 'OBJECT' in (node.convert_from, node.convert_to))
                            or (node.type == 'NORMAL_MAP' and node.space != 'TANGENT')
                            or (node.type == 'TEX_IMAGE' and node.projection != 'FLAT')):
            return False
        for input_socket in node.inputs:
            pending.extend(sources(input_socket))
    return True


def _material(name):
    material = bpy.data.materials.new(name)
    material.node_tree.nodes.clear()
    if hasattr(material.cycles, "use_bump_map_correction"):
        material.cycles.use_bump_map_correction = False
    return material


def _prune_transport_nodes(material):
    """Remove unlinked preview/image nodes from a temporary transport copy."""
    for owner in (material, material.node_tree):
        animation = owner.animation_data
        if animation and (animation.action or animation.nla_tracks or animation.drivers):
            # Keep animated graphs intact in case an unlinked node drives a variable.
            return
    nodes = material.node_tree.nodes
    incoming = {}
    for link in material.node_tree.links:
        incoming.setdefault(link.to_node, []).append(link.from_node)
    pending = [node for node in nodes if node.type == 'OUTPUT_MATERIAL'
               and node.target in {'ALL', 'CYCLES'}]
    keep = set()
    while pending:
        node = pending.pop()
        if node in keep:
            continue
        keep.add(node)
        pending.extend(incoming.get(node, ()))
    for node in list(nodes):
        if node not in keep:
            nodes.remove(node)


def remove_temporary_materials(materials):
    """Unlink the job's private materials in one Blender database traversal."""
    remaining = [material for material in materials if material.name in bpy.data.materials]
    if remaining:
        bpy.data.batch_remove(ids=remaining)


def diffuse_material(reflectance, image=None, receiver_normal=None):
    """Build a temporary diffuse transport material, with optional depth-0 receiver."""
    material = _material("Source LM temporary transport")
    nodes, links = material.node_tree.nodes, material.node_tree.links
    output = nodes.new("ShaderNodeOutputMaterial")
    transport = nodes.new("ShaderNodeBsdfDiffuse")
    transport.inputs["Color"].default_value = (*reflectance, 1.0)
    transport.inputs["Roughness"].default_value = 0.0
    if image is None:
        links.new(transport.outputs[0], output.inputs["Surface"])
        return material

    receiver = nodes.new("ShaderNodeBsdfDiffuse")
    receiver.inputs["Color"].default_value = (1.0, 1.0, 1.0, 1.0)
    receiver.inputs["Roughness"].default_value = 0.0
    if receiver_normal is not None:
        normal = nodes.new("ShaderNodeCombineXYZ")
        for socket, value in zip(normal.inputs, receiver_normal):
            socket.default_value = value
        links.new(normal.outputs[0], receiver.inputs["Normal"])

    path = nodes.new("ShaderNodeLightPath")
    primary = nodes.new("ShaderNodeMath")
    primary.operation = 'LESS_THAN'
    primary.inputs[1].default_value = 0.5
    links.new(path.outputs["Ray Depth"], primary.inputs[0])
    mix = nodes.new("ShaderNodeMixShader")
    links.new(primary.outputs[0], mix.inputs[0])
    links.new(transport.outputs[0], mix.inputs[1])
    links.new(receiver.outputs[0], mix.inputs[2])
    links.new(mix.outputs[0], output.inputs["Surface"])

    target = nodes.new("ShaderNodeTexImage")
    target.image = image
    target.label = "Bake target (not part of transport)"
    nodes.active = target
    target.select = True
    return material


def surface_transport_material(source, reflectance=(0.5, 0.5, 0.5)):
    """Copy scene shading for bounce transport with stored-lighting previews stripped."""
    if (source is None or (source.get('sbsp_preview') and
                          (not source.node_tree or 'Source basic diffuse' not in source.node_tree.nodes))):
        return diffuse_material(reflectance)
    if not source.node_tree:
        return diffuse_material(tuple(source.diffuse_color[:3]))
    material = source.copy()
    material.name = 'Source LM temporary surface transport'
    material.use_fake_user = False
    if hasattr(material.cycles, 'use_bump_map_correction'):
        material.cycles.use_bump_map_correction = False
    nodes, links = material.node_tree.nodes, material.node_tree.links
    # Shadow proxies and legacy fallback copies must transport light even
    # outside the view layer where the bake mode is active.
    for node in list(nodes):
        socket = _transport_input(node, lambda item: (link.from_socket for link in item.links))
        if socket is None or (surface := _linked_socket(socket)) is None:
            continue
        for output in node.outputs:
            for link in list(output.links):
                links.new(surface, link.to_socket)
    for name in _PREVIEW_SWITCHES:
        switch = nodes.get(name)
        if switch is not None:
            # Bypass the mix itself so no animated driver or stored emission
            # can re-enable the preview during an indirect interaction.
            for link in list(switch.outputs[0].links):
                mix = link.to_node
                if mix.type != 'MIX_SHADER' or link.to_socket != mix.inputs[0]:
                    continue
                surface = mix.inputs[1].links[0].from_socket if mix.inputs[1].is_linked else None
                if surface is not None:
                    for output_link in list(mix.outputs[0].links):
                        links.new(surface, output_link.to_socket)
            switch.outputs[0].driver_remove('default_value')
            switch.outputs[0].default_value = 0
    # A stored env_cubemap is another display of old lighting, not an emitter.
    envmap = nodes.get('$envmap')
    if envmap is not None and envmap.type == 'EMISSION':
        for link in list(envmap.inputs['Strength'].links):
            links.remove(link)
        envmap.inputs['Strength'].default_value = 0
    material['sbsp_use_game_lightmaps'] = False
    material['sbsp_use_baked_vertex_lighting'] = False
    _prune_transport_nodes(material)
    return material


def receiver_material(transport, image=None, receiver_normal=None, *, receiver_attribute=None,
                      use_bake_modes=False, normal_inputs=None):
    """Wrap transport material with a white depth-0 receiver for multi-object bakes."""
    material = transport.copy()
    material.name = 'Source LM temporary receiver'
    material.use_fake_user = False
    if hasattr(material.cycles, 'use_bump_map_correction'):
        material.cycles.use_bump_map_correction = False
    nodes, links = material.node_tree.nodes, material.node_tree.links
    outputs = ([] if use_bake_modes and has_bake_modes(transport) else
               [node for node in nodes if node.type == 'OUTPUT_MATERIAL' and node.target in {'ALL', 'CYCLES'}])
    for output in outputs:
        if not output.inputs['Surface'].is_linked:
            continue
        surface = output.inputs['Surface'].links[0].from_socket
        receiver = nodes.new('ShaderNodeBsdfDiffuse')
        receiver.name = 'Source bake white primary receiver'
        receiver.inputs['Color'].default_value = (1, 1, 1, 1)
        if receiver_attribute is not None:
            normal = nodes.new('ShaderNodeAttribute')
            normal.attribute_name = receiver_attribute
            links.new(normal.outputs['Vector'], receiver.inputs['Normal'])
        elif receiver_normal is not None:
            normal = nodes.new('ShaderNodeCombineXYZ')
            for socket, value in zip(normal.inputs, receiver_normal):
                socket.default_value = value
            if normal_inputs is not None:
                normal_inputs.append(normal.inputs)
            links.new(normal.outputs[0], receiver.inputs['Normal'])
        path = nodes.new('ShaderNodeLightPath')
        primary = nodes.new('ShaderNodeMath'); primary.operation = 'LESS_THAN'
        primary.inputs[1].default_value = 0.5
        links.new(path.outputs['Ray Depth'], primary.inputs[0])
        mix = nodes.new('ShaderNodeMixShader')
        links.new(primary.outputs[0], mix.inputs[0])
        links.new(surface, mix.inputs[1])
        links.new(receiver.outputs[0], mix.inputs[2])
        links.new(mix.outputs[0], output.inputs['Surface'])
    if image is not None:
        for node in nodes:
            node.select = False
        target = nodes.new('ShaderNodeTexImage')
        target.image = image
        target.label = 'Bake target (not part of transport)'
        target.select = True
        nodes.active = target
    return material


class ReceiverTargetPool:
    """Reuse receiver graphs while leasing separate image and normal bindings."""

    def __init__(self, *, use_bake_modes=False):
        self.entries = {}
        self.use_bake_modes = use_bake_modes

    def bindings(self, cleanup):
        bound, used = {}, Counter()

        def bind(source, image, normal=None):
            normal = tuple(normal) if normal is not None else None
            variant = (source, normal is not None)
            key = (source, image, normal)
            if key in bound:
                return bound[key]
            pool = self.entries.setdefault(variant, [])
            index = used[variant]
            used[variant] += 1
            if index == len(pool):
                inputs = []
                material = receiver_material(source, image, normal,
                                             use_bake_modes=self.use_bake_modes, normal_inputs=inputs)
                pool.append((material, material.node_tree.nodes.active, inputs))
            material, target, inputs = pool[index]
            cleanup.callback(setattr, target, 'image', None)
            target.image = image
            for sockets in inputs:
                for socket, value in zip(sockets, normal):
                    socket.default_value = value
            bound[key] = (material, target)
            return material, target

        return bind

    def clear(self):
        remove_temporary_materials(material for pool in self.entries.values() for material, _, _ in pool)
        self.entries.clear()


def preview_material(image):
    """Persistent emission preview; bake code replaces it while transporting light."""
    material = _material("Source LM preview")
    material["sbsp_preview"] = True
    nodes, links = material.node_tree.nodes, material.node_tree.links
    uv = nodes.new("ShaderNodeUVMap")
    uv.uv_map = "lightmap_atlas"
    texture = nodes.new("ShaderNodeTexImage")
    texture.image = image
    texture.interpolation = 'Linear'
    texture.extension = 'EXTEND'
    emission = nodes.new("ShaderNodeEmission")
    output = nodes.new("ShaderNodeOutputMaterial")
    links.new(uv.outputs["UV"], texture.inputs["Vector"])
    links.new(texture.outputs["Color"], emission.inputs["Color"])
    diffuse = nodes.new("ShaderNodeBsdfDiffuse")
    links.new(texture.outputs["Color"], diffuse.inputs["Color"])
    links.new(lmg.camera_only_surface(nodes, links, emission.outputs[0], diffuse.outputs[0]), output.inputs["Surface"])
    lmg.set_camera_only_glow(material)
    nodes.active = texture
    return material
