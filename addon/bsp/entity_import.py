"""Import common map entities and their initial Source model appearance."""
import json
import math

import bpy
from mathutils import Matrix, Vector

from .entity_data import POINT_CLASSES, integer, model_state, vector
from .entity_data import entities_from_blob
from ..models.prop_data import source_rotation
from ..models.prop_import import _Models
from ..models.mdl_sequence import apply_default_sequence, animate_default_sequence


def _tag(obj, entity, index, import_context):
    for key, value in import_context.items():
        obj['sbsp_' + key] = value
    obj['sbsp_kind'] = 'entity'
    obj['sbsp_entity_class'] = entity.get('classname', '')
    obj['sbsp_entity_index'] = index
    obj['sbsp_entity_properties'] = json.dumps(entity, sort_keys=True)
    obj['sbsp_entity_targetname'] = entity.get('targetname', '')
    obj['sbsp_entity_hammerid'] = entity.get('hammerid', '')


def _brush_origin(objects):
    points = [obj.matrix_world @ vertex.co for obj in objects for vertex in obj.data.vertices]
    if not points:
        return Vector((0, 0, 0))
    return Vector(tuple((min(point[i] for point in points) + max(point[i] for point in points)) * .5
                        for i in range(3)))


def _instantiate_model(models, name, skin, body, root, collection, entity, index, metadata, *, cubemap=None):
    record = models.model(name)
    container, mdl = record['container'], record['mdl']
    armature = None
    if container.armature is not None:
        armature = container.armature.copy()
        armature.data = container.armature.data
        armature.name = root.name + '_rig'
        armature.parent = root
        armature.matrix_parent_inverse.identity()
        collection.objects.link(armature)
        _tag(armature, entity, index, metadata)
    bases = []
    base = 1
    for part in mdl.body_parts:
        bases.append(base)
        base *= max(1, len(part.models))
    created = []
    for template, (part_index, model_index, material_ids) in zip(container.objects, record['plans']):
        part = mdl.body_parts[part_index]
        if model_index != (body // bases[part_index]) % max(1, len(part.models)):
            continue
        obj = template.copy()
        obj.data = template.data
        obj.parent = armature or root
        obj.matrix_parent_inverse.identity()
        for modifier in obj.modifiers:
            if modifier.type == 'ARMATURE' and modifier.object == container.armature:
                modifier.object = armature
        collection.objects.link(obj)
        _tag(obj, entity, index, metadata)
        obj['sbsp_entity_model'] = name
        obj['sbsp_entity_skin'] = skin
        obj['sbsp_entity_body'] = body
        if entity.get('classname', '').casefold() == 'team_control_point' and integer(entity, 'spawnflags') & 4:
            obj.visible_shadow = False
        for slot, material_id in zip(obj.material_slots, material_ids):
            selected = material_id
            if mdl.header.skin_family_count and skin < mdl.header.skin_family_count and material_id < mdl.header.skin_reference_count:
                selected = record['skins'][skin * mdl.header.skin_reference_count + material_id]
            if not 0 <= selected < len(mdl.materials):
                continue
            material_name = mdl.materials[selected].name
            slot.link = 'OBJECT'
            slot.material = models.material(record['names'][material_name], False, cubemap=cubemap)
        created.append(obj)
    return created


def import_entities(context, document, import_context, game_directory, *,
                    load_models=True, load_textures=True, mount=None, units_scale=1.0):
    entities = entities_from_blob(document.lump_bytes(0))
    selected = [(index, entity) for index, entity in enumerate(entities)
                if entity.get('classname', '').casefold() in POINT_CLASSES]
    if not selected:
        return {'entities': 0, 'models': 0, 'warnings': []}
    collection = bpy.data.collections.new('Source Entities ' + import_context['import_id'][:8])
    context.scene.collection.children.link(collection)
    brush_models = {}
    for obj in context.scene.objects:
        if obj.type == 'MESH' and obj.get('sbsp_schema') == 1 and obj.get('sbsp_import_id') == import_context['import_id']:
            number = obj.get('sbsp_model_index', 0)
            if number:
                brush_models.setdefault(number, []).append(obj)
    models = _Models(game_directory, load_textures, document, mount, allow_dynamic=True) if load_models else None
    model_count = 0
    warnings = []
    try:
        for index, entity in selected:
            kind = entity.get('classname', '').casefold()
            name = entity.get('targetname') or f'{kind}_{index:05d}'
            root = bpy.data.objects.new(name, None)
            collection.objects.link(root)
            root.empty_display_type = 'CIRCLE' if kind == 'team_control_point' else 'ARROWS'
            root.empty_display_size = 24 * units_scale if kind == 'team_control_point' else 8 * units_scale
            team = integer(entity, 'point_default_owner', integer(entity, 'teamnum'))
            root.color = (0.85, 0.12, 0.08, 1) if team == 2 else (0.16, 0.42, 0.9, 1) if team == 3 else (1, 1, 1, 1)
            _tag(root, entity, index, import_context)
            model_field = entity.get('model', '')
            brush_number = int(model_field[1:]) if model_field.startswith('*') and model_field[1:].isdigit() else 0
            attached = brush_models.get(brush_number, ())
            origin = Vector(vector(entity, 'origin')) * units_scale if 'origin' in entity else _brush_origin(attached)
            angles = vector(entity, 'angles')
            transform = Matrix(source_rotation(angles)).to_4x4()
            transform.translation = origin
            root.matrix_world = transform
            for obj in attached:
                world = obj.matrix_world.copy()
                obj.parent = root
                obj.matrix_world = world
            if kind == 'trigger_capture_area':
                root['sbsp_capture_point'] = entity.get('area_cap_point', '')
            name, skin, body = model_state(entity)
            if not name:
                continue
            root['sbsp_entity_model'] = name
            root['sbsp_entity_skin'] = skin
            root['sbsp_entity_body'] = body
            if models:
                try:
                    scale = float(entity.get('modelscale', 1))
                    if not math.isfinite(scale) or scale <= 0:
                        scale = 1.0
                    root.scale = (scale * units_scale,) * 3
                    cubemap = models.cubemap_at(origin / units_scale)
                    if _instantiate_model(models, name, skin, body, root, collection, entity, index,
                                          import_context, cubemap=cubemap):
                        model_count += 1
                        sequence = next((value for key, value in entity.items()
                                         if key.casefold() == 'defaultanim' and value), '')
                        armature = next((child for child in root.children if child.type == 'ARMATURE'), None)
                        if sequence and armature:
                            try:
                                asset = models.provider.find(name)
                                if asset is None:
                                    raise ValueError('Model file is unavailable')
                                apply_default_sequence(armature, asset.data, sequence, context.scene,
                                                       find_asset=models.provider.find)
                                animate_default_sequence(armature, asset.data, sequence, context.scene,
                                                         find_asset=models.provider.find)
                            except (ValueError, OSError, RuntimeError) as error:
                                warnings.append(f'{kind} {name} DefaultAnim {sequence}: {error}')
                except Exception as error:
                    warnings.append(f'{kind} {name}: {error}')
    finally:
        if models:
            models.cleanup()
            warnings.extend(models.warnings)
    for warning in warnings:
        print('[Source BSP entities] ' + warning)
    return {'entities': len(selected), 'models': model_count, 'warnings': warnings}
