"""Per-texel static-prop bakes, with complete PPL LODs and isolated publication."""
from array import array
from collections import Counter
from contextlib import ExitStack
import hashlib
import json
import math
import re
from time import perf_counter
import uuid

import bpy

from .bake_materials import ReceiverTargetPool, can_merge_transport, remove_temporary_materials
from .bake_sampling import DENOISE_GUTTER, lighting_bake_pass
from ..lightmaps.color_management import set_scene_linear_image, working_space
from ..assets.game_mount import GameAssets, GameMount
from ..lightmaps.lightmap_atlas import pack_rectangles
from .scene_state import BakeSceneState, can_merge_object, merge_exclusions
from .source_geometry import geometry_digest, read_bake_source
from ..lightmaps.lightmap_data import fill_uncovered_luxels
from ..lightmaps.lightmap_preview import is_bake_active, set_bake_active
from ..models.mdl_mesh import parse_model
from ..models.ppl_data import ppl_uv_tiles, shared_lod0_groups
from ..models.prop_data import parse_ppl, match_ppl, pak_lighting
from ..models.prop_lighting import assign_prop_lightmaps
from ..materials.texture_proxies import has_transform_proxy
from .vertex_light_bake import MAX_BATCH_CORNERS, VertexBakeJob, _can_merge_transform


IMAGE_PREFIX = 'sbsp_ppl_bake_image_'
REUSED_GROUPS = 'sbsp_ppl_bake_reused_groups'


def _atlas_size(rectangles, gutter):
    # Power-of-two dimensions keep the scale and offset of a texel exact
    # for the usual power-of-two Source lightmap sizes.
    right = max(x + width for x, _, width, _ in rectangles) + gutter
    top = max(y + height for _, y, _, height in rectangles) + gutter
    return 1 << (right - 1).bit_length(), 1 << (top - 1).bit_length()


def _accumulate_luxels(total, counts, rgba):
    covered = rgba[..., 3] > 0
    total[covered] += rgba[covered, :3]
    counts[covered] += 1


def _average_luxels(total, counts):
    import numpy as np

    rgba = np.zeros((*counts.shape, 4), np.float32)
    valid = counts > 0
    np.divide(total, counts[..., None], out=rgba[..., :3], where=valid[..., None])
    rgba[..., 3] = valid
    return rgba.ravel()


def _ppl_bake_candidate(obj):
    """Ignore selected objects that cannot receive an existing prop lightmap."""
    return (obj.type == 'MESH' and obj.get('sbsp_schema') == 1
            and 'sbsp_prop_index' in obj and obj.get('sbsp_prop_lightmap_status') == 'MATCHED'
            and 'sbsp_prop_model_part' in obj
            and not obj.get('sbsp_sky') and not getattr(obj, 'sbsp_bake_exclude', False)
            and not obj.hide_render and obj.visible_get() and not obj.modifiers
            and not obj.library and not obj.data.library
            and bool(obj.data.vertices) and bool(obj.data.polygons)
            and obj.data.uv_layers.get('material') is not None
            and len(obj.get('sbsp_ppl_face_groups', ())) == len(obj.data.polygons)
            and bool(obj.material_slots) and all(slot.material is not None for slot in obj.material_slots))


def receiver_digest(obj, materials=None):
    """Include material UVs, custom normals and group ownership in provenance."""
    digest = hashlib.sha256(geometry_digest(obj).encode())
    uv = obj.data.uv_layers.get('material')
    if uv is None:
        raise ValueError(f'{obj.name}: missing material UVs')
    digest.update(array('f', (v for loop in uv.data for v in loop.uv)).tobytes())
    digest.update(array('f', (v for normal in obj.data.corner_normals for v in normal.vector)).tobytes())
    digest.update(json.dumps(list(obj.get('sbsp_ppl_face_groups', ()))).encode())
    digest.update(json.dumps([obj.get(key) for key in ('sbsp_prop_model', 'sbsp_prop_model_checksum',
                                                      'sbsp_prop_model_part', 'sbsp_prop_flags')]).encode())
    # Per-face material parameters survive slot splitting when previews bind.
    materials = [slot.material for slot in obj.material_slots] if materials is None else materials
    parameters = [materials[polygon.material_index].get('sbsp_vmt_parameters', '{}')
                  if materials[polygon.material_index] else '' for polygon in obj.data.polygons]
    digest.update(json.dumps(parameters).encode())
    return digest.hexdigest()


def read_source_ppls(document):
    result = {}
    archive = pak_lighting(document)
    if archive is None:
        raise ValueError('The source BSP has no embedded PPL files')
    with archive:
        for info in archive.infolist():
            name = info.filename.replace('\\', '/').casefold()
            if re.fullmatch(r'texelslighting_\d+\.ppl', name):
                if name in result:
                    raise ValueError(f'Ambiguous embedded PPL: {name}')
                result[name] = archive.read(info)
    return result


def _model_bytes(provider, name):
    stem = name.rsplit('.', 1)[0]
    mdl, vvd = provider.find(name), provider.find(stem + '.vvd')
    vtx = next((asset for suffix in ('.dx90.vtx', '.dx80.vtx', '.sw.vtx', '.vtx')
                if (asset := provider.find(stem + suffix)) is not None), None)
    if mdl is None or vvd is None or vtx is None:
        raise ValueError(f'{name}: model assets are required to bake every PPL LOD')
    return mdl.data, vvd.data, vtx.data


def _bake_uv_coordinates(mesh, source_materials):
    """Use the same static base transform as Source's PPL shader."""
    import numpy as np

    coordinates = np.empty((len(mesh.loops), 2), np.float32)
    mesh.uv_layers['material'].data.foreach_get('uv', coordinates.ravel())
    slots = np.empty(len(mesh.polygons), np.int32)
    counts = np.empty_like(slots)
    mesh.polygons.foreach_get('material_index', slots)
    mesh.polygons.foreach_get('loop_total', counts)
    for slot in np.unique(slots):
        material = source_materials[slot]
        values = json.loads(material.get('sbsp_vmt_parameters', '{}')) if material else {}
        if has_transform_proxy(values, '$basetexturetransform'):
            raise ValueError('Animated base UV transforms cannot be baked into static prop lightmaps')
        fields = {name: [float(v) for v in numbers.split()] for name, numbers in re.findall(
            r'(center|scale|rotate|translate)\s+([-+\d.eE]+(?:\s+[-+\d.eE]+)?)',
            str(values.get('$basetexturetransform', '')).lower())}
        center, scale, translation = (fields.get('center', [.5, .5]), fields.get('scale', [1, 1]),
                                      fields.get('translate', [0, 0]))
        angle = math.radians(fields.get('rotate', [0])[0])
        if (any(len(v) != 2 for v in (center, scale, translation))
                or not all(map(math.isfinite, (*center, *scale, *translation, angle)))):
            raise ValueError('Invalid prop base UV transform')
        if scale == [1, 1] and translation == [0, 0] and angle == 0:
            continue
        cosine, sine = math.cos(angle), math.sin(angle)
        mask = np.repeat(slots == slot, counts)
        u, v = coordinates[mask].astype(np.float64).T
        x, y = (u-center[0])*scale[0], (1-v-center[1])*scale[1]
        coordinates[mask, 0] = cosine*x-sine*y+center[0]+translation[0]
        coordinates[mask, 1] = 1-(sine*x+cosine*y+center[1]+translation[1])
    if not np.isfinite(coordinates).all():
        raise ValueError('PPL bake UVs must be finite')
    return coordinates


def _lower_mesh(model, source, slot_by_material):
    mesh = bpy.data.meshes.new('Source PPL temporary LOD')
    try:
        mesh.from_pydata([v.position for v in model.vertices], [], model.faces)
        mesh.update()
        for slot in source.material_slots:
            mesh.materials.append(slot.material)
        for polygon, material_id in zip(mesh.polygons, model.face_materials):
            if material_id not in slot_by_material:
                raise ValueError('Lower LOD uses a material absent from the imported prop')
            polygon.material_index = slot_by_material[material_id]
            polygon.use_smooth = True
        uv = mesh.uv_layers.new(name='material')
        for loop in mesh.loops:
            u, v = model.vertices[loop.vertex_index].uv
            uv.data[loop.index].uv = (u, 1-v)
        mesh.normals_split_custom_set_from_vertices([v.normal for v in model.vertices])
        return mesh
    except BaseException:
        bpy.data.meshes.remove(mesh)
        raise


class PropLightmapBakeJob:
    # Share the existing prop transport policy and Cycles state management.
    _prepare = VertexBakeJob._prepare

    def __init__(self, context, *, batch=True):
        started = perf_counter()
        if is_bake_active(context.scene):
            raise ValueError('A Source lighting bake is already running')
        if context.mode != 'OBJECT':
            raise ValueError('Switch to Object Mode before baking prop lighting')
        selection = list(context.selected_objects)
        selected = [obj for obj in selection if _ppl_bake_candidate(obj)]
        # A PPL belongs to the whole prop instance. Skip its other selected parts
        # too if an unselected sibling cannot participate in the complete bake.
        keys = {(obj.get('sbsp_import_id'), obj['sbsp_prop_index']) for obj in selected}
        blocked = {(obj.get('sbsp_import_id'), obj.get('sbsp_prop_index'))
                   for obj in context.scene.objects if obj.type == 'MESH'
                   and (obj.get('sbsp_import_id'), obj.get('sbsp_prop_index')) in keys
                   and not obj.get('sbsp_dynamic_shadow_proxy') and not _ppl_bake_candidate(obj)}
        selected = [obj for obj in selected
                    if (obj.get('sbsp_import_id'), obj['sbsp_prop_index']) not in blocked]
        self.skipped_count = len(selection) - len(selected)
        if not selected:
            raise ValueError('No eligible lightmapped props selected; import with Read prop lighting enabled')
        context.view_layer.update()
        self.context = context
        self.working_space = working_space()
        self.job_id = uuid.uuid4().hex
        self.uv_name = 'SourcePPLBake_' + self.job_id
        self.state = BakeSceneState(context)
        self.materials, self.images, self.staged = [], [], []
        self.receiver_pool = ReceiverTargetPool(use_bake_modes=True)
        self.batch = batch
        self.closed = False
        self.scene_restored = False
        self.index = 0
        self.timings = Counter()
        self.bake_calls = 0
        self.atlas_calls = 0
        self.denoise = getattr(context.scene, 'sbsp_ppl_bake_denoise', False)
        # Leave room around each image for the denoiser's neighborhood.
        self.gutter = DENOISE_GUTTER if self.denoise else 2
        self.batch_size = int(getattr(context.scene, 'sbsp_bake_batch_size', '2048'))
        self.preview_mode = context.scene.sbsp_lighting_preview
        self.objects, self.steps = [], []
        self.digests = {}
        self.reused_groups = {}
        reuse_lod0 = getattr(context.scene, 'sbsp_ppl_bake_reuse_lod0', True)
        imports = {obj.get('sbsp_import_id') for obj in selected}
        if len(imports) != 1:
            raise ValueError('Bake one BSP import at a time')
        self.document = read_bake_source(selected[0])
        source_ppls = read_source_ppls(self.document)
        prop_indices = {obj['sbsp_prop_index'] for obj in selected}
        self.import_id = selected[0]['sbsp_import_id']
        self.objects = [obj for obj in context.scene.objects if obj.type == 'MESH'
                        and obj.get('sbsp_import_id') == self.import_id
                        and obj.get('sbsp_prop_index') in prop_indices
                        and not obj.get('sbsp_dynamic_shadow_proxy')]
        self.layouts, self.source_digests = {}, {}
        models_cache = {}
        objects_by_prop = {}
        for obj in self.objects:
            objects_by_prop.setdefault(obj['sbsp_prop_index'], []).append(obj)
        self.parts_by_prop = {index: sorted(obj.get('sbsp_prop_model_part', -1) for obj in objects)
                              for index, objects in objects_by_prop.items()}
        for prop_index in sorted(prop_indices):
            objects = objects_by_prop[prop_index]
            name = f'texelslighting_{prop_index}.ppl'
            if name not in source_ppls:
                raise ValueError(f'Prop {prop_index}: no existing PPL in the source BSP')
            lighting = parse_ppl(source_ppls[name])
            self.layouts[prop_index] = lighting
            self.source_digests[prop_index] = hashlib.sha256(source_ppls[name]).hexdigest()
            owners = set()
            for obj in objects:
                if (obj.get('sbsp_prop_lightmap_status') != 'MATCHED' or 'sbsp_prop_model_part' not in obj
                        or len(obj.get('sbsp_ppl_face_groups', ())) != len(obj.data.polygons)):
                    raise ValueError(f'{obj.name}: reimport with Read prop lighting enabled before baking PPLs')
                if obj['sbsp_prop_model_part'] in owners:
                    raise ValueError('Duplicate prop model parts cannot share one exported PPL')
                owners.add(obj['sbsp_prop_model_part'])
                if (obj.modifiers or obj.hide_render or not obj.visible_get()
                        or getattr(obj, 'sbsp_bake_exclude', False) or obj.library or obj.data.library):
                    raise ValueError(f'{obj.name}: all parts must be visible, editable and free of modifiers')
                if not obj.material_slots or any(slot.material is None for slot in obj.material_slots):
                    raise ValueError(f'{obj.name}: prop materials are required')
                if int(obj['sbsp_prop_model_checksum'], 16) != lighting.checksum:
                    raise ValueError('Prop/PPL model checksums differ')
                self.digests[obj] = receiver_digest(obj)
            self.steps.append((prop_index, 0, [(obj, None, None) for obj in objects]))
            lods = {mesh.lod for mesh in lighting.meshes} - {0}
            if lods and reuse_lod0 and len(objects) == 1:
                aliases = shared_lod0_groups(lighting)
                obj = objects[0]
                if aliases and set(aliases.values()) == set(obj['sbsp_ppl_face_groups']):
                    self.reused_groups[obj] = sorted(aliases)
                    lods.difference_update(lighting.meshes[group].lod for group in aliases)
            if lods:
                game = objects[0].get('sbsp_prop_game_directory') or objects[0].get('sbsp_game_directory')
                model_name = objects[0]['sbsp_prop_model']
                cache_key = (game, model_name)
                if cache_key not in models_cache:
                    provider = GameAssets(self.document, GameMount(game) if game else None)
                    try:
                        buffers = _model_bytes(provider, model_name)
                    finally:
                        provider.close()
                    models_cache[cache_key] = (buffers, {0: parse_model(*buffers)})
                buffers, parsed_lods = models_cache[cache_key]
                parsed = parsed_lods[0]
                match_ppl(lighting, parsed.topology, parsed.checksum)
                expected_parts = {index for index, model in enumerate(parsed.models) if model.model_index == 0 and model.faces}
                if owners != expected_parts:
                    raise ValueError('Every imported body part is required for a complete PPL bake')
                material_maps = {}
                for obj in objects:
                    model = parsed.models[obj['sbsp_prop_model_part']]
                    if tuple(obj['sbsp_ppl_face_groups']) != model.face_groups:
                        raise ValueError('Prop faces no longer match the model strip groups')
                    material_maps[obj] = {material_id: polygon.material_index
                                         for material_id, polygon in zip(model.face_materials, obj.data.polygons)}
                for lod in sorted(lods):
                    if lod not in parsed_lods:
                        parsed_lods[lod] = parse_model(*buffers, lod=lod)
                    lower = parsed_lods[lod]
                    self.steps.append((prop_index, lod, [(obj, lower.models[obj['sbsp_prop_model_part']], material_maps[obj])
                                                         for obj in objects]))
        set_bake_active(context.scene, True)
        try:
            self._prepare(receivers=(), target='IMAGE_TEXTURES', denoise=self.denoise)
            context.view_layer.update()
            plans = self._plan_batches() if batch else [((index,), {}) for index in range(len(self.steps))]
            self.batches = iter(plans)
            self.timings['prepare_and_store'] += perf_counter() - started
        except BaseException:
            self.close()
            raise

    def _check(self, objects=None):
        if working_space() != self.working_space:
            raise ValueError('Working color space changed during the PPL bake; cancel and rebake')
        for obj in self.objects if objects is None else objects:
            digest = self.digests[obj]
            # Temporary transport materials have the same persisted VMT parameters.
            if receiver_digest(obj, self._original_materials(obj)) != digest:
                raise ValueError(f'{obj.name}: receiver changed during the PPL bake')

    def _original_materials(self, obj):
        return [material for _, material in self.state.objects[obj]['slots']]

    def _group_spec(self, prop_index, lod, group):
        meshes = self.layouts[prop_index].meshes
        if not 0 <= group < len(meshes) or meshes[group].lod != lod:
            raise ValueError('Prop strip-group metadata does not match the PPL')
        return meshes[group]

    def _plan_batches(self):
        """Keep every body part of a prop in one atlas or on the individual path."""
        import numpy as np

        excluded = merge_exclusions(self.context)
        compatible, material_checks = {}, {}
        corner_limit = MAX_BATCH_CORNERS * (self.batch_size // 1024) ** 2
        for index, (prop_index, lod, parts) in enumerate(self.steps):
            # Replacing multiple props with their lower LODs would change
            # the geometry each receives shadows and bounce light from.
            if lod or excluded is None:
                continue
            objects = [obj for obj, _, _ in parts]
            corners = sum(len(obj.data.loops) for obj in objects)
            layouts = {tuple((layer.name, layer.active_render) for layer in obj.data.uv_layers)
                       for obj in objects}
            if (corners > corner_limit or len(layouts) != 1
                    or any(not can_merge_object(obj, excluded) or not _can_merge_transform(obj)
                           for obj in objects)):
                continue
            materials = {slot.material for obj in objects for slot in obj.material_slots}
            for material in materials - material_checks.keys():
                material_checks[material] = can_merge_transport(material, world_space=True)
            if not all(material_checks[material] for material in materials):
                continue

            rectangles = []
            for part, obj in enumerate(objects):
                for group in dict.fromkeys(obj['sbsp_ppl_face_groups']):
                    spec = self._group_spec(prop_index, lod, group)
                    rectangles.append(((index, part, group), spec.width, spec.height))
            if any(max(w, h) + 2 * self.gutter > self.batch_size for _, w, h in rectangles):
                continue
            for obj in objects:
                uv = _bake_uv_coordinates(obj.data, self._original_materials(obj))
                if np.any((uv < 0) | (uv > 1)):
                    break  # A wrapped triangle could rasterize into a neighboring rectangle.
            else:
                compatible.setdefault(layouts.pop(), []).append((index, corners, rectangles))

        batches, packed = [], set()
        for candidates in compatible.values():
            chunks, corners = [], 0
            for index, count, rectangles in candidates:
                if not chunks or corners + count > corner_limit:
                    chunks.append({})
                    corners = 0
                chunks[-1][index] = rectangles
                corners += count
            for chunk in chunks:
                _, placements = pack_rectangles((entry for rects in chunk.values() for entry in rects),
                                                self.batch_size, self.gutter)
                pages = {}
                for index, rects in chunk.items():
                    page_ids = {placements[key][0] for key, _, _ in rects}
                    if len(page_ids) == 1:
                        pages.setdefault(page_ids.pop(), []).append(index)
                for indices in pages.values():
                    regions = {key: placements[key][1] for index in indices for key, _, _ in chunk[index]}
                    if len(regions) > 1:
                        batches.append((tuple(indices), regions))
                        packed.update(indices)
        batches.extend(((index,), {}) for index in range(len(self.steps)) if index not in packed)
        return sorted(batches, key=lambda batch: batch[0][0])

    def _new_image(self, obj, group, spec, tiles):
        prop_index = obj['sbsp_prop_index']
        image = bpy.data.images.new(f'Prop {prop_index} LOD{spec.lod} group {group} bake',
                                    width=spec.width, height=spec.height, alpha=True, float_buffer=True)
        self.images.append(image)
        set_scene_linear_image(image)
        image.alpha_mode = 'CHANNEL_PACKED'
        for key in ('sbsp_import_id', 'sbsp_source_sha256', 'sbsp_source_path', 'sbsp_lighting_mode',
                    'sbsp_prop_model_checksum', 'sbsp_prop_index'):
            image[key] = obj[key]
        image['sbsp_kind'] = 'prop_lightmap_baked'
        image['sbsp_ppl_group'] = group
        image['sbsp_ppl_lod'] = spec.lod
        image['sbsp_job_id'] = self.job_id
        image['sbsp_ppl_source_digest'] = self.source_digests[prop_index]
        image['sbsp_bake_working_space'] = self.working_space
        image['sbsp_ppl_uv_wrap'] = any(tile != (0, 0) for tile in tiles)
        image['sbsp_ppl_uv_tile_count'] = len(tiles)
        return image

    def _store_image(self, obj, group, image, pixels):
        pixels, filled = fill_uncovered_luxels(pixels, *image.size)
        image.pixels.foreach_set(pixels)
        image.update()
        image['sbsp_filled_luxels'] = filled
        image.pack()
        self.staged.append((obj, group, image))

    def _new_atlas(self, cleanup, name, width, height):
        atlas = bpy.data.images.new(name, width=width, height=height, alpha=True, float_buffer=True)
        cleanup.callback(bpy.data.images.remove, atlas)
        set_scene_linear_image(atlas)
        atlas.alpha_mode = 'CHANNEL_PACKED'
        return atlas

    def _native_bake(self, objects):
        for other in self.context.selected_objects:
            other.select_set(False)
        for obj in objects:
            obj.select_set(True)
        self.context.view_layer.objects.active = objects[0]
        self.context.view_layer.update()
        bake_type, passes = lighting_bake_pass(self.denoise)
        started = perf_counter()
        try:
            result = bpy.ops.object.bake(type=bake_type, pass_filter=passes,
                                         target='IMAGE_TEXTURES', use_clear=True, margin=0,
                                         use_selected_to_active=False, uv_layer=self.uv_name)
        finally:
            self.bake_calls += 1
            self.timings['native_bake'] += perf_counter() - started
        if result != {'FINISHED'}:
            raise RuntimeError('Cycles PPL bake was cancelled')

    def step(self):
        if self.closed:
            raise RuntimeError('PPL bake is already closed')
        if self.index == len(self.steps):
            return False
        indices, regions = next(self.batches)
        started = perf_counter()
        native_before = self.timings['native_bake']
        try:
            self._check([obj for index in indices for obj, _, _ in self.steps[index][2]])
            fallback = self._bake_atlas(indices, regions) if regions else indices
            for index in fallback:
                self._bake_individual(*self.steps[index])
        finally:
            self.timings['prepare_and_store'] += perf_counter() - started - (
                self.timings['native_bake'] - native_before)
        self.index += len(indices)
        return self.index < len(self.steps)

    def _bake_atlas(self, indices, regions):
        import numpy as np

        aw, ah = _atlas_size(regions.values(), self.gutter)
        objects = [obj for index in indices for obj, _, _ in self.steps[index][2]]
        origin = np.asarray(objects[0].matrix_world.translation, np.float64)
        with ExitStack() as cleanup:
            atlas = self._new_atlas(cleanup, 'Source temporary PPL atlas', aw, ah)
            bind = self.receiver_pool.bindings(cleanup)
            slots_by_source = {}
            mesh = bpy.data.meshes.new('Source temporary PPL receiver')
            cleanup.callback(bpy.data.meshes.remove, mesh)
            VertexBakeJob._merged_mesh(objects, mesh, origin)
            mesh.materials.clear()
            uv_buffers, assignments = [], []
            for index in indices:
                for part, (obj, _, _) in enumerate(self.steps[index][2]):
                    groups, first_faces, face_groups = np.unique(obj['sbsp_ppl_face_groups'],
                                                                 return_index=True, return_inverse=True)
                    rects = np.asarray([regions[index, part, group] for group in groups], np.float32)
                    counts = np.empty(len(face_groups), np.int32)
                    obj.data.polygons.foreach_get('loop_total', counts)
                    loop_rects = rects[np.repeat(face_groups, counts)]
                    uv = _bake_uv_coordinates(obj.data, self._original_materials(obj))
                    uv_buffers.append((uv * loop_rects[:, 2:] + loop_rects[:, :2]) / np.float32((aw, ah)))
                    slots = []
                    for face in first_faces:
                        source = obj.material_slots[obj.data.polygons[int(face)].material_index].material
                        if source not in slots_by_source:
                            slots_by_source[source] = len(slots_by_source)
                            material, _ = bind(source, atlas)
                            mesh.materials.append(material)
                        slots.append(slots_by_source[source])
                    assignments.append(np.asarray(slots, np.int32)[face_groups])
            mesh.polygons.foreach_set('material_index', np.concatenate(assignments))
            layer = mesh.uv_layers.new(name=self.uv_name, do_init=False)
            layer.data.foreach_set('uv', np.concatenate(uv_buffers).ravel())
            mesh.update()
            receiver = bpy.data.objects.new(mesh.name, mesh)
            cleanup.callback(bpy.data.objects.remove, receiver, do_unlink=True)
            self.context.scene.collection.objects.link(receiver)
            receiver.location = origin
            for name in ('shadow_terminator_offset', 'shadow_terminator_geometry_offset'):
                if hasattr(receiver.cycles, name):
                    setattr(receiver.cycles, name, 0.0)
            for obj in objects:
                cleanup.callback(setattr, obj, 'hide_render', obj.hide_render)
                obj.hide_render = True
            self.atlas_calls += 1
            self._native_bake([receiver])
            pixels = np.empty((ah, aw, 4), np.float32)
            atlas.pixels.foreach_get(pixels.ravel())

        by_step = {index: [] for index in indices}
        for (index, part, group), (x, y, width, height) in regions.items():
            obj = self.steps[index][2][part][0]
            by_step[index].append((obj, group, pixels[y:y+height, x:x+width]))
        fallback = []
        for index, targets in by_step.items():
            if any(not (tile[..., 3] > 0).any() for _, _, tile in targets):
                # Rounding in a larger raster can change coverage of a very
                # thin chart. Let the original-size path decide in that case.
                fallback.append(index)
                continue
            prop_index, lod, _ = self.steps[index]
            for obj, group, tile in targets:
                spec = self._group_spec(prop_index, lod, group)
                image = self._new_image(obj, group, spec, {(0, 0)})
                self._store_image(obj, group, image, tile.ravel())
        return fallback

    def _bake_wrapped_tiles(self, objects, uv_targets, image_tiles, target_nodes):
        """Bake the contiguous UV grid once, then fold covered tiles into each PPL."""
        import numpy as np

        grids, transforms = {}, []
        for mesh, layer, coordinates, images in uv_targets:
            face_slots = np.empty(len(mesh.polygons), np.int32)
            counts = np.empty_like(face_slots)
            mesh.polygons.foreach_get('material_index', face_slots)
            mesh.polygons.foreach_get('loop_total', counts)
            loop_slots = np.repeat(face_slots, counts)
            transforms.append((mesh, layer, coordinates, images, loop_slots))
            for slot, image in enumerate(images):
                if not image_tiles[image]:
                    return None
                uv = coordinates[loop_slots == slot]
                low = tuple(math.floor(value) for value in uv.min(axis=0))
                high = tuple(math.ceil(value) for value in uv.max(axis=0))
                width, height = image.size
                # Include all corners, including degenerate UVs outside the
                # occupied tiles, so they cannot spill into another group.
                grids[image] = (low, (high[0] - low[0]) * width, (high[1] - low[1]) * height)
        if any(max(w, h) + 2 * self.gutter > self.batch_size for _, w, h in grids.values()):
            return None
        pages, placements = pack_rectangles([(index, width, height)
                                              for index, (_, width, height) in enumerate(grids.values())],
                                             self.batch_size, self.gutter)
        if len(pages) != 1:
            return None
        rectangles = {image: placements[index][1] for index, image in enumerate(grids)}
        aw, ah = _atlas_size(rectangles.values(), self.gutter)
        atlas_size = np.asarray((aw, ah), np.float32)
        with ExitStack() as cleanup:
            atlas = self._new_atlas(cleanup, 'Source temporary wrapped PPL atlas', aw, ah)
            for image, target in target_nodes.items():
                cleanup.callback(setattr, target, 'image', image)
                target.image = atlas
            for mesh, layer, coordinates, images, loop_slots in transforms:
                offsets = np.asarray([rectangles[image][:2] for image in images], np.float32)
                origins = np.asarray([grids[image][0] for image in images], np.float32)
                sizes = np.asarray([tuple(image.size) for image in images], np.float32)
                uv = ((coordinates - origins[loop_slots]) * sizes[loop_slots] + offsets[loop_slots]) / atlas_size
                layer.data.foreach_set('uv', uv.ravel())
                mesh.update()
            self.atlas_calls += 1
            self._native_bake(objects)
            pixels = np.empty((ah, aw, 4), np.float32)
            atlas.pixels.foreach_get(pixels.ravel())

        folded = {}
        for image, (x, y, _, _) in rectangles.items():
            width, height = image.size
            u0, v0 = grids[image][0]
            total = np.zeros((height, width, 3), np.float32)
            counts = np.zeros((height, width), np.uint32)
            for u, v in sorted(image_tiles[image]):
                left, bottom = x + (u - u0) * width, y + (v - v0) * height
                _accumulate_luxels(total, counts, pixels[bottom:bottom+height, left:left+width])
            if not counts.any():
                return None  # Retry the original raster if a thin chart lost coverage.
            folded[image] = _average_luxels(total, counts)
        return folded

    def _bake_individual(self, prop_index, lod, parts):
        import numpy as np

        records, temporary, uv_targets = [], [], []
        image_tiles, target_nodes, tiles = {}, {}, set()
        with ExitStack() as cleanup:
            bind = self.receiver_pool.bindings(cleanup)
            for obj, model, material_map in parts:
                if model is not None and not model.faces:
                    continue
                groups = tuple(obj['sbsp_ppl_face_groups']) if model is None else model.face_groups
                mesh = obj.data.copy() if model is None else _lower_mesh(model, obj, material_map)
                cleanup.callback(bpy.data.meshes.remove, mesh)
                proxy = obj.copy()
                cleanup.callback(bpy.data.objects.remove, proxy, do_unlink=True)
                proxy.data = mesh
                self.context.scene.collection.objects.link(proxy)
                proxy.hide_select = False
                # Preserve current world transform, including the import root.
                proxy.matrix_world = obj.matrix_world.copy()
                sources = [slot.material for slot in obj.material_slots]
                coordinates = _bake_uv_coordinates(mesh, self._original_materials(obj))
                uv_layer = mesh.uv_layers.new(name=self.uv_name, do_init=False)
                mesh.calc_loop_triangles()
                triangles = {}
                for triangle in mesh.loop_triangles:
                    triangles.setdefault(groups[triangle.polygon_index], []).append(coordinates[list(triangle.loops)])
                group_tiles = {group: ppl_uv_tiles(tris) for group, tris in triangles.items()}
                slots = [polygon.material_index for polygon in mesh.polygons]
                mesh.materials.clear()
                group_slots = {}
                slot_images = []
                for group in dict.fromkeys(groups):
                    spec = self._group_spec(prop_index, lod, group)
                    occupied = group_tiles.get(group, set())
                    image = self._new_image(obj, group, spec, occupied)
                    image_tiles[image] = occupied
                    tiles.update(occupied)
                    group_slots[group] = len(group_slots)
                    first = groups.index(group)
                    material, target_nodes[image] = bind(sources[slots[first]], image)
                    mesh.materials.append(material)
                    slot_images.append(image)
                    records.append((obj, group, image))
                uv_targets.append((mesh, uv_layer, coordinates, slot_images))
                for polygon, group in zip(mesh.polygons, groups):
                    polygon.material_index = group_slots[group]
                # A copied object's object-linked overrides must point to the new targets.
                for slot, material in zip(proxy.material_slots, mesh.materials):
                    slot.link = 'OBJECT'
                    slot.material = material
                cleanup.callback(setattr, obj, 'hide_render', obj.hide_render)
                obj.hide_render = True
                temporary.append(proxy)
            if not temporary:
                raise ValueError(f'Prop {prop_index} LOD {lod}: no bakeable geometry')
            if not tiles:
                raise ValueError(f'Prop {prop_index} LOD {lod}: no nondegenerate lightmap UV triangles')
            if self.batch and len(tiles) > 1:
                packed = self._bake_wrapped_tiles(temporary, uv_targets, image_tiles, target_nodes)
                if packed is not None:
                    for obj, group, image in records:
                        self._store_image(obj, group, image, packed[image])
                    return
            # Shift each occupied tile into 0-1 with an integer offset so seam-crossing triangles stay intact.
            accumulated = {image: (np.zeros((len(image.pixels)//4, 3), np.float32),
                                    np.zeros(len(image.pixels)//4, np.uint32))
                           for _, _, image in records} if len(tiles) > 1 else {}
            for tile in sorted(tiles):
                for mesh, layer, coordinates, _ in uv_targets:
                    layer.data.foreach_set('uv', (coordinates-np.asarray(tile, np.float32)).ravel())
                    mesh.update()
                self._native_bake(temporary)
                if accumulated:
                    for _, _, image in records:
                        if tile not in image_tiles[image]:
                            continue
                        pixels = np.empty(len(image.pixels), np.float32)
                        image.pixels.foreach_get(pixels)
                        _accumulate_luxels(*accumulated[image], pixels.reshape(-1, 4))
            for obj, group, image in records:
                if accumulated:
                    pixels = _average_luxels(*accumulated[image])
                else:
                    pixels = np.empty(len(image.pixels), np.float32)
                    image.pixels.foreach_get(pixels)
                self._store_image(obj, group, image, pixels)

    def finish(self):
        if self.closed or self.index != len(self.steps):
            raise ValueError('The PPL bake is incomplete')
        started = perf_counter()
        self._check()
        # Restore transport before building persistent material variants.
        self.state.restore()
        self.scene_restored = True
        remove_temporary_materials(self.materials)
        self.materials.clear()
        self.receiver_pool.clear()
        before_materials = set(bpy.data.materials)
        by_object = {}
        for obj, group, image in self.staged:
            by_object.setdefault(obj, {})[group] = image
        with ExitStack() as rollback:
            rollback.callback(lambda: remove_temporary_materials(set(bpy.data.materials) - before_materials))
            for obj in self.objects:
                images = by_object.get(obj, {})
                if not images:
                    raise ValueError(f'{obj.name}: no completed PPL images')
                original_mesh = obj.data
                slots = [(slot.link, slot.material) for slot in obj.material_slots]
                properties = {key: obj[key] for key in obj.keys() if key.startswith('sbsp_ppl_bake_')}
                copy = original_mesh.copy()
                rollback.callback(bpy.data.meshes.remove, copy)
                from .vertex_light_bake import _set_mesh
                rollback.callback(_set_mesh, obj, original_mesh, slots)
                _set_mesh(obj, copy, slots)
                # Pre-split by PPL group so original image deduplication cannot merge bake targets.
                groups = tuple(obj['sbsp_ppl_face_groups'])
                assignments = [(p.material_index, group) for p, group in zip(copy.polygons, groups)]
                unique = {key: i for i, key in enumerate(dict.fromkeys(assignments))}
                copy.materials.clear()
                for slot_index, _group in unique:
                    copy.materials.append(slots[slot_index][1])
                for polygon, key in zip(copy.polygons, assignments):
                    polygon.material_index = unique[key]
                for slot, (slot_index, _group) in zip(obj.material_slots, unique):
                    slot.link = 'OBJECT'
                    slot.material = slots[slot_index][1]
                assign_prop_lightmaps(obj, images, groups, baked=True)
                rollback.callback(_restore_bake_properties, obj, properties)
                _restore_bake_properties(obj, {})
                for group, image in images.items():
                    obj[IMAGE_PREFIX + str(group)] = image
                    image['sbsp_receiver_digest'] = receiver_digest(obj)
                    image['sbsp_job_state'] = 'complete'
                    image.use_fake_user = True
                obj['sbsp_ppl_bake_job'] = self.job_id
                reused = self.reused_groups.get(obj, ())
                obj['sbsp_ppl_bake_groups'] = sorted((*images, *reused))
                if reused:
                    obj[REUSED_GROUPS] = reused
                obj['sbsp_ppl_bake_parts'] = self.parts_by_prop[obj['sbsp_prop_index']]
            rollback.pop_all()
        self.images.clear()  # Published images survive close/cancellation cleanup.
        self.close()
        from ..models.prop_import import set_prop_preview
        for obj in self.objects:
            set_prop_preview(obj, 'PPL')
        self.timings['prepare_and_store'] += perf_counter() - started
        print(f'[Source BSP PPL bake] {len(self.layouts)} props, {self.bake_calls} bake calls '
              f'({self.atlas_calls} atlas); {self.timings["native_bake"]:.2f}s in Cycles, '
              f'{self.timings["prepare_and_store"]:.2f}s preparation/storage', flush=True)
        return len(self.layouts)

    def close(self):
        if self.closed:
            return
        self.closed = True
        try:
            if not self.scene_restored:
                self.state.restore()
        finally:
            remove_temporary_materials(self.materials)
            self.materials.clear()
            self.receiver_pool.clear()
            for image in self.images:
                bpy.data.images.remove(image, do_unlink=True)
            self.images.clear()
            set_bake_active(self.context.scene, False)
        if self.context.scene.sbsp_lighting_preview != self.preview_mode:
            from ..lightmaps.lightmap_preview import set_scene_lighting
            set_scene_lighting(self.context.scene)

    def result_message(self, count):
        message = f'Baked PPL lighting for {count} props'
        reused = sum(len(groups) for groups in self.reused_groups.values())
        if reused:
            message += f' and reused LOD 0 for {reused} matching lightmaps'
        if self.skipped_count:
            message += f'; skipped {self.skipped_count} selected objects'
        return message


def _restore_bake_properties(obj, properties):
    for key in list(obj.keys()):
        if key.startswith('sbsp_ppl_bake_'):
            del obj[key]
    for key, value in properties.items():
        obj[key] = value


def bake_selected_prop_lightmaps(context, *, report=None, batch=True):
    job = PropLightmapBakeJob(context, batch=batch)
    try:
        while job.step():
            pass
        count = job.finish()
        if report is not None:
            report({'INFO'}, job.result_message(count))
        return count
    finally:
        job.close()
