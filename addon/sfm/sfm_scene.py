"""Blender approximations for SFM scene lights and constraints."""
import math

import bpy
from mathutils import Matrix


# SFM lights, like cameras, point along Source +X; Blender points down -Z.
_LIGHT_ROT = Matrix(((0, 0, -1), (-1, 0, 0), (0, 1, 0))).to_quaternion()


def _float(value, fallback=0.0):
    try:
        return float(value)
    except (TypeError, ValueError):
        return fallback


def _color(value):
    try:
        channels = [float(v) / 255 for v in (value.split() if isinstance(value, str) else value)][:3]
        if len(channels) != 3:
            raise ValueError
        # Source DMX color bytes are display-referred; Blender lights use linear RGB.
        return tuple(v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4
                     for v in (max(0, min(1, c)) for c in channels))
    except (TypeError, ValueError):
        return (1.0, 1.0, 1.0)


def light_property(data, attr, value, scale=1.0):
    """Apply an SFM light attribute and return its Blender data path, or None if unsupported."""
    if attr == 'color':
        data.color = _color(value)
        return 'color'
    if attr == 'intensity':
        multiplier = 1.0 if data.type == 'SUN' else 1000.0 * scale * scale
        data.energy = max(0.0, _float(value)) * multiplier
        return 'energy'
    if attr in ('horizontalFOV', 'verticalFOV') and data.type == 'SPOT':
        # Blender spots are circular; use the horizontal angle.
        if attr != 'horizontalFOV':
            return None
        data.spot_size = max(0.001, min(math.pi, math.radians(_float(value, 45.0))))
        return 'spot_size'
    if attr == 'spotOuterAngle' and data.type == 'SPOT':
        data.spot_size = max(.001, min(math.pi, math.radians(_float(value, 90.0))))
        return 'spot_size'
    if attr == 'spotInnerAngle' and data.type == 'SPOT':
        inner = math.radians(max(0, _float(value, 60.0)))
        data.spot_blend = max(0, min(1, 1 - inner / data.spot_size))
        return 'spot_blend'
    if attr == 'radius' and data.type != 'SUN':
        data.shadow_soft_size = max(0.0, _float(value) * scale)
        return 'shadow_soft_size'
    if attr in ('maxDistance', 'farZAtten') and data.type != 'SUN':
        data.use_custom_distance = True
        data.cutoff_distance = max(0.001, _float(value) * scale)
        return 'cutoff_distance'
    if attr == 'castsShadows' and hasattr(data, 'use_shadow'):
        data.use_shadow = str(value).lower() == 'true' or bool(_float(value))
        return 'use_shadow'
    return None


def _projected_texture(data, texture_name, mount, scale, near):
    """Reuse BSP's Cycles square-frustum projector for a mounted VTF."""
    if not texture_name or not mount:
        return False
    from ..assets.vtf_texture import TextureLoader
    from ..lighting.light_nodes import projector_group

    path = texture_name.replace('\\', '/').lstrip('/')
    if path.lower().startswith('materials/'):
        path = path[10:]
    path = path.removesuffix('.vtf')
    asset = mount.find('materials/' + path + '.vtf')
    if not asset:
        return False
    image = TextureLoader().load_bytes(asset.data, asset.source, 'base')
    tree = data.node_tree
    if tree is None:
        data.use_nodes = True
        tree = data.node_tree
    tree.nodes.clear()
    node = tree.nodes.new('ShaderNodeGroup')
    node.name = 'Source Projector'
    node.node_tree = projector_group(image)
    node.inputs['Source Units per Blender Unit'].default_value = 1.0 / max(scale, 1e-10)
    node.inputs['Near Distance'].default_value = max(0.001, near)
    output = tree.nodes.new('ShaderNodeOutputLight')
    tree.links.new(node.outputs['Light'], output.inputs['Surface'])

    # Drivers keep the reused Cycles shader in step with the native properties
    # and their animation curves; Eevee continues to show a plain spot.
    def drive(socket, path, expression='v', index=None):
        driver = socket.driver_add('default_value', index).driver if index is not None else socket.driver_add('default_value').driver
        variable = driver.variables.new()
        variable.name = 'v'
        variable.type = 'SINGLE_PROP'
        variable.targets[0].id_type = 'LIGHT'
        variable.targets[0].id = data
        variable.targets[0].data_path = path
        driver.expression = expression

    for i in range(3):
        drive(node.inputs['Color'], 'color[%d]' % i, index=i)
    drive(node.inputs['Source Intensity'], 'energy', 'v / %r' % max(1000 * scale * scale, 1e-10))
    drive(node.inputs['FOV (degrees)'], 'spot_size', 'v * %r' % (180 / math.pi))
    drive(node.inputs['Far Distance'], 'cutoff_distance', 'v / %r' % max(scale, 1e-10))
    data['sfm_texture_projection'] = 'Cycles'
    return True


def make_light(element, obj, collection, scale=1.0, mount=None):
    """Create a light under the already transformed SFM DAG object."""
    name = element.get('name', 'Light')
    kind = {'DmeProjectedLight': 'SPOT', 'DmeSpotLight': 'SPOT',
            'DmeDirectionalLight': 'SUN'}.get(element.type, 'POINT')
    data = bpy.data.lights.new(name, kind)
    light_property(data, 'intensity', 1.0, scale)
    light = bpy.data.objects.new(name + ' Light', data)
    collection.objects.link(light)
    light.parent = obj
    if kind in ('SPOT', 'SUN'):
        light.rotation_mode = 'QUATERNION'
        light.rotation_quaternion = _LIGHT_ROT
    if kind == 'SPOT':
        data.spot_blend = 0.0
    for attr in ('color', 'intensity', 'horizontalFOV', 'spotOuterAngle', 'spotInnerAngle',
                 'radius', 'maxDistance', 'castsShadows'):
        value = element.get(attr)
        if value is not None:
            light_property(data, attr, value, scale)
    for attr in ('texture', 'verticalFOV', 'linearAttenuation', 'quadraticAttenuation',
                 'constantAttenuation', 'uberlight', 'volumetric'):
        value = element.get(attr)
        if value is not None:
            light['sfm_' + attr] = value
    if kind == 'SPOT' and element.get('texture'):
        try:
            if not _projected_texture(data, element.get('texture'), mount, scale, _float(element.get('minDistance'), 4.0)):
                light['sfm_texture_warning'] = 'Projected VTF unavailable; using plain spot'
        except (OSError, ValueError, RuntimeError) as ex:
            light['sfm_texture_warning'] = str(ex)
    return light


def _binding(bindings, element):
    if element is None:
        return None
    value = bindings.get(element.get('id'))
    if value is None:
        transform = element.get('transform')
        if hasattr(transform, 'get'):
            value = bindings.get(transform.get('id'))
        elif transform:
            value = bindings.get(transform)
    return value


def _constraint_target(constraint, binding):
    if isinstance(binding, tuple):
        constraint.target, constraint.subtarget = binding
    else:
        constraint.target = binding


def _tuple(value, count, default):
    try:
        vals = tuple(float(v) for v in (value.split() if isinstance(value, str) else value))
        return vals if len(vals) == count else default
    except (ValueError, TypeError):
        return default


def apply_constraints(doc, film, objects, warnings, scale=1.0):
    """Translate single-target SFM point/orient/parent/aim constraints -> channel bindings."""
    kinds = {'DmeRigPointConstraintOperator': 'POINT',
             'DmeRigOrientConstraintOperator': 'ORIENT',
             'DmeRigParentConstraintOperator': 'PARENT',
             'DmeRigAimConstraintOperator': 'AIM'}
    if not hasattr(doc, '_sfm_constraint_operators'):
        doc._sfm_constraint_operators = [e for e in doc.elements.values()
                                        if e.type.startswith('DmeRig') and 'ConstraintOperator' in e.type]
    result = []
    for operator in doc._sfm_constraint_operators:
        if operator.type not in kinds:
            continue
        slave = doc.resolve(operator.get('slave'))
        dag = doc.resolve(slave.get('target')) if slave else None
        owner = _binding(objects, dag)
        if not owner:
            continue
        def report(message):
            warnings.append('SFM %s %s: %s' % (kinds[operator.type].lower(), operator.get('name', ''), message))
        targets = [doc.resolve(v) for v in (operator.get('targets') or [])]
        targets = [t for t in targets if t is not None]
        if len(targets) != 1:
            report('multiple or missing targets are unsupported')
            continue
        if str(operator.get('mode', '0')) != '0':
            report('reverse mode is unsupported')
            continue
        target = targets[0]
        target_dag = doc.resolve(target.get('target'))
        binding = _binding(objects, target_dag)
        if not binding:
            report('target was not imported')
            continue
        weight = max(0.0, min(1.0, _float(target.get('targetWeight'), 1.0)))
        offset = _tuple(target.get('vecOffset'), 3, (0, 0, 0))
        rotation = _tuple(target.get('oOffset'), 4, (0, 0, 0, 1))
        kind = kinds[operator.type]
        if kind == 'AIM':
            up = _tuple(operator.get('upVector'), 3, (0, 0, 1))
            aim_offset = _tuple(operator.get('aimOffset'), 4, (0, 0, 0, 1))
            if (any(abs(a-b) > 1e-5 for a,b in zip(up, (0,0,1))) or
                any(abs(a-b) > 1e-5 for a,b in zip(aim_offset, (0,0,0,1))) or
                operator.get('upSpaceTarget') or str(operator.get('upType', '0')) == '3'):
                report('aim offsets and custom up-space are unsupported')
                continue
        # An offset helper reproduces the SDK's different position semantics:
        # point offsets are world-space; parent offsets are target-local.
        rig_or_obj = owner[0] if isinstance(owner, tuple) else owner
        collection = next(iter(rig_or_obj.users_collection), bpy.context.scene.collection)
        helper = bpy.data.objects.new('SFM constraint target', None)
        collection.objects.link(helper)
        helper.empty_display_size = 0.1
        helper.hide_render = True
        helper['sfm_constraint_helper'] = operator.get('id', '')
        from mathutils import Quaternion, Vector
        if kind in ('POINT', 'AIM'):
            helper.location = Vector(offset) * scale
            c = helper.constraints.new('COPY_LOCATION')
            _constraint_target(c, binding)
            c.use_offset = True
        else:
            if isinstance(binding, tuple):
                target_obj, bone_name = binding
                helper.parent = target_obj
                helper.parent_type = 'BONE'
                helper.parent_bone = bone_name
                bone = target_obj.data.bones.get(bone_name)
                tail_fix = Matrix.Translation((0, -bone.length, 0)) if bone else Matrix.Identity(4)
            else:
                helper.parent = binding
                tail_fix = Matrix.Identity(4)
            q = Quaternion((rotation[3], rotation[0], rotation[1], rotation[2]))
            local = q.to_matrix().to_4x4()
            if kind == 'PARENT':
                local.translation = offset
            helper.matrix_basis = tail_fix @ local
        owner_constraints = (owner[0].pose.bones[owner[1]].constraints if isinstance(owner, tuple)
                             else owner.constraints)
        constraint_type = {'POINT':'COPY_LOCATION', 'ORIENT':'COPY_ROTATION',
                           'PARENT':'COPY_TRANSFORMS', 'AIM':'TRACK_TO'}[kind]
        c = owner_constraints.new(constraint_type)
        c.name = 'SFM ' + kind.title()
        c.target = helper
        c.influence = weight
        if kind == 'AIM':
            c.track_axis = 'TRACK_Y'
            c.up_axis = 'UP_Z'
        result.append((slave, owner, target, c))
    unsupported = sorted({e.type for e in doc._sfm_constraint_operators if e.type not in kinds})
    if unsupported:
        message = 'Unsupported SFM rig constraints: ' + ', '.join(unsupported)
        if message not in warnings:
            warnings.append(message)
    return result
