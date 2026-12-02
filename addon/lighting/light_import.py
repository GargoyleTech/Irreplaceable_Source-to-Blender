"""Cycles Source-light shaders and approximate native Eevee lights."""

import json
import math
from pathlib import Path

import bpy
from bpy.app.handlers import persistent
from mathutils import Matrix, Vector

from ..bsp.bsp_io import METERS_PER_HAMMER_UNIT
from ..lightmaps.color_management import source_color
from ..bsp.entity_data import entities_from_blob
from .light_data import (cubemap_samples_from_entities, distance_response,
                         lights_from_document, parse_cubemap_samples, parse_projected_lights,
                         projector_response)
from .light_nodes import (
    GROUP_VERSION, _Graph, _compact_light_math, _sampling_emission,
    projector_group, source_light_group, source_sky_group,
)
from .skybox_assets import MaterialAssets
from ..assets.vtf_texture import TextureLoader


DEFAULT_LIGHT_RADIUS_HAMMER_UNITS = 0.2 / METERS_PER_HAMMER_UNIT
SPOT_CONE_MARGIN_DEGREES = 1.0
EEVEE_REFERENCE_DISTANCE = 256.0
EEVEE_MIN_CUTOFF = 2048.0
EEVEE_MAX_CUTOFF = 8192.0
EEVEE_CUTOFF_BRIGHTNESS = 0.0001
# Source stores a cubemap's location and image resolution, but no influence or
# clipping distances. These are editable Eevee defaults in Hammer units.
EEVEE_PROBE_INFLUENCE = 1024.0
EEVEE_PROBE_CLIP_START = 1.0
EEVEE_PROBE_CLIP_END = 16384.0


def _set_color(node, light):
    maximum = max(light.intensity)
    rgb = tuple(v / maximum for v in light.intensity) if maximum else (0, 0, 0)
    node.inputs['Color'].default_value = source_color((*rgb, 1.0))
    node.inputs['Source Intensity'].default_value = maximum


def _metadata(item, light, import_context):
    for key, value in import_context.items():
        item['sbsp_' + key] = value
    item['sbsp_kind'] = 'light'
    item['sbsp_light_type'] = light.kind
    item['sbsp_light_source'] = light.source
    item['sbsp_worldlight_index'] = light.index
    item['sbsp_entity_index'] = light.entity_index
    item['sbsp_light_style'] = light.style
    item['sbsp_light_flags'] = light.flags
    item['sbsp_light_texinfo'] = light.texinfo
    item['sbsp_light_owner'] = light.owner
    item['sbsp_shadow_cast_offset'] = light.shadow_offset
    item['sbsp_entity_properties'] = json.dumps(light.properties, sort_keys=True)


def _configure_spot_cone(data, node):
    """Drive a zero-blend native Spot cone slightly wider than Source's outer cone for Light Tree."""
    outer = node.inputs['Outer Cone (degrees)']
    margin = math.radians(SPOT_CONE_MARGIN_DEGREES)
    # acos(cos(angle)) also matches the shader for edited negative/wrapped
    # angles. The positive forward cosine limits Source emission to 90 degrees.
    half_angle = math.acos(math.cos(math.radians(outer.default_value)))
    data.spot_size = min(math.pi, 2.0 * (half_angle + margin))
    data.spot_blend = 0.0
    driver = data.driver_add('spot_size').driver
    driver.type = 'SCRIPTED'
    variable = driver.variables.new()
    variable.name = 'outer'
    variable.type = 'SINGLE_PROP'
    target = variable.targets[0]
    target.id_type = 'LIGHT'
    target.id = data
    target.data_path = 'node_tree.' + outer.path_from_id('default_value')
    driver.expression = (f'min({math.pi!r}, 2 * (acos(cos(outer * '
                         f'{math.pi / 180.0!r})) + {margin!r}))')
    # The carrier enforces spotlight support independently of this shader flag.
    node.inputs['Spot'].hide = True


def create_source_light(light, collection, import_context, units_scale=1.0, *, normalize_direction=False):
    # Native spots give Light Tree a directional bound. Source's smaller cone
    # and complete angular/distance response still come from the shader nodes.
    name = light.name or f'Source {light.kind.title()} {light.index if light.index >= 0 else light.entity_index}'
    carrier = light.kind if light.kind in {'SUN', 'SPOT'} else 'POINT'
    data = bpy.data.lights.new(name, carrier)
    data.energy = 1.0
    data.color = (1.0, 1.0, 1.0)
    if hasattr(data, 'normalize'):
        data.normalize = True
    data.use_shadow = True
    if light.kind != 'SUN':
        data.shadow_soft_size = DEFAULT_LIGHT_RADIUS_HAMMER_UNITS * units_scale
        data.use_soft_falloff = False
        data.use_custom_distance = False
    else:
        data.angle = math.radians(min(180.0, light.sun_spread * 2.0))
    obj = bpy.data.objects.new(name, data)
    collection.objects.link(obj)
    obj.location = Vector(light.origin) * units_scale
    direction = Vector(light.direction)
    if direction.length > 1.0e-10:
        obj.rotation_euler = direction.to_track_quat('-Z', 'Y').to_euler()
    _metadata(obj, light, import_context)
    _metadata(data, light, import_context)
    obj['sbsp_light_engine'] = data['sbsp_light_engine'] = 'CYCLES'
    tree = data.node_tree
    tree.nodes.clear()
    node = tree.nodes.new('ShaderNodeGroup')
    node.name, node.label, node.width = 'Source Light', 'Source SDK Light Controls', 310
    node.node_tree = (source_sky_group() if light.kind == 'SUN'
                      else source_light_group(normalize_direction=normalize_direction or light.kind == 'SPOT'))
    _set_color(node, light)
    if light.kind == 'SUN':
        node.inputs['Cycles Conversion'].default_value = math.pi
    else:
        for key, value in {
            'Enabled': float(not light.start_disabled),
            'Source Units per Blender Unit': 1.0 / units_scale,
            'Constant': light.constant, 'Linear': light.linear, 'Quadratic': light.quadratic,
            'Fade Start': light.fade_start, 'Fade End': light.fade_end,
            'Falloff Cap Distance': light.cap_distance, 'Cutoff Distance': light.radius,
            'Spot': float(light.kind == 'SPOT'), 'Surface Emitter': float(light.kind == 'SURFACE'),
            'Inner Cone (degrees)': math.degrees(math.acos(max(-1.0, min(1.0, light.inner_cos)))),
            'Outer Cone (degrees)': math.degrees(math.acos(max(-1.0, min(1.0, light.outer_cos)))),
            'Exponent': light.exponent,
        }.items():
            node.inputs[key].default_value = value
        if light.kind == 'SPOT':
            _configure_spot_cone(data, node)
    output = tree.nodes.new('ShaderNodeOutputLight')
    output.location = (420, 0)
    tree.links.new(node.outputs['Light'], output.inputs['Surface'])
    return obj


def _eevee_reference_distance(light):
    """Choose a representative Source distance within any finite light range."""
    distance = EEVEE_REFERENCE_DISTANCE
    if light.radius > 0:
        distance = min(distance, max(1.0, light.radius * 0.5))
    if light.fade_end > light.fade_start and light.fade_end > 0:
        distance = min(distance, max(1.0, light.fade_end * 0.5))
    return distance


def _eevee_cutoff_distance(light, reference, maximum, response):
    """Avoid Eevee's default brightness culling on dim, long-range lights."""
    limits = []
    if light.radius > 0:
        limits.append(light.radius)
    if light.fade_end > light.fade_start and light.fade_end > 0:
        limits.append(light.fade_end)
    if limits:
        return min(limits)
    distance = reference * math.sqrt(maximum * abs(response) / EEVEE_CUTOFF_BRIGHTNESS)
    return min(EEVEE_MAX_CUTOFF, max(EEVEE_MIN_CUTOFF, distance))


def create_eevee_light(light, collection, import_context, units_scale=1.0):
    """Approximate a Source light with native Eevee settings calibrated on-axis at reference distance."""
    name = light.name or f'Source {light.kind.title()} {light.index if light.index >= 0 else light.entity_index}'
    carrier = 'SUN' if light.kind == 'SUN' else 'SPOT' if light.kind in ('SPOT', 'SURFACE') else 'POINT'
    data = bpy.data.lights.new(name + ' (Eevee)', carrier)
    data.use_shadow = True
    if hasattr(data, 'normalize'):
        data.normalize = True
    maximum = max(light.intensity)
    rgb = tuple(channel / maximum for channel in light.intensity) if maximum else (0, 0, 0)
    data.color = source_color(rgb)
    if light.kind == 'SUN':
        reference = 0.0
        power = maximum * math.pi
        data.angle = math.radians(min(180.0, light.sun_spread * 2.0))
    else:
        reference = _eevee_reference_distance(light)
        response = distance_response(light, reference)
        power = maximum * (4.0 * math.pi * math.pi) * response * (reference * units_scale) ** 2
        data.shadow_soft_size = DEFAULT_LIGHT_RADIUS_HAMMER_UNITS * units_scale
        data.use_soft_falloff = False
        data.use_custom_distance = True
        data.cutoff_distance = _eevee_cutoff_distance(light, reference, maximum, response) * units_scale
        if carrier == 'SPOT':
            if light.kind == 'SURFACE':
                outer, inner = math.pi / 2, 0.0
            else:
                outer = math.acos(max(-1.0, min(1.0, light.outer_cos)))
                inner = math.acos(max(-1.0, min(1.0, light.inner_cos)))
            outer = min(math.pi / 2, max(1.0e-6, outer))
            data.spot_size = 2.0 * outer
            data.spot_blend = max(0.0, min(1.0, 1.0 - inner / outer))
    data.energy = 0.0 if light.start_disabled else power
    data['sbsp_eevee_source_power'] = power
    data['sbsp_eevee_unscaled_power'] = data.energy
    data['sbsp_eevee_reference_distance'] = reference
    if getattr(data, 'use_custom_distance', False):
        data['sbsp_eevee_unscaled_cutoff'] = data.cutoff_distance
    obj = bpy.data.objects.new(name + ' (Eevee)', data)
    collection.objects.link(obj)
    obj.location = Vector(light.origin) * units_scale
    direction = Vector(light.direction)
    if direction.length > 1.0e-10:
        obj.rotation_euler = direction.to_track_quat('-Z', 'Y').to_euler()
    _metadata(obj, light, import_context)
    _metadata(data, light, import_context)
    obj['sbsp_light_engine'] = data['sbsp_light_engine'] = 'EEVEE'
    return obj


def _projector_rotation(light, targets):
    """Source AngleVectors, with Blender's -Z as forward and +Y as up."""
    target = targets.get(light.properties.get('target', ''))
    if target:
        direction = Vector(target) - Vector(light.origin)
        if direction.length > 1.0e-10:
            return direction.to_track_quat('-Z', 'Y').to_euler()
    pitch, yaw, roll = map(math.radians, light.angles)
    sp, cp, sy, cy, sr, cr = math.sin(pitch), math.cos(pitch), math.sin(yaw), math.cos(yaw), math.sin(roll), math.cos(roll)
    forward = Vector((cp * cy, cp * sy, -sp))
    right = Vector((-sr * sp * cy + cr * sy, -sr * sp * sy - cr * cy, -sr * cp))
    up = Vector((cr * sp * cy + sr * sy, cr * sp * sy - sr * cy, cr * cp))
    return Matrix((right, up, -forward)).transposed().to_euler()


def create_projected_light(light, collection, import_context, image, targets, units_scale, engine):
    name = light.name or f'Source Projected Light {light.entity_index}'
    if engine == 'EEVEE':
        name += ' (Eevee)'
    data = bpy.data.lights.new(name, 'SPOT')
    data.use_shadow = light.shadows
    data.shadow_soft_size = DEFAULT_LIGHT_RADIUS_HAMMER_UNITS * units_scale
    data.use_soft_falloff = False
    if hasattr(data, 'normalize'):
        data.normalize = True
    maximum = max(light.intensity)
    rgb = tuple(v / maximum for v in light.intensity) if maximum else (0.0, 0.0, 0.0)
    if engine == 'CYCLES':
        data.energy = 1.0
        data.color = (1.0, 1.0, 1.0)
        data.use_custom_distance = False
        # The circumscribed carrier contains the corners of Source's square.
        data.spot_size = min(math.pi, 2.0 * math.atan(math.sqrt(2.0) * math.tan(math.radians(light.fov / 2.0)))
                             + math.radians(2.0))
        data.spot_blend = 0.0
        tree = data.node_tree
        tree.nodes.clear()
        node = tree.nodes.new('ShaderNodeGroup')
        node.name, node.label, node.width = 'Source Projector', 'Source Projected Light Controls', 310
        node.node_tree = projector_group(image)
        node.inputs['Color'].default_value = source_color((*rgb, 1.0))
        for key, value in {'Source Intensity': maximum, 'Enabled': float(light.enabled),
                           'Source Units per Blender Unit': 1.0 / units_scale, 'FOV (degrees)': light.fov,
                           'Near Distance': light.near, 'Far Distance': light.far}.items():
            node.inputs[key].default_value = value
        output = tree.nodes.new('ShaderNodeOutputLight')
        output.location = (420, 0)
        tree.links.new(node.outputs['Light'], output.inputs['Surface'])
        # Keep the carrier wide enough when the exposed FOV is edited.
        driver = data.driver_add('spot_size').driver
        variable = driver.variables.new(); variable.name = 'fov'; variable.type = 'SINGLE_PROP'
        variable.targets[0].id_type = 'LIGHT'; variable.targets[0].id = data
        variable.targets[0].data_path = 'node_tree.' + node.inputs['FOV (degrees)'].path_from_id('default_value')
        driver.expression = (f'min({math.pi!r}, 2 * atan(sqrt(2) * tan(max(0.1, '
                             f'min(170, fov)) * {math.pi / 360.0!r})) + {math.radians(2)!r})')
    else:
        # Eevee does not execute light shaders, so use a native circular spot
        # calibrated on its axis at a representative distance.
        data.color = source_color(rgb)
        data.spot_size = math.radians(light.fov)
        data.spot_blend = 0.15
        reference = min(256.0, light.far * 0.5)
        power = maximum * 4.0 * math.pi * math.pi * projector_response(reference, light.far) * (reference * units_scale) ** 2
        data.energy = power if light.enabled else 0.0
        data.use_custom_distance = True
        data.cutoff_distance = light.far * units_scale
        data['sbsp_eevee_source_power'] = power
        data['sbsp_eevee_unscaled_power'] = data.energy
        data['sbsp_eevee_unscaled_cutoff'] = data.cutoff_distance
        data['sbsp_eevee_reference_distance'] = reference
    obj = bpy.data.objects.new(name, data)
    collection.objects.link(obj)
    obj.location = Vector(light.origin) * units_scale
    obj.rotation_euler = _projector_rotation(light, targets)
    for item in (obj, data):
        for key, value in import_context.items():
            item['sbsp_' + key] = value
        item['sbsp_kind'] = 'light'
        item['sbsp_light_type'] = 'PROJECTED'
        item['sbsp_light_source'] = 'entity'
        item['sbsp_worldlight_index'] = -1
        item['sbsp_entity_index'] = light.entity_index
        item['sbsp_projected_texture'] = light.texture
        item['sbsp_entity_properties'] = json.dumps(light.properties, sort_keys=True)
        item['sbsp_light_engine'] = engine
    return obj


def create_eevee_reflection_probe(sample, collection, import_context, units_scale=1.0):
    """Capture a live Eevee reflection at a Source cubemap sample position."""
    name = f'Source Cubemap {sample.index}'
    data = bpy.data.lightprobes.new(name, 'SPHERE')
    data.influence_distance = EEVEE_PROBE_INFLUENCE * units_scale
    data.clip_start = max(1.0e-6, EEVEE_PROBE_CLIP_START * units_scale)
    data.clip_end = max(data.clip_start, EEVEE_PROBE_CLIP_END * units_scale)
    data['sbsp_probe_unscaled_clip_start'] = data.clip_start
    data['sbsp_probe_unscaled_clip_end'] = data.clip_end
    data.show_influence = False
    obj = bpy.data.objects.new(name, data)
    collection.objects.link(obj)
    obj.location = Vector(sample.origin) * units_scale
    for item in (obj, data):
        for key, value in import_context.items():
            item['sbsp_' + key] = value
        item['sbsp_kind'] = 'reflection_probe'
        item['sbsp_light_engine'] = 'EEVEE'
        item['sbsp_cubemap_index'] = sample.index
        item['sbsp_cubemap_source'] = sample.source
        item['sbsp_cubemap_size'] = sample.size
        item['sbsp_cubemap_origin'] = sample.origin
    return obj


def _layer_collection(root, collection):
    if root.collection == collection:
        return root
    for child in root.children:
        result = _layer_collection(child, collection)
        if result is not None:
            return result
    return None


def set_light_collection_defaults(scene, cycles, eevee, engine=None):
    """Choose new collection exclusions once, leaving later user edits alone."""
    use_eevee = (engine or scene.render.engine) == 'BLENDER_EEVEE'
    for view_layer in scene.view_layers:
        for collection, enabled in ((cycles, not use_eevee), (eevee, use_eevee)):
            layer = _layer_collection(view_layer.layer_collection, collection)
            if layer is not None:
                layer.exclude = not enabled


def _ambient_world(context, lights, import_context):
    if not lights:
        return None
    # Work on an import-owned copy, preserving all existing World nodes.
    old = context.scene.world
    world = old.copy() if old else bpy.data.worlds.new('Source BSP World')
    world.name = 'Source BSP World'
    context.scene.world = world
    tree = world.node_tree
    output = next((n for n in tree.nodes if n.type == 'OUTPUT_WORLD' and n.is_active_output), None)
    if output is None:
        output = tree.nodes.new('ShaderNodeOutputWorld')
    previous = output.inputs['Surface'].links[0].from_socket if output.inputs['Surface'].is_linked else None
    # A freshly created World gets a default gray background. Its intensity is
    # not part of the imported light_environment.
    if old is None:
        previous = None
    for light in lights:
        node = tree.nodes.new('ShaderNodeGroup')
        node.name, node.label, node.width = 'Source Sky Ambient', 'Source Sky Ambient (approximation)', 290
        node.node_tree = source_sky_group()
        _set_color(node, light)
        _metadata(node, light, import_context)
        node.location = (output.location.x - 650, output.location.y - 300)
        if previous:
            add = tree.nodes.new('ShaderNodeAddShader')
            add.location = (output.location.x - 260, output.location.y)
            tree.links.new(previous, add.inputs[0])
            tree.links.new(node.outputs['Background'], add.inputs[1])
            previous = add.outputs[0]
        else:
            previous = node.outputs['Background']
    tree.links.new(previous, output.inputs['Surface'])
    return world


def import_source_lights(context, document, import_context, units_scale=1.0, parsed=None, *,
                         normalize_direction=False, game_path='', mount=None):
    if not math.isfinite(units_scale) or units_scale <= 0:
        raise ValueError('Light import requires a positive geometry unit scale')
    lights, warnings = parsed if parsed is not None else lights_from_document(document)
    warnings = list(warnings)
    entities = entities_from_blob(document.lump_bytes(0)) if hasattr(document, 'lump_bytes') else []
    projected = parse_projected_lights(entities)
    cubemaps = []
    if hasattr(document, 'lump_bytes'):
        try:
            blob = document.lump_bytes(42)
            cubemaps = parse_cubemap_samples(blob) if blob else cubemap_samples_from_entities(entities)
        except (ValueError, OSError) as error:
            warnings.append(f'Could not read Source cubemap locations ({error}); reflection probes were skipped.')
    targets = {}
    for entity in entities:
        if entity.get('targetname') and entity.get('origin'):
            try:
                position = tuple(float(v) for v in entity['origin'].split())
                if len(position) == 3 and all(math.isfinite(v) for v in position):
                    targets.setdefault(entity['targetname'], position)
            except ValueError:
                pass
    # Let lighting rays pass through sky faces to reach the Sun/World while keeping camera visibility.
    for obj in context.scene.objects:
        if (obj.type == 'MESH' and obj.get('sbsp_sky')
                and obj.get('sbsp_import_id') == import_context['import_id']):
            for attribute in ('visible_shadow', 'visible_diffuse', 'visible_glossy',
                              'visible_transmission', 'visible_volume_scatter'):
                setattr(obj, attribute, False)
            obj['sbsp_sky_light_passthrough'] = True
    collection = bpy.data.collections.new('Source BSP Lights - ' + Path(document.path).stem)
    context.scene.collection.children.link(collection)
    collection['sbsp_kind'] = 'light_collection'
    for key, value in import_context.items():
        collection['sbsp_' + key] = value
    cycles = bpy.data.collections.new('Source Lights - Cycles')
    eevee = bpy.data.collections.new('Source Lights - Eevee')
    collection.children.link(cycles)
    collection.children.link(eevee)
    for name, child in (('CYCLES', cycles), ('EEVEE', eevee)):
        child['sbsp_light_engine'] = name
        for key, value in import_context.items():
            child['sbsp_' + key] = value
    objects = [create_source_light(light, cycles, import_context, units_scale,
                                   normalize_direction=normalize_direction)
               for light in lights if light.kind != 'AMBIENT']
    eevee_objects = [create_eevee_light(light, eevee, import_context, units_scale)
                     for light in lights if light.kind != 'AMBIENT']
    reflection_probes = [create_eevee_reflection_probe(sample, eevee, import_context, units_scale)
                         for sample in cubemaps]
    if projected:
        assets = MaterialAssets(document, game_path, mount=mount)
        loader = None
        images = {}
        try:
            for light in projected:
                properties = light.properties
                if properties.get('simpleprojection', '0') not in ('', '0', '0.0'):
                    warnings.append(f'Projected texture {light.name or light.entity_index}: simple non-light projections are not imported.')
                    continue
                image = None
                if light.texture not in images:
                    try:
                        asset = assets.find(light.texture, '.vtf')
                        if asset is None:
                            raise FileNotFoundError(light.texture)
                        if loader is None:
                            loader = TextureLoader()
                        images[light.texture] = loader.load_bytes(asset.data, asset.source, 'base')
                    except Exception as error:
                        # Asset decoding is optional; keep the light usable if
                        # the texture or VTF format is unavailable.
                        images[light.texture] = None
                        warnings.append(f'Projected texture {light.texture} could not be loaded ({error}); using a plain beam.')
                image = images[light.texture]
                objects.append(create_projected_light(light, cycles, import_context, image, targets, units_scale, 'CYCLES'))
                eevee_objects.append(create_projected_light(light, eevee, import_context, image, targets, units_scale, 'EEVEE'))
                if (properties.get('lightonlytarget', '0') != '0' or properties.get('lightworld', '1') == '0'
                        or properties.get('cameraspace', '0') != '0'):
                    warnings.append(f'Projected light {light.name or light.entity_index}: target/world filtering and camera-space are not simulated.')
                if properties.get('target') and properties['target'] not in targets:
                    warnings.append(f'Projected light {light.name or light.entity_index}: target was not found; using the authored angles.')
            warnings.append('Eevee projected lights use circular native spots; their textures and exact Source falloff require Cycles.')
        finally:
            assets.close()
    set_light_collection_defaults(context.scene, cycles, eevee)
    ambient = [light for light in lights if light.kind == 'AMBIENT' and any(light.intensity)]
    world = _ambient_world(context, ambient, import_context)
    if ambient:
        warnings.append('Sky ambient uses a World background; Source sky-brush/PVS visibility is approximated by Cycles occlusion.')
    if any(light.style for light in lights):
        warnings.append('Light styles are imported at full brightness; initially dark lights are disabled. Source style animation is not evaluated.')
    for warning in warnings:
        print('[Source BSP Lights] ' + warning)
    return {'objects': objects, 'eevee_objects': eevee_objects, 'cycles_collection': cycles,
            'eevee_collection': eevee, 'initial_engine': context.scene.render.engine,
            'reflection_probes': reflection_probes, 'ambient': len(ambient), 'world': world, 'warnings': warnings}


@persistent
def upgrade_light_sampling(_unused=None):
    """Repair/compact owned v1-v5 groups, retaining instances and input values."""
    upgraded = 0
    groups = getattr(bpy.data, 'node_groups', ())
    for group in groups:
        if (group.library is not None or group.get('sbsp_kind') != 'light_response'
                or group.get('sbsp_light_group_version') not in (1, 2, 3, 4, 5)
                or group.animation_data is not None):
            continue
        emission = group.nodes.get('Source light emission')
        inputs = group.nodes.get('Source controls')
        if not emission or not inputs or not emission.inputs['Strength'].is_linked:
            continue
        final = emission.inputs['Strength'].links[0].from_node
        if (final.bl_idname != 'ShaderNodeMath' or final.operation != 'MULTIPLY'
                or not all(socket.is_linked for socket in final.inputs[:2])):
            continue  # A different custom graph cannot be migrated reliably.
        strength = final.inputs[0].links[0].from_socket
        if group['sbsp_light_group_version'] == 1:
            response = final.inputs[1].links[0].from_socket
        else:
            if not emission.inputs['Color'].is_linked:
                continue
            color = emission.inputs['Color'].links[0].from_node
            if (color.bl_idname != 'ShaderNodeVectorMath' or color.operation != 'SCALE'
                    or not color.inputs['Scale'].is_linked):
                continue
            gain = color.inputs['Scale'].links[0].from_node
            if (gain.bl_idname != 'ShaderNodeMath' or gain.operation != 'DIVIDE'
                    or not all(socket.is_linked for socket in gain.inputs[:2])
                    or gain.inputs[1].links[0].from_socket != final.inputs[1].links[0].from_socket):
                continue
            response = gain.inputs[0].links[0].from_socket
        guard = group.nodes.get('Guard zero denominator')
        attenuation = group.nodes.get('Source distance attenuation')
        if (not guard or guard.bl_idname != 'ShaderNodeMath' or guard.operation != 'MAXIMUM'
                or not guard.inputs[0].is_linked or guard.inputs[1].is_linked
                or not math.isclose(guard.inputs[1].default_value, 1.0e-20, rel_tol=1.0e-6)
                or not attenuation or attenuation.bl_idname != 'ShaderNodeMath'
                or attenuation.operation != 'DIVIDE' or not attenuation.inputs[1].is_linked
                or attenuation.inputs[1].links[0].from_node != guard):
            continue
        denominator = guard.inputs[0].links[0].from_socket
        signed = attenuation.inputs[0].is_linked
        if signed:
            # Also accept an already repaired response when upgrading v1
            # sampling wiring in an otherwise current group.
            sign = attenuation.inputs[0].links[0].from_node
            magnitude = denominator.node
            if (sign.bl_idname != 'ShaderNodeMath' or sign.operation != 'SIGN'
                    or magnitude.bl_idname != 'ShaderNodeMath' or magnitude.operation != 'ABSOLUTE'
                    or not sign.inputs[0].is_linked or not magnitude.inputs[0].is_linked
                    or sign.inputs[0].links[0].from_socket != magnitude.inputs[0].links[0].from_socket):
                continue
        elif attenuation.inputs[0].default_value != 1.0:
            continue
        if group['sbsp_light_group_version'] in (3, 4, 5):
            _compact_light_math(group)
            group['sbsp_light_group_version'] = GROUP_VERSION
            group.update_tag()
            upgraded += 1
            continue
        graph = _Graph(group)
        graph.depth = {node.name: round(node.location.x / 215) for node in group.nodes}
        for depth in graph.depth.values():
            graph.rows[depth] = graph.rows.get(depth, 0) + 1
        if not signed:
            magnitude = graph.math('ABSOLUTE', denominator, label='Source distance attenuation magnitude')
            sign = graph.math('SIGN', denominator, label='Source distance attenuation sign')
            group.links.new(magnitude, guard.inputs[0])
            group.links.new(sign, attenuation.inputs[0])
        _sampling_emission(graph, inputs.outputs, strength, response, emission)
        _compact_light_math(group)
        # Keep the former final-multiply node for custom downstream links.
        # Group controls and links outside the owned response stay intact.
        group['sbsp_light_group_version'] = GROUP_VERSION
        group.update_tag()
        upgraded += 1
    if upgraded:
        print(f'[Source BSP Lights] Updated falloff and Cycles sampling in {upgraded} Source light groups')
    return upgraded


upgrade_light_sampling.sbsp_light_sampling_handler = True


def _deferred_sampling_upgrade():
    if not hasattr(bpy.data, 'node_groups'):
        return 0.1
    upgrade_light_sampling()
    return None


def register():
    for handler in tuple(bpy.app.handlers.load_post):
        if getattr(handler, 'sbsp_light_sampling_handler', False):
            bpy.app.handlers.load_post.remove(handler)
    bpy.app.handlers.load_post.append(upgrade_light_sampling)
    if hasattr(bpy.data, 'node_groups'):
        upgrade_light_sampling()
    elif not bpy.app.timers.is_registered(_deferred_sampling_upgrade):
        # Blender restricts bpy.data while enabling add-ons/F8. Repair only
        # after registration has returned and the real scene is accessible.
        bpy.app.timers.register(_deferred_sampling_upgrade, first_interval=0.0)


def unregister():
    if bpy.app.timers.is_registered(_deferred_sampling_upgrade):
        bpy.app.timers.unregister(_deferred_sampling_upgrade)
    for handler in tuple(bpy.app.handlers.load_post):
        if getattr(handler, 'sbsp_light_sampling_handler', False):
            bpy.app.handlers.load_post.remove(handler)
