"""Validated lightmap export. Datablock names are display only."""
import json
import math

import bpy
from bpy.props import BoolProperty, EnumProperty, StringProperty
from bpy.types import Operator
from bpy_extras.io_utils import ExportHelper, ImportHelper

from ..bsp.bsp_lightmap_io import (brush_lightmap_remap, build_bsp_copy, build_remapped_bsp_copy,
                              parse_document, read_document, write_bsp_copy, write_bsp_payload)
from ..assets.game_mount import GameMount
from .lightmap_data import decode_rgbexp32_block, encode_rgbexp32, patch_lightmap_blocks, pixel_digest
from .lightmap_atlas import original_images, baked_images
from .color_management import SCENE_LINEAR_ENCODING, scene_linear_pixels_to_source, working_space


def _validate_bake_job(candidates, import_id, job_id, roles):
    """Detect removed results and receivers changed after a completed bake."""
    from ..baking.source_geometry import geometry_digest

    if any(image.get('sbsp_bake_schema', 0) >= 2 for image in candidates.values()):
        try:
            manifest = json.loads(bpy.context.scene.get('sbsp_job_manifest', ''))
            expected = {tuple(key) for key in manifest['images'] if key[2] in roles}
            valid = manifest['job_id'] == job_id and manifest['import_id'] == import_id
        except (ValueError, KeyError, TypeError, IndexError) as error:
            raise ValueError('Missing or invalid completed bake manifest; rebake the map brushes') from error
        if not valid or expected != set(candidates):
            raise ValueError('The completed bake is missing images or has unexpected results; rebake before exporting')

    receivers = {}
    for obj in bpy.context.scene.objects:
        if obj.type == 'MESH' and obj.get('sbsp_import_id') == import_id:
            key = (obj.get('sbsp_source_sha256'), obj.get('sbsp_lighting_mode'), obj.get('sbsp_lightofs'))
            receivers.setdefault(key, []).append(obj)
    digests = {}
    provenance = {}
    for (offset, slot, _role), image in candidates.items():
        key = (image.get('sbsp_source_sha256'), image.get('sbsp_lighting_mode'), offset)
        peers = receivers.get(key, ())
        if len(peers) != 1:
            raise ValueError(f'{image.name}: expected one unchanged brush receiver; rebake before exporting')
        obj = peers[0]
        if image.get('sbsp_face_index') != obj.get('sbsp_face_index'):
            raise ValueError(f'{image.name}: receiver identity changed; rebake before exporting')
        if image.get('sbsp_luxel_scale') and image.get('sbsp_flip_v') != obj.get('sbsp_flip_v'):
            raise ValueError(f'{image.name}: receiver UV orientation changed; rebake before exporting')
        if obj.modifiers:
            raise ValueError(f'{obj.name}: modifiers were added after baking; apply/remove them and rebake')
        if key not in digests:
            digests[key] = geometry_digest(obj)
        if not image.get('sbsp_geometry_digest') or image['sbsp_geometry_digest'] != digests[key]:
            raise ValueError(f'{obj.name}: geometry, transform or lightmap UVs changed after baking; rebake before exporting')
        value = (image.get('sbsp_face_index'), image.get('sbsp_flip_v'), image.get('sbsp_geometry_digest'))
        if (offset, slot) in provenance and provenance[(offset, slot)] != value:
            raise ValueError(f'{image.name}: inconsistent four-pass bake provenance; rebake before exporting')
        provenance[(offset, slot)] = value


def _export_pixels(image, width, height):
    if tuple(image.size) != (width, height):
        raise ValueError(f"{image.name}: image dimensions differ from the bake layout")
    if not image.is_float:
        raise ValueError(f"{image.name}: a float lightmap image is required")
    pixels = list(image.pixels[:])
    if len(pixels) != width * height * 4:
        raise ValueError(f"{image.name}: missing pixel data")
    encoding = image.get('sbsp_color_encoding')
    if encoding == SCENE_LINEAR_ENCODING:
        pixels = scene_linear_pixels_to_source(pixels).tolist()
    elif encoding or working_space() != 'Linear Rec.709':
        action = 'rebake' if image.get('sbsp_kind') == 'baked' else 'reimport'
        raise ValueError(f'{image.name}: missing or unsupported working-space encoding; {action} before exporting')
    # Original pixels are always unflipped BSP bytes. Bakes follow UV space.
    if image.get('sbsp_kind') == 'baked' and image.get('sbsp_flip_v', False):
        stride = width * 4
        pixels = [v for y in range(height - 1, -1, -1)
                  for v in pixels[y * stride:(y + 1) * stride]]
    return pixels


def _original_pixels_unchanged(pixels, document, start, width, height):
    """Ignore only float matrix roundoff, retaining noncanonical BSP encodings."""
    import numpy as np

    expected = np.asarray(decode_rgbexp32_block(document.lighting, start, width, height),
                          np.float32).reshape(-1, 4)
    actual = np.asarray(pixels, np.float32).reshape(-1, 4)
    # A channel can be zero before a gamut roundtrip. Bound error by the entire
    # pixel's magnitude, far below one RGBExp32 mantissa step (1/255 of peak).
    tolerance = np.max(np.abs(expected[:, :3]), axis=1, keepdims=True) * 2e-6
    return (np.array_equal(actual[:, 3], expected[:, 3]) and
            np.all(np.abs(actual[:, :3] - expected[:, :3]) <= tolerance))


def collect_replacements(document, import_id, image_source='BAKED',
                         replacement_mode='BASE', job_id=None, images=None):
    """Return validated patches and image count without changing scene data."""
    replacements, count, remaps = _collect_replacements(
        document, import_id, image_source, replacement_mode, job_id, images)
    if remaps:
        raise ValueError('Resized lightmaps require BSP copy export')
    return replacements, count


def _collect_replacements(document, import_id, image_source, replacement_mode, job_id, images=None):
    if not import_id:
        raise ValueError('Choose an object from a new Source BSP import first; old scenes need reimporting')
    if image_source not in {'ORIGINAL', 'BAKED'}:
        raise ValueError('Unknown lightmap image source')
    if replacement_mode not in {'BASE', 'RAW_RNM'}:
        raise ValueError('Unknown replacement mode')
    if replacement_mode == 'RAW_RNM' and image_source != 'BAKED':
        raise ValueError('Raw directional export requires a complete four-pass bake')
    if image_source == 'BAKED' and not job_id:
        raise ValueError('No completed bake job is active')
    candidates = {}
    roles = ('base',) if replacement_mode == 'BASE' else ('base', 'rnm0', 'rnm1', 'rnm2')
    image_pool = bpy.data.images if images is None else images
    views = (original_images(image_pool, import_id) if image_source == 'ORIGINAL'
             else baked_images(image_pool, import_id, job_id))
    for image in views:
        if image.get('sbsp_import_id') != import_id:
            continue
        if image.get('sbsp_kind') != image_source.lower():
            continue
        if image_source == 'BAKED' and image.get('sbsp_job_id') != job_id:
            continue
        if image.get('sbsp_role') not in roles:
            continue
        if image.get('sbsp_schema') != 1 or image.get('sbsp_units') != 'rgbexp32_normalized_255':
            raise ValueError(f'{image.name}: unsupported lightmap schema or units; reimport')
        if image.get('sbsp_source_sha256') != document.source_sha256:
            raise ValueError('The source BSP differs from the imported file; reimport before exporting')
        if image.get('sbsp_lighting_mode') != document.mode:
            raise ValueError('Selected lighting mode does not match the imported images')
        if image_source == 'BAKED' and image.get('sbsp_job_state') != 'complete':
            raise ValueError(f'{image.name}: incomplete bake')
        key = (int(image['sbsp_lightofs']), int(image['sbsp_style_slot']), image['sbsp_role'])
        if key in candidates:
            raise ValueError(f'Duplicate lightmap identity at {key}; remove the duplicate or select another import')
        candidates[key] = image
    if not candidates:
        raise ValueError('No matching lightmaps found for this import and bake job')
    if image_source == 'BAKED':
        bpy.context.view_layer.update()
        _validate_bake_job(candidates, import_id, job_id, roles)

    replacements, remaps = {}, {}
    for (lightofs, slot, role), image in candidates.items():
        group = document.layout.get(lightofs)
        if group is None:
            raise ValueError(f'{image.name}: unknown source sample group')
        start, length = group.range_for(slot, role)
        size = (group.width, group.height)
        if image_source == 'BAKED' and 'sbsp_luxel_scale' in image.keys():
            remap = brush_lightmap_remap(document, lightofs)
            if (remap is None or tuple(image.get('sbsp_original_size', ())) != size or
                    (image.get('sbsp_face_index'),) != group.face_indices or
                    not math.isclose(image['sbsp_luxel_scale'], remap.scale)):
                raise ValueError(f'{image.name}: resized bake layout does not match the source BSP')
            if group.block_count == 4 and replacement_mode != 'RAW_RNM':
                raise ValueError('Resized bump-lit faces require Experimental raw four-pass set for export')
            remaps[lightofs] = remap
            size = remap.size
        if (image.get('sbsp_width'), image.get('sbsp_height')) != size:
            raise ValueError(f'{image.name}: stored dimensions do not match the expected layout')
        if image.get('sbsp_style_id') != group.styles[slot]:
            raise ValueError(f'{image.name}: light style metadata does not match the BSP')
        if (image.get('sbsp_block_offset'), image.get('sbsp_block_length')) != (start, length):
            raise ValueError(f'{image.name}: stored sample range does not match the BSP')
        pixels = _export_pixels(image, *size)
        # Keep every original bit when a float32 import has not been edited.
        if image_source == 'ORIGINAL' and pixel_digest(pixels) == image.get('sbsp_pixel_digest'):
            continue
        if (image_source == 'ORIGINAL' and image.get('sbsp_color_encoding') == SCENE_LINEAR_ENCODING
                and _original_pixels_unchanged(pixels, document, start, *size)):
            continue
        if group.styles != (0,) or slot != 0:
            raise ValueError('Editing animated or multiple light styles is not supported; originals are preserved')
        if replacement_mode == 'RAW_RNM':
            required_roles = roles if group.block_count == 4 else ('base',)
            if any((lightofs, slot, required) not in candidates for required in required_roles):
                raise ValueError(f'Incomplete four-pass set at light offset {lightofs}')
        if image.get('sbsp_color_encoding') == SCENE_LINEAR_ENCODING:
            # Source cannot store colors outside Rec.709. Clip negative channels
            # at this boundary only; keep the bake's full gamut and HDR values.
            pixels = [max(value, 0.0) if index % 4 != 3 else value
                      for index, value in enumerate(pixels)]
        replacements[(lightofs, slot, role)] = encode_rgbexp32(pixels, *size)
    return replacements, len(candidates), remaps


def _prepare_export(document, import_id, image_source, replacement_mode, job_id):
    replacements, count, remaps = _collect_replacements(
        document, import_id, image_source, replacement_mode, job_id)
    changed = sum(offset in remaps or document.lighting[start:start + length] != payload
                  for (offset, slot, role), payload in replacements.items()
                  for start, length in [document.layout[offset].range_for(slot, role)])
    # Include completed prop lightmaps in the same copy as the brush results.
    from ..baking.prop_lightmap_export import collect_ppl_replacements
    from ..bsp.bsp_lightmap_io import build_pakfile_copy
    ppls = collect_ppl_replacements(document, import_id)
    if remaps:
        payload = build_remapped_bsp_copy(document, replacements, remaps)
        if ppls:
            payload = build_pakfile_copy(parse_document(payload, lighting_mode=document.mode), ppls)
        return None, payload, changed, count, len(remaps)
    lighting = patch_lightmap_blocks(
        document.lighting, document.layout, replacements, update_summaries=True)
    payload = None
    if ppls:
        payload = build_bsp_copy(document, lighting)
        payload = build_pakfile_copy(parse_document(payload, lighting_mode=document.mode), ppls)
    return lighting, payload, changed, count, 0


def write_lightmaps_to_bsp_copy(bsp_path, use_alt_texstring_mode=False, *,
                              import_id=None, lighting_mode='AUTO',
                              image_source='ORIGINAL', replacement_mode='BASE',
                              job_id=None, output_path=None, validate_only=False):
    """Validate and atomically write lm/name.bsp with the selected bake or edits."""
    document = read_document(bsp_path, lighting_mode)
    if import_id is None:
        import_id = bpy.context.scene.get('sbsp_import_id')
    if job_id is None:
        job_id = bpy.context.scene.get('sbsp_job_id')
    lighting, payload, changed, count, resized = _prepare_export(
        document, import_id, image_source, replacement_mode, job_id)
    if validate_only:
        return None, changed, count, resized
    output = write_bsp_copy(document, lighting, output_path, payload=payload)
    return str(output), changed, count, resized


def write_mounted_lightmaps_to_bsp_copy(game_directory, mounted_map, output_path, *,
                                         import_id, lighting_mode='AUTO', image_source='BAKED',
                                         replacement_mode='BASE', job_id=None, validate_only=False):
    """Reload and validate an archived source, then write a chosen loose copy."""
    from pathlib import Path
    import os

    asset = GameMount(game_directory).find(mounted_map)
    if asset is None:
        raise FileNotFoundError(f'Mounted map not found: {mounted_map}')
    document = parse_document(asset.data, path=asset.source, lighting_mode=lighting_mode)
    lighting, payload, changed, count, resized = _prepare_export(
        document, import_id, image_source, replacement_mode, job_id)
    if validate_only:
        return None, changed, count, resized
    if not output_path:
        raise ValueError('Choose a destination for the BSP copy')
    destination = Path(output_path).resolve()
    if asset.path is not None:
        source = asset.path.resolve()
        if destination == source or (destination.exists() and os.path.samefile(source, destination)):
            raise ValueError('Refusing to overwrite the source BSP')
    if payload is None:
        payload = build_bsp_copy(document, lighting)
    output = write_bsp_payload(payload, destination)
    return output, changed, count, resized


class TF2_OT_export_lightmaps_to_bsp(Operator, ImportHelper):
    """Validate and export lightmaps to lm/<source filename>.bsp; source stays unchanged"""
    bl_idname = 'tf2.export_lightmaps_to_bsp'
    bl_label = 'Export Source Lightmaps to BSP Copy'

    filename_ext = '.bsp'
    filter_glob: StringProperty(default='*.bsp', options={'HIDDEN'})
    import_id: StringProperty(options={'HIDDEN'})
    image_source: EnumProperty(
        name='Images',
        items=[('BAKED', 'Latest completed bake', 'Use the active completed bake job'),
               ('ORIGINAL', 'Imported images / edits', 'Preserve unedited bytes; export edits to imported base images')],
        default='BAKED')
    replacement_mode: EnumProperty(
        name='Replace',
        items=[('BASE', 'Base only', 'Preserve every original directional sample'),
               ('RAW_RNM', 'Experimental raw four-pass set',
                'Write all four raw responses without engine brightness normalization; requires game calibration')],
        default='BASE')
    lighting_mode: EnumProperty(
        name='Lighting',
        items=[('AUTO', 'Auto (prefer HDR)', ''), ('LDR', 'LDR', ''), ('HDR', 'HDR', '')],
        default='AUTO')
    validate_only: BoolProperty(name='Validate only', default=False)

    def invoke(self, context, event):
        owner = context.scene
        if not (self.image_source == 'BAKED' and context.scene.get('sbsp_job_id')):
            active = context.active_object
            if active is not None and active.get('sbsp_import_id'):
                owner = active
        self.import_id = owner.get('sbsp_import_id', '')
        self.filepath = owner.get('sbsp_source_path', '')
        mode = owner.get('sbsp_lighting_mode', 'AUTO')
        self.lighting_mode = mode if mode in {'AUTO', 'LDR', 'HDR'} else 'AUTO'
        if not self.properties.is_property_set('replacement_mode'):
            self.replacement_mode = 'RAW_RNM' if context.scene.get('sbsp_bake_directional') else 'BASE'
        if (owner.get('sbsp_mounted_map') and owner.get('sbsp_game_directory') and
                owner.get('sbsp_source_path', '').startswith('game://')):
            return bpy.ops.tf2.export_mounted_lightmaps(
                'INVOKE_DEFAULT', import_id=self.import_id,
                game_directory=owner['sbsp_game_directory'], mounted_map=owner['sbsp_mounted_map'],
                lighting_mode=self.lighting_mode, image_source=self.image_source,
                replacement_mode=self.replacement_mode)
        return ImportHelper.invoke(self, context, event)

    def draw(self, context):
        self.layout.prop(self, 'image_source')
        self.layout.prop(self, 'replacement_mode')
        self.layout.prop(self, 'lighting_mode')
        self.layout.prop(self, 'validate_only')
        if self.replacement_mode == 'RAW_RNM':
            self.layout.label(text='Raw responses: engine calibration pending.', icon='INFO')

    def execute(self, context):
        try:
            output, changed, count, resized = write_lightmaps_to_bsp_copy(
                self.filepath, import_id=self.import_id or context.scene.get('sbsp_import_id'),
                lighting_mode=self.lighting_mode, image_source=self.image_source,
                replacement_mode=self.replacement_mode, job_id=context.scene.get('sbsp_job_id'),
                validate_only=self.validate_only)
        except (ValueError, OSError, KeyError, IndexError) as exc:
            self.report({'ERROR'}, str(exc))
            return {'CANCELLED'}
        detail = f' ({resized} resized faces)' if resized else ''
        if self.validate_only:
            self.report({'INFO'}, f'Validated {count} images; {changed} sample blocks would change{detail}')
        else:
            self.report({'INFO'}, f'Exported {changed} changed blocks{detail} to {output}')
        return {'FINISHED'}


class TF2_OT_export_mounted_lightmaps(Operator, ExportHelper):
    """Validate a mounted BSP and save a separate lightmap-edited copy"""
    bl_idname = 'tf2.export_mounted_lightmaps'
    bl_label = 'Save Mounted Source BSP Copy'
    filename_ext = '.bsp'
    filter_glob: StringProperty(default='*.bsp', options={'HIDDEN'})
    import_id: StringProperty(options={'HIDDEN'})
    game_directory: StringProperty(options={'HIDDEN'})
    mounted_map: StringProperty(options={'HIDDEN'})

    def invoke(self, context, event):
        from pathlib import PurePosixPath
        self.filepath = bpy.path.abspath('//') + PurePosixPath(self.mounted_map).name
        return ExportHelper.invoke(self, context, event)

    def draw(self, context):
        TF2_OT_export_lightmaps_to_bsp.draw(self, context)

    def execute(self, context):
        try:
            output, changed, count, resized = write_mounted_lightmaps_to_bsp_copy(
                self.game_directory, self.mounted_map, self.filepath,
                import_id=self.import_id, lighting_mode=self.lighting_mode,
                image_source=self.image_source, replacement_mode=self.replacement_mode,
                job_id=context.scene.get('sbsp_job_id'), validate_only=self.validate_only)
        except (ValueError, OSError, KeyError, IndexError) as exc:
            self.report({'ERROR'}, str(exc))
            return {'CANCELLED'}
        detail = f' ({resized} resized faces)' if resized else ''
        if self.validate_only:
            self.report({'INFO'}, f'Validated {count} images; {changed} sample blocks would change{detail}')
        else:
            self.report({'INFO'}, f'Exported {changed} changed blocks{detail} to {output}')
        return {'FINISHED'}


TF2_OT_export_mounted_lightmaps.__annotations__.update({
    name: TF2_OT_export_lightmaps_to_bsp.__annotations__[name]
    for name in ('image_source', 'replacement_mode', 'lighting_mode', 'validate_only')
})
