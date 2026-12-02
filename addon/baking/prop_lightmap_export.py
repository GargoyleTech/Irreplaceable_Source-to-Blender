"""Validate baked prop images and export standalone PPLs or a BSP pak copy."""
from dataclasses import replace
import hashlib
import os
from pathlib import Path
import tempfile

import bpy

from ..bsp.bsp_lightmap_io import build_pakfile_copy, write_bsp_copy, write_bsp_payload
from ..lightmaps.color_management import SCENE_LINEAR_ENCODING, scene_linear_pixels_to_source
from .source_geometry import read_bake_source
from ..lightmaps.lightmap_preview import is_bake_active
from ..models.ppl_data import PPL_MIP_CHANNELS, build_ppl, encode_ppl_mips, shared_lod0_groups
from ..models.prop_data import PplLighting, parse_ppl
from .prop_lightmap_bake import IMAGE_PREFIX, REUSED_GROUPS, read_source_ppls, receiver_digest
from ..assets.texture_data import wrap_dds


def _original_bgra(mesh, format_name):
    """Expand untouched compressed PPL mip levels to BGRA8888 without gamma/primary conversion."""
    if format_name == 'BGRA8888':
        return mesh.mips
    import numpy as np
    result = []
    with tempfile.TemporaryDirectory(prefix='source_bsp_ppl_mips_') as directory:
        for level, mip in enumerate(mesh.mips):
            w, h = max(1, mesh.width >> level), max(1, mesh.height >> level)
            path = Path(directory) / 'mip.dds'
            path.write_bytes(wrap_dds(w, h, format_name, (mip,)))
            image = bpy.data.images.load(str(path), check_existing=False)
            try:
                image.colorspace_settings.name = 'Non-Color'
                image.alpha_mode = 'CHANNEL_PACKED'
                pixels = np.empty(w*h*4, np.float32)
                if tuple(image.size) != (w, h):
                    raise ValueError('Could not decode original PPL mip')
                image.pixels.foreach_get(pixels)
                rgba = np.floor(np.clip(pixels.reshape(h, w, 4)[::-1], 0, 1)*255 + .5).astype(np.uint8)
                result.append(rgba[:, :, [2, 1, 0, 3]].tobytes())
            finally:
                bpy.data.images.remove(image)
    return tuple(result)


def collect_ppl_replacements(document, import_id, *, objects=None, prop_indices=None):
    """Return complete validated PPL files; no disk writes or preview mutations."""
    import numpy as np
    if is_bake_active(bpy.context.scene):
        raise ValueError('Wait for the lighting bake to finish before exporting')
    objects = list(bpy.context.scene.objects if objects is None else objects)
    objects = [obj for obj in objects if obj.type == 'MESH' and obj.get('sbsp_import_id') == import_id
               and 'sbsp_prop_index' in obj
               and (prop_indices is None or obj['sbsp_prop_index'] in prop_indices)]
    baked = [obj for obj in objects if obj.get('sbsp_ppl_bake_job')]
    if not baked:
        return {}
    original_files = read_source_ppls(document)
    bpy.context.view_layer.update()
    replacements = {}
    for prop_index in sorted({obj['sbsp_prop_index'] for obj in baked}):
        peers = [obj for obj in objects if obj['sbsp_prop_index'] == prop_index]
        jobs = {obj.get('sbsp_ppl_bake_job') for obj in peers}
        if None in jobs or len(jobs) != 1:
            raise ValueError(f'Prop {prop_index}: every part must belong to the same completed PPL bake')
        parts = sorted(obj.get('sbsp_prop_model_part', -1) for obj in peers)
        if len(parts) != len(set(parts)) or any(list(obj.get('sbsp_ppl_bake_parts', ())) != parts for obj in peers):
            raise ValueError(f'Prop {prop_index}: baked model parts were removed or duplicated; rebake')
        filename = f'texelslighting_{prop_index}.ppl'
        original = original_files.get(filename)
        if original is None:
            raise ValueError(f'{filename}: original is missing from the source BSP')
        lighting = parse_ppl(original)
        # Match the map's texel layout whenever it is directly writable.
        output_format = lighting.format if lighting.format in PPL_MIP_CHANNELS else 'BGRA8888'
        source_digest = hashlib.sha256(original).hexdigest()
        images = {}
        reused_groups = {}
        aliases = shared_lod0_groups(lighting)
        for obj in peers:
            if obj.get('sbsp_source_sha256') != document.source_sha256:
                raise ValueError('The source BSP changed since import; reimport before exporting PPLs')
            groups = set(obj.get('sbsp_ppl_bake_groups', ()))
            keys = {int(key[len(IMAGE_PREFIX):]) for key in obj.keys() if key.startswith(IMAGE_PREFIX)}
            reused = set(obj.get(REUSED_GROUPS, ()))
            if not keys or groups != (keys | reused) or keys & reused:
                raise ValueError(f'{obj.name}: incomplete PPL bake bindings')
            for group in reused:
                base = aliases.get(group)
                if len(peers) != 1 or base not in keys or group in reused_groups:
                    raise ValueError(f'{obj.name}: invalid LOD 0 reuse binding; rebake before exporting')
                reused_groups[group] = base
            digest = receiver_digest(obj)
            for group in sorted(keys):
                image = obj[IMAGE_PREFIX + str(group)]
                if group in images or not 0 <= group < len(lighting.meshes):
                    raise ValueError('Duplicate or invalid PPL strip-group identity')
                if not isinstance(image, bpy.types.Image):
                    raise ValueError('A baked PPL image has been removed')
                spec = lighting.meshes[group]
                checks = {'sbsp_source_sha256': document.source_sha256, 'sbsp_import_id': import_id,
                          'sbsp_prop_index': prop_index, 'sbsp_ppl_group': group, 'sbsp_ppl_lod': spec.lod,
                          'sbsp_ppl_source_digest': source_digest, 'sbsp_receiver_digest': digest,
                          'sbsp_job_id': obj['sbsp_ppl_bake_job'], 'sbsp_job_state': 'complete',
                          'sbsp_prop_model_checksum': f'{lighting.checksum:08x}',
                          'sbsp_color_encoding': SCENE_LINEAR_ENCODING}
                if any(image.get(key) != value for key, value in checks.items()):
                    raise ValueError(f'{obj.name}: stale or incomplete PPL bake; rebake before exporting')
                if (tuple(image.size) != (spec.width, spec.height) or not image.is_float
                        or image.colorspace_settings.is_data
                        or image.colorspace_settings.name != image.get('sbsp_bake_working_space')):
                    raise ValueError(f'{image.name}: baked PPL size or color space was changed')
                pixels = np.empty(len(image.pixels), np.float32)
                image.pixels.foreach_get(pixels)
                # Image.pixels is in the CURRENT working space, including packed
                # EXRs baked in a different space and loaded/converted by Blender.
                pixels = scene_linear_pixels_to_source(pixels)
                images[group] = encode_ppl_mips(pixels, spec.width, spec.height, format_name=output_format)
        for group, base in reused_groups.items():
            images[group] = images[base]
        meshes = []
        for index, mesh in enumerate(lighting.meshes):
            if index in images:
                mesh = replace(mesh, mips=images[index])
            elif output_format != lighting.format:
                mesh = replace(mesh, mips=_original_bgra(mesh, lighting.format))
            meshes.append(mesh)
        replacements[filename] = build_ppl(PplLighting(lighting.checksum, output_format, tuple(meshes)))
    return replacements


def selected_baked_prop_lightmaps(context):
    """Ignore unrelated objects and props which have no completed PPL job."""
    return [obj for obj in context.selected_objects
            if obj.type == 'MESH' and obj.get('sbsp_schema') == 1
            and 'sbsp_prop_index' in obj and obj.get('sbsp_ppl_bake_job')]


def export_selected_prop_lightmaps(context, output_path, *, bsp=False):
    selected = selected_baked_prop_lightmaps(context)
    if not selected:
        raise ValueError('Select imported props with a completed PPL bake')
    if len({obj.get('sbsp_import_id') for obj in selected}) != 1:
        raise ValueError('Export one BSP import at a time')
    owner = selected[0]
    document = read_bake_source(owner)
    replacements = collect_ppl_replacements(document, owner['sbsp_import_id'], objects=context.scene.objects,
                                           prop_indices={obj['sbsp_prop_index'] for obj in selected})
    if not replacements:
        raise ValueError('No completed PPL files to export')
    if bsp:
        payload = build_pakfile_copy(document, replacements)
        # Share source-overwrite checks, atomic writes and BSP validation.
        if document.path.startswith('game://'):
            from ..assets.game_mount import GameMount
            asset = GameMount(owner['sbsp_game_directory']).find(owner['sbsp_mounted_map'])
            if asset is None or hashlib.sha256(asset.data).hexdigest() != document.source_sha256:
                raise ValueError('The mounted BSP changed since import')
            destination = Path(output_path).resolve()
            if asset.path is not None and (destination == asset.path.resolve() or
                    destination.exists() and os.path.samefile(asset.path, destination)):
                raise ValueError('Refusing to overwrite the source BSP')
            return write_bsp_payload(payload, destination), len(replacements)
        output = write_bsp_copy(document, None, output_path, payload=payload)
        return str(output), len(replacements)
    destination = Path(output_path).resolve()
    destination.mkdir(parents=True, exist_ok=True)
    # Prepare and validate every file before replacing any previous output.
    staged = []
    try:
        for name, payload in replacements.items():
            with tempfile.NamedTemporaryFile(dir=destination, prefix='.' + name, suffix='.tmp', delete=False) as stream:
                staged.append((Path(stream.name), destination / name))
                stream.write(payload)
                stream.flush()
                os.fsync(stream.fileno())
            if staged[-1][0].read_bytes() != payload:
                raise OSError('Written PPL failed verification')
        for temporary, target in staged:
            os.replace(temporary, target)
    finally:
        for temporary, _ in staged:
            temporary.unlink(missing_ok=True)
    return str(destination), len(replacements)
