"""Import and replay an ASCII Source Filmmaker session."""
from bisect import bisect_right
from collections import defaultdict
from dataclasses import dataclass
import math
from pathlib import Path

import bpy
from mathutils import Matrix, Quaternion, Vector

from . import sfm_dmx
from .sfm_curves import FloatTrack, read_float_log, set_float_interpolation
from .sfm_models import SFMModelLoader, create_sfm_mount

# Source engine camera: X forward, Y left, Z up.
_CAMERA_ROT = Matrix(((0, 0, -1), (-1, 0, 0), (0, 1, 0))).to_quaternion()


def number(value, default=0.0):
    try:
        result = float(value)
        return result if math.isfinite(result) else default
    except (TypeError, ValueError):
        return default


def vector(value, default):
    try:
        result = tuple(float(part) for part in value.split())
        if len(result) == len(default) and all(math.isfinite(v) for v in result):
            return result
    except (AttributeError, ValueError):
        pass
    return default


def quaternion(value):
    x, y, z, w = vector(value, (0, 0, 0, 1))
    return Quaternion((w, x, y, z)).normalized()


def enabled(value):
    return value in ('1', 'true', True)


def elements(doc, element, key):
    return (item for ref in element.get(key, ()) if (item := doc.resolve(ref)) is not None)


@dataclass(eq=False)
class Clip:
    element: object
    start: float
    end: float
    factor: float
    origin: float
    film: object = None
    depth: int = 0


def walk_clips(doc, element, parent=None, film=None, ancestry=frozenset()):
    if element in ancestry or enabled(element.get('mute')):
        return
    ancestry = ancestry | {element}
    tf = doc.resolve(element.get('timeFrame'))
    factor = parent.factor if parent else 1.0
    origin = parent.origin if parent else 0.0
    start, end = (parent.start, parent.end) if parent else (0.0, 0.0)
    if tf:
        local_start = number(tf.get('start'))
        duration = number(tf.get('duration'))
        scale = number(tf.get('scale'), 1.0)
        if scale == 0:
            return
        start, end = sorted((local_start * factor + origin, (local_start + duration) * factor + origin))
        if parent:
            start, end = max(start, parent.start), min(end, parent.end)
        # SDK: child = (parent - start + offset) * scale.
        origin += (local_start - number(tf.get('offset'))) * factor
        factor /= scale
    if end <= start:
        return
    is_film = element.type == 'DmeFilmClip'
    depth = (parent.depth if parent else 0) + is_film
    clip = Clip(element, start, end, factor, origin, film, depth)
    if is_film:
        clip.film = film = clip
    yield clip
    if element.type == 'DmeFilmClip':
        overlay = doc.resolve(element.get('materialOverlay'))
        if overlay and not enabled(overlay.get('mute')):
            yield Clip(overlay, start, end, factor, origin, film)
    groups = list(elements(doc, element, 'trackGroups'))
    sub_group = doc.resolve(element.get('subClipTrackGroup'))
    if sub_group and sub_group not in groups:
        groups.append(sub_group)
    for group in groups:
        if enabled(group.get('mute')):
            continue
        for track in elements(doc, group, 'tracks'):
            if not enabled(track.get('mute')):
                for child in elements(doc, track, 'children'):
                    yield from walk_clips(doc, child, clip, film, ancestry)


def sample(keys, frame, default, *, step=False):
    if not keys:
        return default
    index = bisect_right(keys, frame, key=lambda key: key[0])
    if index == len(keys) or index == 0 or step:
        return keys[max(0, index - 1)][1]
    f0, left = keys[index - 1]
    f1, right = keys[index]
    if f0 == frame:
        return left
    amount = (frame - f0) / (f1 - f0)
    if isinstance(left, Quaternion):
        return left.slerp(right, amount)
    if isinstance(left, tuple):
        return tuple(a + (b - a) * amount for a, b in zip(left, right))
    return left + (right - left) * amount


class Curves:
    def __init__(self):
        self.actions = {}

    def add(self, owner, path, keys, *, group='', step=False, track=None):
        if not keys:
            return
        action, bag = self.actions.get(owner, (None, None))
        if action is None:
            action = bpy.data.actions.new(owner.name + ' | SFM')
            slot = action.slots.new(owner.id_type, owner.name)
            bag = action.layers.new('SFM').strips.new(type='KEYFRAME').channelbag(slot, ensure=True)
            ad = owner.animation_data_create()
            ad.action, ad.action_slot = action, slot
            self.actions[owner] = action, bag
        first = keys[0][1]
        width = len(first) if isinstance(first, (tuple, Quaternion)) else 1
        interpolation = bpy.types.Keyframe.bl_rna.properties['interpolation'].enum_items['CONSTANT' if step else 'LINEAR'].value
        for index in range(width):
            curve = bag.fcurves.new(path, index=index, group_name=group)
            points = curve.keyframe_points
            points.add(len(keys))
            points.foreach_set('co', [coord for frame, value in keys for coord in
                                      (frame, value[index] if width != 1 else value)])
            points.foreach_set('interpolation', [interpolation] * len(keys))
            if track is None:
                curve.update()
            else:
                set_float_interpolation(curve, track)


class Film:
    def __init__(self, clip, collection, root):
        self.clip = clip
        self.collection = collection
        self.root = root
        self.objects = {}
        self.transforms = {}
        self.visible = []
        self.bones = []
        self.cameras = {}
        self.lights = {}
        self.models = {}
        self.brushes = []
        self.channels = defaultdict(dict)
        self.flex_tracks = defaultdict(list)
        self.flex_notes = set()
        self.pending = set()
        self.links = []


def _new_object(collection, name, data=None, parent=None):
    obj = bpy.data.objects.new(name, data)
    collection.objects.link(obj)
    obj.parent = parent
    return obj


def _make_dag(doc, film, element, parent, visibility, loader, settings, warnings):
    from . import sfm_scene

    if element in film.objects or element in film.pending:
        return
    film.pending.add(element)
    typ = element.type
    name = element.get('name') or typ
    if typ == 'DmeGameParticleSystem':
        return
    if typ == 'DmeGameTempEnt' and (not settings['lights'] or name != 'TE_DynamicLight'):
        return
    if typ == 'DmeCamera' and not settings['cameras']:
        return
    is_light = typ.startswith('Dme') and typ.endswith('Light')
    if is_light and not settings['lights']:
        return
    transform = doc.resolve(element.get('transform'))
    children = list(elements(doc, element, 'children'))
    if not transform and not children:
        return
    obj = _new_object(film.collection, name, parent=parent)
    obj.empty_display_size = 3
    obj['sfm_id'] = element.get('id', '')
    film.objects[element] = obj
    if transform:
        film.transforms[transform] = obj
        obj.location = vector(transform.get('position'), (0, 0, 0))
        obj.rotation_mode = 'QUATERNION'
        obj.rotation_quaternion = quaternion(transform.get('orientation'))
        if transform.get('scale'):
            obj.scale = (number(transform.get('scale'), 1.0),) * 3

    visibility = (*visibility, element)
    if typ == 'DmeCamera':
        data = bpy.data.cameras.new(name)
        cam = _new_object(film.collection, name + ' Camera', data, obj)
        cam.rotation_mode = 'QUATERNION'
        cam.rotation_quaternion = _CAMERA_ROT
        scale = settings['scale']
        data.sensor_fit = 'HORIZONTAL'
        data.type = 'ORTHO' if enabled(element.get('ortho')) else 'PERSP'
        data.clip_start = max(.001, number(element.get('znear'), 3) * scale)
        data.clip_end = max(data.clip_start + .001, number(element.get('zfar'), 30000) * scale)
        data.angle = math.radians(max(.1, min(179, number(element.get('fieldOfView'), 45))))
        data.dof.use_dof = number(element.get('depthOfFieldQuality')) > 0
        data.dof.focus_distance = max(0, number(element.get('focalDistance')) * scale)
        data.dof.aperture_fstop = max(.1, number(element.get('aperture'), 5.6))
        film.cameras[element] = cam
    elif typ == 'DmeGameTempEnt':
        _make_flash(film, element, obj, visibility, settings)
    elif is_light:
        light = sfm_scene.make_light(element, obj, film.collection, settings['scale'], settings['mount'])
        if light:
            film.lights[element] = light
            film.visible.append((light, visibility, None))
    elif typ == 'DmeGameModel':
        path = element.get('modelName', '')
        obj['sfm_model'] = path
        if path.startswith('*') and path[1:].isdigit():
            film.brushes.append((obj, int(path[1:]), visibility))
        elif loader and path:
            try:
                rig, meshes = loader.instantiate(path, film.collection, name=name, parent=obj,
                                                 skin=int(number(element.get('skin'))),
                                                 body=int(number(element.get('body'))), source_root=film.root)
            except (ValueError, OSError, RuntimeError, IndexError, KeyError) as exc:
                warnings.append(f'{path}: {exc}')
                obj['sfm_missing_model'] = path
            else:
                film.models[element] = (path, rig, meshes, visibility)
                if rig:
                    for bone in elements(doc, element, 'bones'):
                        bone_name = bone.get('name', '')
                        if bone_name.endswith(')') and ' (' in bone_name:
                            bone_name = bone_name.rsplit(' (', 1)[-1][:-1]
                        pose = rig.pose.bones.get(bone_name)
                        if pose:
                            film.bones.append((pose, doc.resolve(bone.get('transform')) or bone))
    for child in children:
        _make_dag(doc, film, child, obj, visibility, loader, settings, warnings)



def _make_flash(film, element, obj, visibility, settings):
    from . import sfm_scene

    color = element.get('color', '255 255 255 255')
    radius = number(element.get('radius'), 64.0)
    exponent = number(element.get('exponent'))
    scale = settings['scale']
    key = (color, radius, exponent)
    lights = settings['flashes']
    if key not in lights:
        data = bpy.data.lights.new('SFM Dynamic Light', 'POINT')
        sfm_scene.light_property(data, 'color', color, scale)
        data.energy = 500 * (radius * scale / 64) ** 2 * (1 + max(exponent, 0))
        data.use_custom_distance = True
        data.cutoff_distance = max(.001, radius * scale)
        data.shadow_soft_size = min(radius * scale * .02, 1.0)
        lights[key] = data
    obj.location = tuple(number(element.get('origin' + axis), obj.location[index])
                         for index, axis in enumerate('xyz'))
    light = _new_object(film.collection, 'SFM Dynamic Light', lights[key], obj)
    film.visible.append((light, visibility, None))


def _read_channels(doc, clip, film, fps):
    relevant = film.relevant
    lo, hi = clip.start * fps, clip.end * fps
    for channel in elements(doc, clip.element, 'channels'):
        target = doc.resolve(channel.get('toElement'))
        if not target or (target not in relevant and target.type not in {
                'DmeExpressionOperator', 'DmeConstraintSlave', 'DmeConstraintTarget'}):
            continue
        attr = channel.get('toAttribute')
        source = doc.resolve(channel.get('fromElement'))
        if source is not None and channel.get('mode') == '1':
            film.links.append((target, attr, source, channel.get('fromAttribute'), lo, hi))
            continue
        log = doc.resolve(channel.get('log'))
        if not log or not attr:
            continue
        if target.type == 'DmeGlobalFlexControllerOperator' and attr == 'flexWeight':
            track = read_float_log(doc, log, clip.factor * fps, clip.origin * fps, film.flex_notes)
            film.flex_tracks[target].append((lo, hi, track))
            continue
        step = False
        values = {}
        for layer in elements(doc, log, 'layers'):
            kind = layer.types.get('values', '')
            if kind == 'quaternion_array':
                convert = quaternion
            elif kind.startswith('vector'):
                convert = lambda value: vector(value, (0,) * len(value.split()))
            elif kind == 'color_array':
                convert = lambda value: vector(value, (255, 255, 255, 255))
            elif kind in {'float_array', 'int_array', 'time_array', 'bool_array'}:
                step = kind in {'int_array', 'bool_array'}
                convert = (lambda value: float(enabled(value))) if kind == 'bool_array' else number
            else:
                continue
            layer_keys = sorted(
                ((number(time) * clip.factor + clip.origin) * fps, convert(value))
                for time, value in zip(layer.get('times', ()), layer.get('values', ()))
            )
            if not layer_keys:
                continue
            # Upper layers replace the underlying keys only over their own span.
            if values:
                begin, end = layer_keys[0][0], layer_keys[-1][0]
                values = {f: v for f, v in values.items() if not begin <= f <= end}
            values.update(layer_keys)
        if not values:
            continue
        all_keys = sorted(values.items())
        segment = {lo: sample(all_keys, lo, None, step=step), hi: sample(all_keys, hi, None, step=step)}
        segment.update((f, v) for f, v in all_keys if lo < f < hi)
        film.channels[(target, attr)].update(segment)


def _keys(film, target, attr):
    return sorted(film.channels.get((target, attr), {}).items())


def _flex_track(film, target):
    occurrences = film.flex_tracks.get(target)
    if not occurrences:
        return None
    if len(occurrences) == 1:
        return occurrences[0][2]
    film.flex_notes.add('overlapping facial clips preserve stored keys and approximate clip transitions')
    keys, segments = {}, {}
    for start, end, track in occurrences:
        keys.update((frame, value) for frame, value in track.keys if start <= frame <= end)
        segments.update(track.segments)
    last = occurrences[-1][2]
    return FloatTrack(sorted(keys.items()), segments, last.default, last.limits)


def _resolve_links(film):
    for target, attr, source, source_attr, lo, hi in film.links:
        if target not in film.cameras and target not in film.lights:
            continue
        if source.type == 'DmeExpressionOperator' and source_attr == 'result':
            if ''.join(source.get('expr', '').split()) != 'lerp(value,lo,hi)':
                continue
            tracks = [_keys(film, source, name) for name in ('value', 'lo', 'hi')]
            defaults = [number(source.get(name)) for name in ('value', 'lo', 'hi')]
            frames = {lo, hi} | {f for keys in tracks for f, _ in keys if lo < f < hi}
            keys = {}
            for frame in frames:
                value, low, high = (sample(track, frame, default) for track, default in zip(tracks, defaults))
                keys[frame] = low + value * (high - low)
        else:
            source_keys = _keys(film, source, source_attr)
            if not source_keys:
                continue
            keys = {f: value for f, value in source_keys if lo < f < hi}
            keys.update((f, sample(source_keys, f, None)) for f in (lo, hi))
        keys.update(film.channels[(target, attr)])
        film.channels[(target, attr)] = keys


def _continuous_quats(keys):
    prev = None
    for frame, quat in keys:
        if prev is not None and prev.dot(quat) < 0:
            quat = -quat
        yield frame, quat
        prev = quat


def _animate(film, curves, settings, fps):
    from . import sfm_scene

    for transform, obj in film.transforms.items():
        curves.add(obj, 'location', _keys(film, transform, 'position'))
        curves.add(obj, 'rotation_quaternion', list(_continuous_quats(_keys(film, transform, 'orientation'))))
        curves.add(obj, 'scale', [(f, v if isinstance(v, tuple) else (v,) * 3)
                                  for f, v in _keys(film, transform, 'scale')])
    for pose, transform in film.bones:
        rest = pose.bone.matrix_local.copy()
        if pose.bone.parent:
            rest = pose.bone.parent.matrix_local.inverted() @ rest
        # Rest local is relative to the imported parent's bind axes.
        reverse = rest.inverted()
        pos, rot = _keys(film, transform, 'position'), _keys(film, transform, 'orientation')
        default_pos = vector(transform.get('position'), tuple(rest.translation))
        default_rot = quaternion(transform.get('orientation')) if transform.get('orientation') else rest.to_quaternion()
        pose.rotation_mode = 'QUATERNION'
        pose.location = reverse @ Vector(default_pos)
        pose.rotation_quaternion = reverse.to_quaternion() @ default_rot
        curves.add(pose.id_data, pose.path_from_id('location'),
                   [(f, tuple(reverse @ Vector(value))) for f, value in pos], group=pose.name)
        curves.add(pose.id_data, pose.path_from_id('rotation_quaternion'),
                   list(_continuous_quats([(f, reverse.to_quaternion() @ value) for f, value in rot])),
                   group=pose.name)
    for element, cam in film.cameras.items():
        data = cam.data
        curves.add(data, 'lens', [(f, data.sensor_width / (2 * math.tan(math.radians(max(.1, min(179, v))) / 2)))
                                  for f, v in _keys(film, element, 'fieldOfView')])
        curves.add(data, 'dof.focus_distance', [(f, max(0, v * settings['scale']))
                                               for f, v in _keys(film, element, 'focalDistance')])
        curves.add(data, 'dof.aperture_fstop', [(f, max(.1, v)) for f, v in _keys(film, element, 'aperture')])
    for element, light in film.lights.items():
        settings_by_path = defaultdict(list)
        for (target, attr), values in film.channels.items():
            if element is target:
                for f, value in sorted(values.items()):
                    prop = sfm_scene.light_property(light.data, attr, value, settings['scale'])
                    if prop:
                        converted = light.data.path_resolve(prop)
                        if not isinstance(converted, (int, float, bool)):
                            converted = tuple(converted)
                        settings_by_path[prop].append((f, converted))
        for path, keys in settings_by_path.items():
            curves.add(light.data, path, keys, step=path == 'use_shadow')

    _animate_visibility(film, curves, settings, fps, film.visible)


def _animate_visibility(film, curves, settings, fps, objects):
    start, end = round(film.clip.start * fps), round(film.clip.end * fps)
    for obj, chain, variants in objects:
        active = _keys(film, chain[-1], 'active') if chain[-1].type == 'DmeGameTempEnt' else None
        tracks = [(entry, _keys(film, entry, 'visible')) for entry in chain]
        frames = {start, end}
        if start > settings['first_frame']:
            frames.add(settings['first_frame'])
        for _, keys in tracks:
            frames.update(f for f, _ in keys if start <= f < end)
        if active is not None:
            duration = number(chain[-1].get('duration'), .05) * fps
            if not active and enabled(chain[-1].get('active')):
                active = [(start, 1.0), (start + duration, 0.0)]
            elif active:
                active = sorted(dict(active + [(f + duration, 0.0) for f, v in active if v]).items())
            frames.update(f for f, _ in active if start <= f < end)
        if variants:
            variant_keys, variant = variants
            frames.update(f for f, _ in variant_keys if start <= f < end)
        hidden = []
        for frame in sorted(frames):
            show = start <= frame < end and all(sample(keys, frame, enabled(entry.get('visible', '1')), step=True)
                                                for entry, keys in tracks)
            if show and active is not None:
                show = sample(active, frame, 0, step=True) if frame >= (active[0][0] if active else end) else False
            if show and variants:
                show = sample(variant_keys, frame, None, step=True) == variant
            if not hidden or hidden[-1][1] != (not show):
                hidden.append((frame, not show))
        for path in ('hide_render', 'hide_viewport'):
            curves.add(obj, path, hidden, step=True)


def import_session(context, filepath, *, game_directory='', import_cameras=True, import_models=True,
                   import_lights=True, import_sound=True, import_overlays=True,
                   import_map=False, convert_to_meters=False):
    from . import sfm_scene, sfm_sequencer

    doc = sfm_dmx.load(filepath)
    active = doc.resolve(doc.root.get('activeClip'))
    if active is None or active.type != 'DmeFilmClip':
        raise ValueError('The DMX does not contain an active SFM film clip')
    clips = list(walk_clips(doc, active))
    if not clips:
        raise ValueError('The active SFM film clip has no playback range')
    mount = create_sfm_mount(filepath, game_directory)
    scene = context.scene
    fps = scene.render.fps / scene.render.fps_base
    collection = bpy.data.collections.new('SFM - ' + Path(filepath).stem)
    root = _new_object(collection, 'SFM Session Root')
    scale = .0254 / scene.unit_settings.scale_length if convert_to_meters else 1.0
    root.scale = (scale,) * 3
    first_frame = round(clips[0].start * fps)
    last_frame = max(first_frame, round(clips[0].end * fps) - 1)
    settings = dict(cameras=import_cameras, lights=import_lights, scale=scale, mount=mount,
                    first_frame=first_frame, flashes={})
    warnings = []
    maps = sorted({clip.element.get('mapname') for clip in clips if clip.element.type == 'DmeFilmClip'
                   and clip.element.get('mapname')})
    if maps:
        root['sfm_maps'] = ', '.join(maps)
    films = {}
    curves = Curves()
    document = _model_asset_document(mount, maps, warnings) if import_models else None
    loader = SFMModelLoader(str(mount.game), mount=mount, document=document) if import_models else None
    try:
        for clip in clips:
            if clip.element.type != 'DmeFilmClip':
                continue
            name = clip.element.get('name') or 'Shot'
            child_collection = bpy.data.collections.new(name)
            collection.children.link(child_collection)
            film = films[clip] = Film(clip, child_collection, root)
            dag = doc.resolve(clip.element.get('scene'))
            camera = doc.resolve(clip.element.get('camera'))
            if dag:
                _make_dag(doc, film, dag, root, (), loader, settings, warnings)
            if camera:
                _make_dag(doc, film, camera, root, (), loader, settings, warnings)
            film.camera = film.cameras.get(camera)
            relevant = set(film.transforms) | set(film.objects) | {tr for _, tr in film.bones}
            for model in film.models:
                relevant.update(elements(doc, model, 'globalFlexControllers'))
            film.relevant = relevant
        for clip in clips:
            if clip.element.type == 'DmeChannelsClip' and clip.film in films:
                film = films[clip.film]
                _read_channels(doc, clip, film, fps)

        metadata = {}
        for clip, film in films.items():
            for model, (path, rig, meshes, visibility) in film.models.items():
                _model_tracks(doc, curves, film, model, loader, path, rig, meshes, visibility,
                              fps, metadata, warnings)
            _resolve_links(film)
            _bind_constraints(doc, film, curves, scale, fps, warnings)
            _animate(film, curves, settings, fps)
        if loader:
            warnings.extend(loader.warnings)
    finally:
        if loader:
            loader.close()

    scene.frame_start, scene.frame_end = first_frame, last_frame
    if import_map:
        _import_map(context, mount, maps, convert_to_meters, warnings)
    if import_models and maps:
        _attach_brushes(scene, films, maps, curves, settings, fps, warnings)
    scene.collection.children.link(collection)
    first_camera = _camera_cuts(scene, films, collection, root, fps) if import_cameras else None
    camera_count = sum(film.camera is not None for film in films.values())
    output_scene, tracks = scene, {}
    if import_sound or import_overlays:
        selected = [clip for clip in clips if
                    (import_sound and clip.element.type == 'DmeSoundClip') or
                    (import_overlays and clip.element.type == 'DmeMaterialOverlayFXClip')]
        output_scene, tracks, track_warnings = sfm_sequencer.import_tracks(scene, doc, selected, mount, frame_origin=0)
        warnings.extend(track_warnings)
    if first_camera:
        scene.camera = first_camera
    scene.frame_set(scene.frame_start)
    output_scene.frame_set(output_scene.frame_start)
    if output_scene != scene and context.window:
        context.window.scene = output_scene
    warnings = list(dict.fromkeys(warnings))
    if warnings:
        print('SFM import warnings:', *warnings, sep='\n')
    return {'warnings': warnings, 'objects': sum(len(film.objects) for film in films.values()),
            'shots': len(films) - 1, 'cameras': camera_count, 'tracks': tracks, 'output_scene': output_scene}





def _bind_constraints(doc, film, curves, scale, fps, warnings):
    from . import sfm_scene

    bindings = {element.get('id'): obj for element, obj in film.objects.items()}
    bindings.update((element.get('id'), obj) for element, obj in film.transforms.items())
    bones = {(pose.id_data, pose.name): transform for pose, transform in film.bones}
    bindings.update((transform.get('id'), binding) for binding, transform in bones.items())
    transforms = {obj: transform for transform, obj in film.transforms.items()}
    transforms.update(bones)
    for slave, owner, target, constraint in sfm_scene.apply_constraints(
            doc, film.clip.element, bindings, warnings, scale=scale):
        transform = transforms.get(owner)
        if transform:
            for name, convert in (('position', lambda v: vector(v, (0, 0, 0))), ('orientation', quaternion)):
                keys = film.channels.get((slave, name))
                if keys:
                    film.channels[(transform, name)] = keys
                elif slave.get(name) is not None:
                    film.channels[(transform, name)] = {film.clip.start * fps: convert(slave[name])}
        curves.add(constraint.id_data, constraint.path_from_id('influence'),
                   [(frame, max(0.0, min(1.0, value))) for frame, value in _keys(film, target, 'targetWeight')])


def _camera_cuts(scene, films, collection, root, fps):
    cuts = [(round(clip.start * fps), round(clip.end * fps), clip.depth, film)
            for clip, film in films.items()]
    frames = sorted({start for start, _, _, _ in cuts} | {end for _, end, _, _ in cuts})
    first_camera = last_film = blank = None
    for frame in frames:
        current = max((entry for entry in cuts if entry[0] <= frame < entry[1]),
                      key=lambda entry: (entry[2], entry[0]), default=None)
        if current is None or current[3] is last_film:
            continue
        film = last_film = current[3]
        camera = film.camera
        if camera is None:
            if blank is None:
                blank = _new_object(collection, 'SFM Slug Camera',
                                    bpy.data.cameras.new('SFM Slug Camera'), root)
                blank.data.clip_end = 1
                blank.location.z = 100000
            camera = blank
        marker = scene.timeline_markers.new(film.clip.element.get('name') or 'Shot', frame=frame)
        marker.camera = camera
        if first_camera is None:
            first_camera = camera
    return first_camera


def _model_asset_document(mount, maps, warnings):
    if len(maps) != 1:
        return None
    from ..bsp.bsp_lightmap_io import parse_document

    map_path = 'maps/' + Path(maps[0].replace('\\', '/')).stem + '.bsp'
    try:
        asset = mount.find(map_path)
        if asset:
            return parse_document(asset.data, str(asset.path or asset.source))
    except (OSError, ValueError) as exc:
        warnings.append(f'Could not read embedded BSP assets from {map_path}: {exc}')
    return None


def _import_map(context, mount, maps, convert, warnings):
    if not maps:
        return
    if len(maps) > 1:
        warnings.append('Session uses multiple maps. Only single-map sessions load a BSP automatically.')
        return
    name = Path(maps[0].replace('\\', '/')).stem
    if any(Path(obj.get('sbsp_source_path', '').replace('\\', '/')).stem.casefold() == name.casefold()
           for obj in context.scene.objects):
        return
    map_path = 'maps/' + name + '.bsp'
    if not any(entry.path.casefold() == map_path.casefold() for entry in mount.maps()):
        warnings.append(f'BSP not found: {map_path}')
        return
    result = bpy.ops.import_scene.tf2_bsp_faces_lightmaps(
        mounted_map=map_path, tf_materials_dir=str(mount.game), convert_to_meters=convert)
    if 'FINISHED' not in result:
        warnings.append(f'BSP import failed: {name}.bsp')
def _model_tracks(doc, curves, film, model, loader, path, rig, meshes, visibility,
                  fps, metadata, warnings):
    from . import sfm_attachments, sfm_flex

    initial = int(number(model.get('skin'))), int(number(model.get('body')))
    skin, body = _keys(film, model, 'skin'), _keys(film, model, 'body')
    start = round(film.clip.start * fps)
    end = max(start, round(film.clip.end * fps) - 1)
    frames = sorted({start} | {f for f, _ in (*skin, *body) if start < f <= end})
    variants = [(frame, (int(sample(skin, frame, initial[0], step=True)),
                         int(sample(body, frame, initial[1], step=True)))) for frame in frames]
    instances = {initial: meshes}
    for _, variant in variants:
        if variant in instances:
            continue
        try:
            _, instances[variant] = loader.instantiate(
                path, film.collection, name=film.objects[model].name, parent=film.objects[model],
                skin=variant[0], body=variant[1], rig=rig, source_root=film.root)
        except (OSError, ValueError, RuntimeError, IndexError, KeyError) as exc:
            warnings.append(f'{path} skin/body {variant}: {exc}')
            instances[variant] = []
    all_meshes = []
    for variant, objects in instances.items():
        all_meshes.extend(objects)
        film.visible.extend((obj, visibility, (variants, variant)) for obj in objects)

    controls = {element.get('name', '').casefold(): element
                for element in elements(doc, model, 'globalFlexControllers')}
    if not all_meshes:
        return
    key = loader._model_path(path)
    if rig:
        asset = loader.model_asset(path)
        if asset:
            try:
                sfm_attachments.make_attachments(asset.data, rig, film.collection)
            except (ValueError, RuntimeError) as exc:
                warnings.append(f'{path} attachments: {exc}')
    if not controls:
        return
    if key not in metadata:
        try:
            asset = loader.model_asset(path)
            metadata[key] = sfm_flex.read_flex(asset.data) if asset else None
        except (OSError, ValueError, IndexError) as exc:
            metadata[key] = None
            warnings.append(f'{path} flex metadata: {exc}')
    flex = metadata[key]
    if not flex:
        return
    defaults = {name: number(element.get('flexWeight')) for name, element in controls.items()}
    tracks = {name: _flex_track(film, element) for name, element in controls.items()}
    try:
        sfm_flex.import_flex(flex, all_meshes, loader.models.model(key), film.objects[model],
                             defaults, tracks, curves)
    except (ValueError, IndexError) as exc:
        warnings.append(f'{path} flex rules: {exc}')
    warnings.extend('Facial animation: ' + note for note in sorted(film.flex_notes))


def _attach_brushes(scene, films, maps, curves, settings, fps, warnings):
    if len(maps) != 1:
        return
    name = Path(maps[0].replace('\\', '/')).stem.casefold()
    by_index = defaultdict(list)
    used = {index for film in films.values() for _, index, _ in film.brushes}
    for obj in scene.objects:
        index = obj.get('sbsp_model_index', 0)
        source = obj.get('sbsp_source_path', '')
        if obj.type == 'MESH' and index in used and 'sbsp_model_origin' in obj:
            if Path(source.replace('\\', '/')).stem.casefold() == name:
                by_index[index].append(obj)
    for film in films.values():
        visible = []
        for parent, index, chain in film.brushes:
            for original in by_index.get(index, ()):
                obj = original.copy()
                obj.animation_data_clear()
                obj.parent = parent
                obj.matrix_parent_inverse.identity()
                obj.matrix_basis = Matrix.Translation(-Vector(original['sbsp_model_origin']))
                film.collection.objects.link(obj)
                visible.append((obj, chain, None))
                original.hide_render = original.hide_viewport = True
        _animate_visibility(film, curves, settings, fps, visible)
    if missing := used - by_index.keys():
        warnings.append('Unavailable BSP brush models: ' + ', '.join(f'*{i}' for i in sorted(missing)))
