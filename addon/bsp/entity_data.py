"""Common TF2 entity selection and initial model state."""
import math
import re


POINT_CLASSES = {
    'team_control_point', 'team_control_point_master', 'team_control_point_round',
    'trigger_capture_area', 'func_capturezone', 'func_respawnroom', 'func_regenerate',
    'info_player_teamspawn', 'info_observer_point', 'item_teamflag',
    'prop_dynamic', 'prop_dynamic_override', 'prop_physics', 'prop_physics_override',
}
for _size in ('small', 'medium', 'large'):
    POINT_CLASSES.add('item_ammopack_' + _size)
    POINT_CLASSES.add('item_healthkit_' + _size)


def entities_from_blob(blob):
    """Parse flat BSP entity KeyValues (no backslash escapes; quotes keep braces/comments literal)."""
    text = blob.rstrip(b'\0').decode('utf-8', errors='replace')
    tokens = re.findall(r'"([^"\0]*)"|(?P<brace>[{}])|(?P<comment>//[^\n]*)', text)
    result, current, key = [], None, None
    for value, brace, comment in tokens:
        if comment:
            continue
        if brace == '{':
            if current is not None:
                raise ValueError('Nested block in BSP ENTITIES')
            current, key = {}, None
        elif brace == '}':
            if current is None or key is not None:
                raise ValueError('Unbalanced key/value pairs in BSP ENTITIES')
            result.append(current)
            current = None
        elif current is not None:
            if key is None:
                key = value.lower()
            else:
                current[key], key = value, None
    if current is not None:
        raise ValueError('Unterminated BSP entity')
    return result


def integer(entity, key, default=0):
    try:
        return int(float(entity.get(key, default)))
    except (TypeError, ValueError, OverflowError):
        return default


def vector(entity, key, default=(0.0, 0.0, 0.0)):
    try:
        value = tuple(float(x) for x in entity.get(key, '').split())
        return value if len(value) == 3 and all(math.isfinite(x) for x in value) else default
    except (TypeError, ValueError):
        return default


def model_state(entity):
    """Return the initial model, skin and body for a supported entity."""
    kind = entity.get('classname', '').casefold()
    skin = max(0, integer(entity, 'skin'))
    body = max(0, integer(entity, 'body'))
    model = entity.get('model', '')
    if kind == 'team_control_point':
        team = integer(entity, 'point_default_owner')
        model = entity.get(f'team_model_{team}', '') or entity.get('team_model_0', '')
        skin = 2 if team == 0 else max(0, team - 2)
        body = max(0, team)
        if integer(entity, 'spawnflags') & 2:
            model = ''
    elif kind == 'item_teamflag':
        team = integer(entity, 'teamnum')
        model = entity.get('flag_model', '') or 'models/flag/briefcase.mdl'
        skin = 2 if team == 0 else max(0, team - 2)
    elif kind.startswith('item_ammopack_'):
        model = f"models/items/ammopack_{kind.rsplit('_', 1)[-1]}.mdl"
    elif kind.startswith('item_healthkit_'):
        model = f"models/items/medkit_{kind.rsplit('_', 1)[-1]}.mdl"
    return (model if isinstance(model, str) and model.casefold().endswith('.mdl') else '', skin, body)
