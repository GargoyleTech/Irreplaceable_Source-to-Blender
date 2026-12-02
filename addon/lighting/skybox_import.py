"""Create Cycles ray-portal materials for imported Source sky surfaces."""
import math

import bpy

from ..bsp.entity_data import entities_from_blob
from .skybox_data import SURF_SKY, SURF_SKY2D, SkyAreaIndex, sky_cameras_from_document
from .skybox_nodes import ray_direction


def _node(nodes, kind, name, location):
    node = nodes.new(kind)
    node.name = node.label = name
    node.location = location
    return node


def _sky_emission(nodes, links, sky_group):
    sky = _node(nodes, 'ShaderNodeGroup', 'Source 2D sky', (-20, -420))
    sky.node_tree = sky_group
    links.new(ray_direction(nodes, links), sky.inputs['Direction'])
    emission = _node(nodes, 'ShaderNodeEmission', '2D sky emission', (200, -420))
    links.new(sky.outputs['Color'], emission.inputs['Color'])
    return emission.outputs['Emission']


def portal_material(camera, import_id, sky_group=None, *, root_space=False, sky_control=None):
    """Map a ray's original position into the sky camera's coordinate system."""
    material = bpy.data.materials.new('Source 3D skybox portal')
    material['sbsp_skybox_material'] = 'portal'
    material['sbsp_import_id'] = import_id
    material['sbsp_sky_camera_origin'] = camera['origin']
    material['sbsp_sky_camera_scale'] = camera['scale']
    nodes, links = material.node_tree.nodes, material.node_tree.links
    nodes.clear()
    geometry = _node(nodes, 'ShaderNodeNewGeometry', 'Ray at sky surface', (-900, 220))
    path = _node(nodes, 'ShaderNodeLightPath', 'Ray distance and portal depth', (-900, -120))
    distance = _node(nodes, 'ShaderNodeVectorMath', 'Distance back to ray origin', (-650, 240))
    distance.operation = 'SCALE'
    links.new(geometry.outputs['Incoming'], distance.inputs[0])
    links.new(path.outputs['Ray Length'], distance.inputs[3])
    origin = _node(nodes, 'ShaderNodeVectorMath', 'Original ray origin', (-440, 240))
    origin.operation = 'ADD'
    links.new(geometry.outputs['Position'], origin.inputs[0])
    links.new(distance.outputs['Vector'], origin.inputs[1])
    ray_origin = origin.outputs['Vector']
    if root_space:
        to_map = _node(nodes, 'ShaderNodeVectorTransform', 'World to map coordinates', (-320, 440))
        to_map.vector_type = 'POINT'
        to_map.convert_from, to_map.convert_to = 'WORLD', 'OBJECT'
        links.new(ray_origin, to_map.inputs[0])
        ray_origin = to_map.outputs[0]
    scale = _node(nodes, 'ShaderNodeVectorMath', 'World to sky scale', (-230, 240))
    scale.operation = 'SCALE'
    scale.inputs[3].default_value = 1.0 / camera['scale']
    links.new(ray_origin, scale.inputs[0])
    offset = _node(nodes, 'ShaderNodeVectorMath', 'Sky camera origin', (-20, 240))
    offset.operation = 'ADD'
    offset.inputs[1].default_value = camera['origin']
    if sky_control is not None:
        # Use local space so sky_control moves with any map root transform.
        for component, axis in enumerate(('X', 'Y', 'Z')):
            curve = offset.inputs[1].driver_add('default_value', component)
            driver = curve.driver
            driver.type = 'AVERAGE'
            variable = driver.variables.new()
            variable.type = 'TRANSFORMS'
            target = variable.targets[0]
            target.id = sky_control
            target.transform_type = 'LOC_' + axis
            target.transform_space = 'LOCAL_SPACE'
    links.new(scale.outputs['Vector'], offset.inputs[0])
    portal = _node(nodes, 'ShaderNodeBsdfRayPortal', 'Source 3D Sky Portal', (200, 240))
    sky_origin = offset.outputs['Vector']
    if root_space:
        to_world = _node(nodes, 'ShaderNodeVectorTransform', 'Map to world coordinates', (0, 440))
        to_world.vector_type = 'POINT'
        to_world.convert_from, to_world.convert_to = 'OBJECT', 'WORLD'
        links.new(sky_origin, to_world.inputs[0])
        sky_origin = to_world.outputs[0]
    links.new(sky_origin, portal.inputs['Position'])
    # An unconnected Direction keeps the direction of the incoming ray.
    transparent = _node(nodes, 'ShaderNodeBsdfTransparent', 'Sky background', (200, -100))
    depth = _node(nodes, 'ShaderNodeMath', 'Already through a portal', (-20, -160))
    depth.operation = 'GREATER_THAN'
    depth.inputs[1].default_value = 0.0
    links.new(path.outputs['Portal Depth'], depth.inputs[0])
    fallback = _sky_emission(nodes, links, sky_group) if sky_group else transparent.outputs['BSDF']
    recurse = _node(nodes, 'ShaderNodeMixShader', 'Prevent recursive sky portals', (430, 160))
    links.new(depth.outputs[0], recurse.inputs[0])
    links.new(portal.outputs['BSDF'], recurse.inputs[1])
    links.new(fallback, recurse.inputs[2])
    mix = _node(nodes, 'ShaderNodeMixShader', 'Transparent sky backfaces', (650, 160))
    links.new(geometry.outputs['Backfacing'], mix.inputs[0])
    links.new(recurse.outputs[0], mix.inputs[1])
    links.new(transparent.outputs['BSDF'], mix.inputs[2])
    output = _node(nodes, 'ShaderNodeOutputMaterial', 'Material Output', (870, 160))
    links.new(mix.outputs[0], output.inputs['Surface'])
    return material


def _sky_brush_models(document, sky_area, units_scale):
    """Find separately compiled brush entities whose origins are in the sky."""
    result = set()
    for entity in entities_from_blob(document.lump_bytes(0)):
        model = entity.get('model', '')
        if not model.startswith('*') or not model[1:].isdigit():
            continue
        try:
            origin = tuple(float(value) * units_scale for value in entity.get('origin', '').split())
            if len(origin) == 3 and all(math.isfinite(value) for value in origin) and sky_area.contains_point(origin):
                result.add(int(model[1:]))
        except ValueError:
            continue
    return result


def _sky_area_has_player_spawn(document, sky_area, units_scale):
    """Avoid moving playable geometry when a map shares its sky area."""
    for entity in entities_from_blob(document.lump_bytes(0)):
        if not entity.get('classname', '').casefold().startswith('info_player_'):
            continue
        try:
            origin = tuple(float(value) * units_scale for value in entity.get('origin', '').split())
            if len(origin) == 3 and all(math.isfinite(value) for value in origin) and sky_area.contains_point(origin):
                return True
        except ValueError:
            continue
    return False


def _create_sky_control(context, camera, import_context, units_scale):
    control = bpy.data.objects.new('Source 3D Skybox Camera', None)
    context.scene.collection.objects.link(control)
    control.empty_display_type = 'SPHERE'
    control.empty_display_size = 32 * units_scale
    control.location = camera['origin']
    control.show_name = True
    control.lock_rotation = (True, True, True)
    control.lock_scale = (True, True, True)
    for key, value in import_context.items():
        control['sbsp_' + key] = value
    control['sbsp_kind'] = 'sky_camera'
    control['sbsp_sky_camera_origin'] = camera['origin']
    control['sbsp_sky_camera_scale'] = camera['scale']
    control['sbsp_sky_camera_targetname'] = camera.get('targetname', '')
    return control


def _group_sky_objects(context, document, import_context, control, sky_area, units_scale):
    """Parent confidently identified skybox objects without moving them."""
    import_id = import_context['import_id']
    sky_models = _sky_brush_models(document, sky_area, units_scale)
    context.view_layer.update()
    candidates = []
    shared_props = 0
    shared_faces = sky_area.faces - sky_area.exclusive_faces
    for obj in context.scene.objects:
        if obj == control or obj.get('sbsp_import_id') != import_id:
            continue
        # Existing entity, prop and overlay hierarchies should move as a unit.
        if obj.parent is not None and obj.parent.get('sbsp_import_id') == import_id:
            continue
        face = obj.get('sbsp_face_index')
        if face in shared_faces:
            continue
        if obj.type == 'EMPTY' and any(child.get('sbsp_face_index') in shared_faces
                                       for child in obj.children_recursive):
            continue
        model = obj.get('sbsp_model_index', 0)
        selected = (obj.get('sbsp_skybox_detail') or face in sky_area.exclusive_faces
                    or (model and model in sky_models))
        leaves = obj.get('sbsp_prop_leaves')
        if not selected and leaves:
            try:
                membership = sky_area.classify_leaves(leaves)
            except ValueError:
                membership = 'UNKNOWN'
            if membership == 'SHARED':
                shared_props += 1
                continue
            if membership == 'OTHER':
                continue
            selected = membership == 'SKY'
        if not selected and (obj.get('sbsp_prop_index') is not None
                             or obj.get('sbsp_kind') == 'entity'
                             or obj.get('sbsp_kind') == 'reflection_probe'
                             or obj.get('sbsp_detail_model')
                             or (obj.type == 'LIGHT' and obj.data.type != 'SUN')):
            try:
                selected = sky_area.contains_point(obj.matrix_world.translation)
            except ValueError:
                selected = False
        if selected:
            candidates.append(obj)
    for obj in candidates:
        matrix = obj.matrix_world.copy()
        obj.parent = control
        obj.matrix_world = matrix
        obj['sbsp_skybox_member'] = True
    return len(candidates), shared_props


class SBSP_OT_select_skybox_camera(bpy.types.Operator):
    """Select the movable 3D skybox control for the active map import"""
    bl_idname = 'sbsp.select_skybox_camera'
    bl_label = 'Select 3D Skybox Camera'
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        return context.scene is not None and context.view_layer is not None and context.mode == 'OBJECT'

    def execute(self, context):
        active = context.view_layer.objects.active
        import_id = (active.get('sbsp_import_id') if active else None) or context.scene.get('sbsp_import_id')
        control = next((obj for obj in context.scene.objects
                        if obj.get('sbsp_kind') == 'sky_camera'
                        and obj.get('sbsp_import_id') == import_id), None)
        if control is None:
            self.report({'WARNING'}, 'No 3D skybox camera for this import; reimport with 3D skybox enabled')
            return {'CANCELLED'}
        for obj in context.selected_objects:
            obj.select_set(False)
        control.select_set(True)
        context.view_layer.objects.active = control
        self.report({'INFO'}, 'Move the selected skybox camera sideways to relocate its skybox')
        return {'FINISHED'}


def register():
    bpy.utils.register_class(SBSP_OT_select_skybox_camera)


def unregister():
    bpy.utils.unregister_class(SBSP_OT_select_skybox_camera)


def background_material(import_id, sky_group=None):
    material = bpy.data.materials.new('Source sky background')
    material['sbsp_skybox_material'] = 'background'
    material['sbsp_import_id'] = import_id
    nodes, links = material.node_tree.nodes, material.node_tree.links
    nodes.clear()
    transparent = _node(nodes, 'ShaderNodeBsdfTransparent', 'Sky background', (0, 0))
    output = _node(nodes, 'ShaderNodeOutputMaterial', 'Material Output', (440, 0))
    if sky_group:
        emission = _sky_emission(nodes, links, sky_group)
        geometry = _node(nodes, 'ShaderNodeNewGeometry', 'Sky face orientation', (-220, 200))
        mix = _node(nodes, 'ShaderNodeMixShader', 'Transparent sky backfaces', (220, 0))
        links.new(geometry.outputs['Backfacing'], mix.inputs[0])
        links.new(emission, mix.inputs[1])
        links.new(transparent.outputs['BSDF'], mix.inputs[2])
        links.new(mix.outputs[0], output.inputs['Surface'])
    else:
        links.new(transparent.outputs['BSDF'], output.inputs['Surface'])
    return material


def setup_skybox(context, document, import_context, units_scale=1.0, *, sky_group=None, use_3d=True,
                 root_space=False):
    """Set up only this import; keep all geometry and other scene data intact."""
    cameras = sky_cameras_from_document(document, units_scale) if use_3d else []
    result = {'cameras': len(cameras), 'portals': 0, 'background': 0,
              'control': None, 'grouped': 0, 'warnings': []}
    if not cameras and sky_group is None:
        return result
    if len(cameras) > 1:
        result['warnings'].append('Multiple sky cameras found; using the first camera for rendering.')
    sky_area = None
    try:
        sky_area = SkyAreaIndex(document, cameras[:1], units_scale) if cameras else None
        sky_faces = (SkyAreaIndex(document, cameras, units_scale).faces if len(cameras) > 1
                     else sky_area.faces if sky_area else set())
    except ValueError as error:
        sky_faces = set()
        result['warnings'].append(f'Sky area classification unavailable: {error}; using the portal-depth guard. '
                                  'Parent skybox objects to the camera control manually before moving it.')
    import_id = import_context['import_id']
    control = _create_sky_control(context, cameras[0], import_context, units_scale) if cameras else None
    result['control'] = control
    materials = {}
    for obj in context.scene.objects:
        if (obj.type != 'MESH' or not obj.get('sbsp_sky')
                or obj.get('sbsp_import_id') != import_id):
            continue
        face_index = obj.get('sbsp_face_index', -1)
        if not 0 <= face_index < len(document.faces):
            continue
        flags = document.faces[face_index]['flags']
        is_background = bool(not cameras or flags & SURF_SKY2D or face_index in sky_faces or not flags & SURF_SKY)
        role = 'background' if is_background else 'portal'
        if role not in materials:
            materials[role] = (background_material(import_id, sky_group) if is_background
                               else portal_material(cameras[0], import_id, sky_group, root_space=root_space,
                                                    sky_control=control))
        if obj.data.materials:
            obj.data.materials[0] = materials[role]
        else:
            obj.data.materials.append(materials[role])
        obj['sbsp_skybox_role'] = role
        # Source lights leave sky boundaries invisible to lighting rays. Keep
        # that behavior while allowing reflections and refraction to see sky.
        obj.visible_glossy = True
        obj.visible_transmission = True
        result['background' if is_background else 'portals'] += 1
    if cameras and not result['portals']:
        result['warnings'].append('No 3D sky surfaces were found; skybox objects remain ungrouped.')
    playable_sky = bool(control and sky_area and _sky_area_has_player_spawn(document, sky_area, units_scale))
    if playable_sky:
        result['warnings'].append('The sky camera shares a BSP area with a player spawn; '
                                  'parent skybox objects to the camera control manually before moving it.')
    if control and sky_area and result['portals'] and not playable_sky:
        result['grouped'], shared_props = _group_sky_objects(
            context, document, import_context, control, sky_area, units_scale)
        shared = sky_area.faces - sky_area.exclusive_faces
        left = sum(1 for obj in context.scene.objects if obj.get('sbsp_import_id') == import_id
                   and obj.get('sbsp_face_index') in shared)
        if left:
            result['warnings'].append(f'{left} skybox faces are shared with another BSP area and remain in place.')
        if shared_props:
            result['warnings'].append(f'{shared_props} skybox prop objects span another BSP area and remain in place.')
    return result
