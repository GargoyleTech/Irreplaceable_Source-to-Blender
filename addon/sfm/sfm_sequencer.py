"""Optional SFM audio and black-overlay reconstruction in Blender's sequencer."""
import io
import os
import tempfile
import wave

import bpy


def _get(occ, key, default=None):
    return occ.get(key, default) if isinstance(occ, dict) else getattr(occ, key, default)


def _frame(seconds, fps, origin):
    return round(seconds * fps + origin)


def _overlay_scene(source, name, image):
    """Render a packed image over transparency for a composited scene strip."""
    overlay = bpy.data.scenes.new('SFM Overlay ' + name)
    overlay.render.engine = 'BLENDER_EEVEE'
    overlay.render.resolution_x = source.render.resolution_x
    overlay.render.resolution_y = source.render.resolution_y
    overlay.render.resolution_percentage = source.render.resolution_percentage
    overlay.render.film_transparent = True
    overlay.frame_start, overlay.frame_end = source.frame_start, source.frame_end
    aspect = source.render.resolution_x / max(1, source.render.resolution_y)
    mesh = bpy.data.meshes.new('SFM overlay quad')
    mesh.from_pydata([(-aspect,-1,0), (aspect,-1,0), (aspect,1,0), (-aspect,1,0)], [], [(0,1,2,3)])
    mesh.update()
    uv = mesh.uv_layers.new(name='UVMap')
    for loop, coords in zip(mesh.loops, ((0,0), (1,0), (1,1), (0,1))):
        uv.data[loop.index].uv = coords
    quad = bpy.data.objects.new('SFM overlay quad', mesh)
    overlay.collection.objects.link(quad)
    material = bpy.data.materials.new('SFM overlay ' + name)
    material.use_nodes = True
    if hasattr(material, 'surface_render_method'):
        material.surface_render_method = 'DITHERED'
    nodes = material.node_tree.nodes
    nodes.clear()
    tex = nodes.new('ShaderNodeTexImage'); tex.image = image
    emission = nodes.new('ShaderNodeEmission')
    transparent = nodes.new('ShaderNodeBsdfTransparent')
    mix = nodes.new('ShaderNodeMixShader')
    output = nodes.new('ShaderNodeOutputMaterial')
    links = material.node_tree.links
    links.new(tex.outputs['Color'], emission.inputs['Color'])
    links.new(tex.outputs['Alpha'], mix.inputs[0])
    links.new(transparent.outputs[0], mix.inputs[1])
    links.new(emission.outputs[0], mix.inputs[2])
    links.new(mix.outputs[0], output.inputs['Surface'])
    mesh.materials.append(material)
    cam_data = bpy.data.cameras.new('SFM overlay camera'); cam_data.type = 'ORTHO'
    # Orthographic scale is the width for landscape output.
    cam_data.ortho_scale = 2 * aspect
    camera = bpy.data.objects.new('SFM overlay camera', cam_data)
    camera.location.z = 5
    overlay.collection.objects.link(camera); overlay.camera = camera
    return overlay



def _retime_wav(data, factor):
    with wave.open(io.BytesIO(data), 'rb') as source:
        frames = source.readframes(source.getnframes())
        rate = round(source.getframerate() / abs(factor))
        if not 1000 <= rate <= 192000:
            raise ValueError('Retimed WAV sample rate is outside the supported range')
        if factor < 0:
            width = source.getsampwidth() * source.getnchannels()
            frames = b''.join(frames[i:i + width] for i in range(len(frames) - width, -1, -width))
        output = io.BytesIO()
        with wave.open(output, 'wb') as target:
            target.setparams(source.getparams())
            target.setframerate(rate)
            target.writeframes(frames)
    return output.getvalue()


def _sound_fades(strip, elem, doc, occurrence, fps, start, end, volume):
    tf = doc.resolve(elem.get('timeFrame'))
    source_scale = abs(float(tf.get('scale', 1))) if tf else 1
    scale = fps * abs(_get(occurrence, 'factor', 1)) * source_scale
    fade_in = float(elem.get('fadeIn', 0)) * scale
    fade_out = float(elem.get('fadeOut', 0)) * scale
    if max(fade_in, fade_out) <= 0:
        return
    fade_in = max(0, min(fade_in, end - start))
    fade_out = max(0, min(fade_out, end - start))
    frames = {start, start + fade_in, end - fade_out, end}
    if fade_in + fade_out > end - start:
        frames.add((end * fade_in + start * fade_out) / (fade_in + fade_out))
    for frame in sorted(frames):
        gain = min(1, (frame - start) / fade_in if fade_in else 1,
                   (end - frame) / fade_out if fade_out else 1)
        strip.volume = volume * gain
        strip.keyframe_insert('volume', frame=frame)

def import_tracks(scene, doc, occurrences, mount, frame_origin=0):
    """Import SFM sound and overlay tracks -> (output_scene, stats, warnings)."""
    fps = scene.render.fps / scene.render.fps_base
    warnings = []
    stats = {'sounds': 0, 'missing_sounds': 0, 'black_overlays': 0,
             'unsupported_overlays': 0, 'image_overlays': 0}
    sounds, blacks, images = [], [], []
    for occ in occurrences:
        elem = _get(occ, 'element')
        if not elem or _get(occ, 'end', 0) <= _get(occ, 'start', 0):
            continue
        if elem.type == 'DmeSoundClip':
            sounds.append(occ)
        elif elem.type == 'DmeMaterialOverlayFXClip':
            name = (elem.get('material') or '').replace('\\', '/').lower().removesuffix('.vmt')
            if name in ('vgui/black', 'black'):
                blacks.append(occ)
            elif name:
                images.append((occ, name))

    prepared = []
    if images and mount:
        from ..lighting.skybox_assets import MaterialAssets
        from ..assets.vtf_texture import TextureLoader
        assets = MaterialAssets(None, '', mount=mount)
        loader = TextureLoader()
        cache = {}
        try:
            for occ, name in images:
                try:
                    if name not in cache:
                        _shader, values = assets.material(name)
                        texname = values.get('$basetexture')
                        texasset = assets.find(texname, '.vtf') if texname else None
                        if texasset is None:
                            raise ValueError('missing base texture')
                        image = loader.load_bytes(texasset.data, texasset.source, 'base')
                        cache[name] = (_overlay_scene(scene, name, image), values)
                    prepared.append((occ, name, *cache[name]))
                except (OSError, ValueError, RuntimeError) as ex:
                    stats['unsupported_overlays'] += 1
                    if stats['unsupported_overlays'] <= 10:
                        warnings.append('Could not import overlay %s: %s' % (name, ex))
        finally:
            assets.close()
    elif images:
        stats['unsupported_overlays'] += len(images)
        warnings.append('No game mount available for SFM image overlays')

    if prepared:
        warnings.append('SFM image overlays use a static fullscreen approximation; animation, crop and movement are not simulated')

    # Image strips alone replace camera output in the VSE. A separate editing
    # scene keeps the animated scene as its background and avoids a scene cycle.
    output_scene = scene
    if blacks or prepared:
        output_scene = bpy.data.scenes.new(scene.name + ' SFM Edit')
        output_scene.render.resolution_x = scene.render.resolution_x
        output_scene.render.resolution_y = scene.render.resolution_y
        output_scene.render.resolution_percentage = scene.render.resolution_percentage
        output_scene.render.fps = scene.render.fps
        output_scene.render.fps_base = scene.render.fps_base
        output_scene.frame_start = scene.frame_start
        output_scene.frame_end = scene.frame_end
        output_scene.render.film_transparent = scene.render.film_transparent
        editor = output_scene.sequence_editor_create()
        base = editor.strips.new_scene(scene.name, scene, 1, scene.frame_start)
        base.frame_final_end = scene.frame_end + 1
    else:
        editor = output_scene.sequence_editor_create() if sounds else None
    if editor is None:
        return output_scene, stats, warnings

    # Allocate a separate lane when strips overlap, preserving all sounds.
    lane_ends = {1: scene.frame_end + 1} if (blacks or prepared) else {}
    def lane(start, end):
        for i in range(2 if (blacks or prepared) else 1, 129):
            if lane_ends.get(i, -10**12) <= start:
                lane_ends[i] = end
                return i
        return None

    sound_assets = {}
    for occ in sorted(sounds, key=lambda x: _get(x, 'start')):
        elem = _get(occ, 'element')
        sound = doc.resolve(elem.get('sound'))
        path = (sound.get('soundname') if sound else '') or elem.get('name', '')
        path = path.replace('\\', '/').lstrip('/*#@<>^)}')
        if not path:
            continue
        if path.casefold() not in sound_assets:
            sound_assets[path.casefold()] = mount.find('sound/' + path) if mount else None
        asset = sound_assets[path.casefold()]
        if not asset:
            stats['missing_sounds'] += 1
            if stats['missing_sounds'] <= 10:
                warnings.append('Missing SFM sound: ' + path)
            continue
        start = _frame(_get(occ, 'start'), fps, frame_origin)
        end = max(start + 1, _frame(_get(occ, 'end'), fps, frame_origin))
        channel = lane(start, end)
        if channel is None:
            warnings.append('Sequencer channel limit reached for ' + path)
            continue
        temporary = None
        try:
            filepath, data = asset.path, asset.data
            factor = _get(occ, 'factor', 1.0)
            origin = _get(occ, 'origin', 0)
            suffix = os.path.splitext(path)[1] or '.wav'
            if abs(factor - 1.0) > 1e-5:
                try:
                    if suffix.casefold() != '.wav':
                        raise ValueError('Only PCM WAV can be retimed')
                    if factor < 0:
                        with wave.open(io.BytesIO(data), 'rb') as source:
                            origin += factor * source.getnframes() / source.getframerate()
                    data = _retime_wav(data, factor)
                    filepath = None
                except (EOFError, ValueError, wave.Error) as exc:
                    warnings.append(f'Sound retiming unavailable for {path}: {exc}')
            if not filepath:
                with tempfile.NamedTemporaryFile(suffix=suffix, delete=False) as f:
                    temporary = f.name
                    f.write(data)
                filepath = temporary
            # Source time zero maps to origin. Blender trims to the visible interval.
            strip = editor.strips.new_sound(elem.get('name', path), str(filepath), channel,
                                             _frame(origin, fps, frame_origin))
            if temporary:
                strip.sound.pack()
            strip.frame_final_start = start
            strip.frame_final_end = end
            volume = max(0.0, float(sound.get('volume', 1))) if sound else 1.0
            strip.volume = volume
            _sound_fades(strip, elem, doc, occ, fps, start, end, volume)
            stats['sounds'] += 1
        except (OSError, RuntimeError, ValueError) as ex:
            warnings.append('Could not import sound %s: %s' % (path, ex))
        finally:
            if temporary:
                try:
                    os.remove(temporary)
                except OSError:
                    pass
    for occ in sorted(blacks, key=lambda x: _get(x, 'start')):
        start = _frame(_get(occ, 'start'), fps, frame_origin)
        end = max(start + 1, _frame(_get(occ, 'end'), fps, frame_origin))
        channel = lane(start, end)
        if channel is None:
            warnings.append('Sequencer channel limit reached for black overlay')
            continue
        strip = editor.strips.new_effect('SFM black', 'COLOR', channel, start, length=end - start)
        strip.color = (0, 0, 0)
        stats['black_overlays'] += 1
    for occ, name, overlay_scene, values in prepared:
        start = _frame(_get(occ, 'start'), fps, frame_origin)
        end = max(start + 1, _frame(_get(occ, 'end'), fps, frame_origin))
        channel = lane(start, end)
        if channel is None:
            warnings.append('Sequencer channel limit reached for overlay ' + name)
            continue
        strip = editor.strips.new_scene('SFM overlay ' + name, overlay_scene, channel, start)
        strip.frame_final_end = end
        strip.blend_type = 'ADD' if str(values.get('$additive', '0')) == '1' else 'ALPHA_OVER'
        stats['image_overlays'] += 1
    return output_scene, stats, warnings

