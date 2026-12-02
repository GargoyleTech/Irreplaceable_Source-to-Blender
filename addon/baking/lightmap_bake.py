"""Cycles brush lightmap baking with transactional results and scene restoration."""

from collections import Counter
from contextlib import ExitStack
import json
from time import perf_counter
import uuid

import bpy
from mathutils import Vector

from .bake_materials import (ReceiverTargetPool, can_merge_transport,
                             preview_material,
                             receiver_material, remove_temporary_materials)
from .bake_sampling import (DENOISE_GUTTER, lighting_bake_pass,
                            next_raster_scale, suggested_raster_scale)
from ..lightmaps.color_management import SCENE_LINEAR_ENCODING, set_scene_linear_image, working_space
from ..bsp.bsp_lightmap_io import MAX_MAP_LIGHTING, brush_lightmap_remap
from .scene_state import BakeSceneState, can_merge_object, merge_exclusions
from .source_geometry import geometry_digest, read_bake_source
from ..lightmaps.lightmap_data import fill_uncovered_luxels, pixel_digest, remapped_uv_transform, source_bump_normals
from ..assets.texture_import import object_textures, wire_basic_material
from ..lightmaps.lightmap_atlas import (ATLAS_VERSION, BAKED_ATLAS_KIND, AtlasRegion, baked_images,
                            display_image, pack_rectangles, plan_bake_batches)
from ..lightmaps.lightmap_preview import original_image_index
from ..lightmaps.lightmap_preview import set_scene_lighting, is_bake_active, set_bake_active


IDENTITY = ("sbsp_source_sha256", "sbsp_import_id", "sbsp_lighting_mode", "sbsp_lightofs")
ROLES = ("base", "rnm0", "rnm1", "rnm2")


def _identity(item):
    return tuple(item.get(key) for key in IDENTITY)


def _original_image(obj, role="base", index=None, *, allow_missing=False):
    index = original_image_index() if index is None else index
    prefix = tuple(obj.get(k) for k in (
        'sbsp_import_id', 'sbsp_source_sha256', 'sbsp_lighting_mode',
        'sbsp_lightofs', 'sbsp_style_slot', 'sbsp_style_id'))
    images = index.get(prefix + (role,), ())
    if not images and allow_missing:
        return None
    if len(images) != 1:
        raise ValueError(f"{obj.name}: expected one original {role} image, found {len(images)}; reimport the BSP")
    return images[0]


def _brush_skip_reason(context, obj):
    """Return why an object cannot receive a brush bake, without changing it."""
    if obj.type != 'MESH' or obj.get('sbsp_schema') != 1:
        return 'other objects'
    if obj.get('sbsp_lightofs', -1) < 0 or obj.get('sbsp_kind') == 'occluder' or obj.get('sbsp_sky'):
        return 'unlit/occluders'
    if obj.get('sbsp_is_displacement'):
        return 'displacements'
    if obj.get('sbsp_style_count', 1) != 1 or obj.get('sbsp_style_id', 0) != 0:
        return 'light styles'
    if (getattr(obj, 'sbsp_bake_exclude', False) or obj.hide_render
            or context.view_layer.objects.get(obj.name) != obj or not obj.visible_get()):
        return 'hidden/excluded'
    if obj.modifiers:
        return 'modifiers'
    if not obj.data.vertices or not obj.data.polygons:
        return 'empty meshes'
    if obj.library or obj.data.library:
        return 'linked data'
    if obj.data.uv_layers.get('lightmap_atlas') is None:
        return 'missing UVs'
    return None


def map_brush_receivers(context):
    """Find this import's static brushes without altering the user's selection."""
    owner = context.active_object
    import_id = (owner.get('sbsp_import_id') if owner is not None else None) or context.scene.get('sbsp_import_id')
    if not import_id:
        raise ValueError('Import a BSP or choose an object from the map to bake')
    targets, skipped = [], {}
    for obj in context.scene.objects:
        if (obj.type != 'MESH' or obj.get('sbsp_schema') != 1
                or obj.get('sbsp_import_id') != import_id or 'sbsp_face_index' not in obj):
            continue
        reason = _brush_skip_reason(context, obj)
        if reason:
            skipped[reason] = skipped.get(reason, 0) + 1
        else:
            targets.append(obj)
    if not targets:
        raise ValueError('This import has no visible static brush lightmap receivers')
    return sorted(targets, key=lambda obj: obj['sbsp_face_index']), skipped


def eligible_receivers(context, directional=False, original_index=None, objects=None, *, skipped=None):
    """Filter unsupported receivers, then validate the retained bake data."""
    if context.mode != 'OBJECT':
        raise ValueError("Switch to Object Mode before baking")
    selected = list(context.selected_objects if objects is None else objects)
    if not selected:
        raise ValueError("Select imported lightmapped brush faces to bake")
    targets = []
    skipped = {} if skipped is None else skipped
    def skip(reason):
        skipped[reason] = skipped.get(reason, 0) + 1
    original_index = original_image_index() if original_index is None else original_index
    identities = set()
    imports = set()
    peers_by_identity = {}
    for peer in context.scene.objects:
        if peer.type == 'MESH' and peer.get('sbsp_schema') == 1:
            peers_by_identity.setdefault(_identity(peer), []).append(peer)
    for obj in selected:
        reason = _brush_skip_reason(context, obj)
        if reason:
            skip(reason)
            continue
        original = _original_image(obj, index=original_index, allow_missing=True)
        if original is None:
            skip('missing lightmaps')
            continue
        if not original.is_float or original.get("sbsp_units") != "rgbexp32_normalized_255":
            raise ValueError(f"{obj.name}: raw float lightmaps are required; reimport the BSP")
        if tuple(original.size) != (obj.get("sbsp_width"), obj.get("sbsp_height")):
            raise ValueError(f"{obj.name}: imported lightmap dimensions have changed")
        identity = _identity(obj)
        if identity in identities:
            raise ValueError("Selected receivers share a stored lightmap group; shared-group baking is not supported yet")
        peers = peers_by_identity.get(identity, ())
        if len(peers) != 1:
            skip('shared lightmaps')
            continue
        if directional and obj.get("sbsp_bump_lit"):
            _world_basis(obj)  # Validate the tangent frame before touching anything.
            for role in ROLES[1:]:
                _original_image(obj, role, original_index)
        identities.add(identity)
        imports.add(obj.get("sbsp_import_id"))
        targets.append((obj, original))
    if not targets:
        raise ValueError('No eligible lightmapped brush faces selected for baking')
    if len(imports) != 1:
        raise ValueError("Bake one BSP import at a time")
    return targets


def _world_basis(obj):
    if len(obj.data.polygons) != 1 or obj.data.polygons[0].use_smooth:
        raise ValueError(f"{obj.name}: directional baking requires one flat brush polygon")
    for key in ("sbsp_tex_u", "sbsp_tex_v", "sbsp_normal"):
        if key not in obj:
            raise ValueError(f"{obj.name}: missing Source tangent metadata; reimport the BSP")
    matrix = obj.matrix_world.to_3x3()
    lengths = [matrix.col[index].length for index in range(3)]
    if matrix.determinant() <= 0 or min(lengths) <= 0 or max(lengths) - min(lengths) > max(lengths) * 1e-5:
        raise ValueError(f"{obj.name}: directional baking requires positive uniform object scale")
    if any(abs(matrix.col[i].normalized().dot(matrix.col[j].normalized())) > 1e-5
           for i in range(3) for j in range(i)):
        raise ValueError(f"{obj.name}: sheared object transforms cannot define the Source frame")
    normal = Vector(obj["sbsp_normal"]).normalized()
    if normal.dot(obj.data.polygons[0].normal) < 0.999:
        raise ValueError(f"{obj.name}: mesh normal no longer matches its imported Source plane")
    basis = source_bump_normals(obj["sbsp_tex_u"], obj["sbsp_tex_v"], obj["sbsp_normal"])
    return tuple((matrix @ Vector(value)).normalized() for value in basis)


class BakeJob:
    """One bounded receiver/pass batch per step; publish only complete jobs."""

    def __init__(self, context, directional=False, scope='SELECTED', *, batch=True):
        started = perf_counter()
        if is_bake_active(context.scene):
            raise ValueError('A Source lightmap bake is already running')
        self.context = context
        self.working_space = working_space()
        self.scope = scope
        context.view_layer.update()
        if scope not in {'SELECTED', 'IMPORT'}:
            raise ValueError('Unknown brush bake scope')
        objects, self.skipped = map_brush_receivers(context) if scope == 'IMPORT' else (None, {})
        self.double_resolution = context.scene.sbsp_bake_double_resolution
        self.original_index = original_image_index()
        self.targets = eligible_receivers(context, directional, self.original_index, objects, skipped=self.skipped)
        document = None
        if self.double_resolution:
            owner = self.targets[0][0]
            if not owner.get('sbsp_source_path'):
                owner = None
            if owner is None:
                raise ValueError('Choose imported brushes with an available source BSP for the 2× bake')
            document = read_bake_source(owner)
            shared_offsets = {offset for offset, group in document.layout.items() if len(group.face_indices) > 1}
            candidates = self.targets
            self.targets = [(obj, original) for obj, original in candidates if obj['sbsp_lightofs'] not in shared_offsets]
            shared = len(candidates) - len(self.targets)
            if shared:
                self.skipped['shared lightmaps'] = self.skipped.get('shared lightmaps', 0) + shared
            if not self.targets:
                raise ValueError('This import has no eligible brushes with independent lightmap groups')
        self.remaps = {}
        self.sizes = {}
        lighting_growth = 0
        accepted = []
        for obj, original in self.targets:
            remap = None
            if document is not None:
                offset = obj['sbsp_lightofs']
                group = document.layout.get(offset)
                if (obj.get('sbsp_source_sha256') != document.source_sha256 or
                        obj.get('sbsp_lighting_mode') != document.mode or group is None or
                        (obj.get('sbsp_face_index'),) != group.face_indices or
                        tuple(original.size) != (group.width, group.height)):
                    raise ValueError(f'{obj.name}: receiver does not match the source BSP; reimport before baking at 2×')
                remap = brush_lightmap_remap(document, offset)
                if remap is not None:
                    if group.block_count == 4 and not directional:
                        self.skipped['requires four passes'] = self.skipped.get('requires four passes', 0) + 1
                        continue
                    if len(obj.data.uv_layers) >= 8 or obj.data.users > 1:
                        self.skipped['no temporary UV layer'] = self.skipped.get('no temporary UV layer', 0) + 1
                        continue
                    self.remaps[obj] = remap
                    width, height = remap.size
                    lighting_growth += (width * height * 4 - group.block_bytes) * group.block_count
            self.sizes[obj] = remap.size if remap is not None else tuple(original.size)
            accepted.append((obj, original))
        self.targets = accepted
        if not self.targets:
            raise ValueError('No selected brush faces support the requested bake settings')
        self.geometry_digests = {obj: geometry_digest(obj) for obj, _ in self.targets}
        if self.remaps and len(document.lighting) + lighting_growth > MAX_MAP_LIGHTING:
            raise ValueError('The 2× bake would exceed the Source SDK lighting data limit; bake a smaller selection')
        self.roles = ROLES if directional else ROLES[:1]
        entries = []
        for key, (obj, original) in enumerate(self.targets):
            atlas = getattr(original, 'image', None)
            original_page = atlas.get('sbsp_atlas_page') if atlas and document is None else None
            entries.append((key, *self.sizes[obj], original_page,
                            bool(obj.get('sbsp_bump_lit'))))
        self.batch_size = int(getattr(context.scene, 'sbsp_bake_batch_size', '2048'))
        plan = plan_bake_batches(entries, directional, self.batch_size, preserve_pages=False)
        self.atlas_results = batch
        self.page_layouts = {}
        page_offset = 0
        if batch:
            for page, role, keys in plan:
                if role != 'base':
                    continue
                pages, placements = pack_rectangles([(key, *self.sizes[self.targets[key][0]]) for key in keys])
                # Every pass uses the base layout, including tiles whose RNM
                # passes are absent. Directional preview can share page UVs.
                sizes = []
                for index in range(len(pages)):
                    rects = [rect for p, rect in placements.values() if p == index]
                    used_width = max(x + w + 2 for x, y, w, h in rects)
                    used_height = max(y + h + 2 for x, y, w, h in rects)
                    sizes.append(tuple(1 << (value - 1).bit_length() for value in (used_width, used_height)))
                self.page_layouts[page] = (sizes, {self.targets[key][0]: (index, rect)
                                                  for key, (index, rect) in placements.items()}, page_offset)
                page_offset += len(sizes)
        self.batches = [(page, [(self.targets[key][0], self.targets[key][1], role) for key in keys])
                        for page, role, keys in plan]
        if not batch:
            self.batches = [(page, [target]) for page, targets in self.batches for target in targets]
        self.steps = [target for _, targets in self.batches for target in targets]
        self.index = 0
        self.batch_index = 0
        self.bake_calls = 0
        self.images = []
        self.page_images = []
        self.materials = []
        self.transport = {}
        self.raster_scales = {}
        self.uv_cache = {}
        self.basis_cache = {}
        self.material_checks = {}
        self.atlas_cache = {}
        self.atlas_resources = ExitStack()
        self.receiver_pool = ReceiverTargetPool()
        self.timings = Counter()
        self.receiver_bakes = 0
        self.state = BakeSceneState(context)
        self.job_id = uuid.uuid4().hex
        self.closed = False
        self.finished = False
        self.directional = directional
        self.denoise = context.scene.sbsp_bake_denoise
        self.transport_mode = context.scene.sbsp_bake_transport
        self.preview_mode = context.scene.sbsp_lighting_preview
        set_bake_active(context.scene, True)
        try:
            self._prepare()
            self.timings['scene_prepare'] = perf_counter() - started
        except BaseException:
            self.close()
            raise

    def _prepare(self):
        scene = self.context.scene
        transport_materials = {}
        was_eevee = scene.render.engine == 'BLENDER_EEVEE'
        self.state.set(scene.render, "engine", 'CYCLES')
        if was_eevee:
            self.state.use_cycles_lights()
        self.state.set(scene.cycles, "device", scene.sbsp_bake_device)
        self.state.use_cycles_sampling(denoise=self.denoise)
        self.state.set(scene.cycles, "sample_clamp_direct", 0.0)
        self.state.set(scene.cycles, "sample_clamp_indirect", 0.0)
        self.state.set(scene.cycles, "max_bounces", scene.sbsp_bake_bounces)
        self.state.set(scene.cycles, "diffuse_bounces", scene.sbsp_bake_bounces)
        self.state.set(scene.cycles, "seed", 0)
        self.state.set(scene.cycles, "use_animated_seed", False)
        for name, value in (("use_selected_to_active", False), ("use_clear", True),
                            ("margin", 0), ("target", 'IMAGE_TEXTURES'),
                            ("view_from", 'ABOVE_SURFACE')):
            self.state.set(scene.render.bake, name, value)
        self.state.set(self.context.view_layer, "material_override", None)
        for obj in scene.objects:
            if obj.type != 'MESH':
                continue
            if obj.sbsp_bake_exclude or obj.get("sbsp_sky"):
                self.state.remember_object(obj)
                obj.hide_render = True
                continue
            if obj.get("sbsp_schema") != 1:
                continue  # User-authored occluders keep their Blender materials.
            reflectance = (tuple(obj.sbsp_bake_reflectance) if obj.sbsp_bake_use_reflectance
                           else (scene.sbsp_bake_reflectance,) * 3)
            sources = [slot.material for slot in obj.material_slots] or [None]
            materials = []
            for source in sources:
                use_surface = self.transport_mode == 'MATERIALS' and not obj.sbsp_bake_use_reflectance
                key = (source if use_surface else None, reflectance)
                material = transport_materials.get(key)
                if material is None:
                    material = self.state.bake_transport(source, reflectance, use_surface, self.materials)
                    transport_materials[key] = material
                materials.append(material)
            self.transport[obj] = materials
            self.state.materials(obj, materials)
            for attribute in ("shadow_terminator_offset", "shadow_terminator_geometry_offset"):
                if hasattr(obj.cycles, attribute):
                    self.state.set(obj.cycles, attribute, 0.0)

    @property
    def progress(self):
        return self.index / len(self.steps)

    def _result_properties(self, obj, role, page, batch_size):
        original_role = _original_image(obj, role, self.original_index)
        props = {key: original_role[key] for key in original_role.keys() if key.startswith('sbsp_')}
        props = {key: value.to_list() if hasattr(value, 'to_list') else value for key, value in props.items()}
        props.update(sbsp_kind='baked', sbsp_role=role, sbsp_job_id=self.job_id,
                     sbsp_job_state='pending', sbsp_geometry_digest=self.geometry_digests[obj],
                     sbsp_bump_lit=bool(obj.get('sbsp_bump_lit')),
                     sbsp_blender_version=bpy.app.version_string,
                     sbsp_bake_samples=self.context.scene.cycles.samples,
                     sbsp_bake_denoised=self.denoise,
                     sbsp_bake_bounces=self.context.scene.cycles.diffuse_bounces,
                     sbsp_directional_raw=self.directional, sbsp_bake_schema=2,
                     sbsp_bake_transport=self.transport_mode, sbsp_bake_page=page,
                     sbsp_bake_batch_size=batch_size,
                     sbsp_color_encoding=SCENE_LINEAR_ENCODING,
                     sbsp_bake_working_space=self.working_space,
                     sbsp_export_calibration='uncalibrated_cycles_response')
        if obj in self.remaps:
            remap = self.remaps[obj]
            props.update(sbsp_width=remap.size[0], sbsp_height=remap.size[1],
                         sbsp_luxel_scale=remap.scale, sbsp_original_size=list(original_role.size))
        return props

    def _new_image(self, obj, role, page, batch_size):
        width, height = self.sizes[obj]
        image = bpy.data.images.new(f"{obj.name} {role} baked", width=width, height=height,
                                    alpha=True, float_buffer=True, is_data=True)
        set_scene_linear_image(image)
        self.images.append(image)
        image.use_fake_user = True
        for key, value in self._result_properties(obj, role, page, batch_size).items():
            image[key] = value
        return image

    def _page_outputs(self, page, records):
        """Allocate only this pass's durable pages; buffers never leave step()."""
        import numpy as np
        sizes, placements, offset = self.page_layouts[page]
        outputs = {}
        for record in records:
            index, rect = placements[record['obj']]
            if index not in outputs:
                width, height = sizes[index]
                image = bpy.data.images.new(f'LM_Baked_{offset + index:03d}_{record["role"]}',
                                            width=width, height=height, alpha=True,
                                            float_buffer=True, is_data=True)
                set_scene_linear_image(image)
                self.page_images.append(image)
                props = dict(record['properties'], sbsp_kind=BAKED_ATLAS_KIND,
                             sbsp_atlas_version=ATLAS_VERSION, sbsp_atlas_page=offset + index,
                             sbsp_atlas_width=width, sbsp_atlas_height=height, sbsp_atlas_gutter=2,
                             sbsp_width=width, sbsp_height=height, sbsp_lightofs=-2-offset-index,
                             sbsp_face_index=-1, sbsp_flip_v=False)
                for key in ('sbsp_geometry_digest', 'sbsp_block_offset', 'sbsp_block_length', 'sbsp_pixel_digest'):
                    props.pop(key, None)
                for key, value in props.items():
                    image[key] = value
                image.use_fake_user = True
                pixels = np.zeros((height, width, 4), np.float32)
                pixels[..., 3] = 1
                outputs[index] = dict(image=image, pixels=pixels, records=[])
            record['output'], record['rect'] = outputs[index], rect
        return outputs

    def _finish_page_outputs(self, outputs, records):
        for record in records:
            record['output']['records'].append(record['atlas_record'])
        for output in outputs.values():
            image = output['image']
            image.pixels.foreach_set(output['pixels'].ravel())
            image.update()
            image['sbsp_atlas_records'] = json.dumps(output['records'], separators=(',', ':'))
            image.pack()
        readers = {}
        self.images.extend(AtlasRegion(record['output']['image'], record['atlas_record'], record['role'], readers)
                           for record in records)

    def _native_bake(self, records, uv_layer='lightmap_atlas'):
        for other in self.context.selected_objects:
            other.select_set(False)
        for record in records:
            obj, image, scale = record['obj'], record['image'], record['scale']
            size = record.get('raster_size')
            if size is None:
                width, height = self.sizes[obj]
                size = (width * scale, height * scale)
            if tuple(image.size) != size:
                image.scale(*size)
            obj.hide_select = False
            obj.select_set(True)
        self.context.view_layer.objects.active = records[0]['obj']
        self.bake_calls += 1
        self.receiver_bakes += len(records)
        bake_type, passes = lighting_bake_pass(self.denoise)
        started = perf_counter()
        try:
            result = bpy.ops.object.bake(type=bake_type, pass_filter=passes,
                                         use_clear=True, margin=0, use_selected_to_active=False,
                                         uv_layer=uv_layer)
        finally:
            self.timings['native_bake'] += perf_counter() - started
        if result != {'FINISHED'}:
            raise RuntimeError("Cycles bake was cancelled")

    def _store_pixels(self, record, pixels):
        import numpy as np
        obj, scale = record['obj'], record['scale']
        width, height = self.sizes[obj]
        if scale > 1:
            samples = np.frombuffer(pixels, np.float32).reshape(height, scale, width, scale, 4)
            mask = samples[..., 3] > 0
            counts = mask.sum(axis=(1, 3))
            colors = (samples[..., :3] * mask[..., None]).sum(axis=(1, 3))
            reduced = np.zeros((height, width, 4), np.float32)
            np.divide(colors, counts[..., None], out=reduced[..., :3], where=counts[..., None] > 0)
            reduced[..., 3] = counts > 0
            pixels = reduced.ravel()
            if not self.atlas_results:
                record['image'].scale(width, height)
        try:
            pixels, filled = fill_uncovered_luxels(pixels, width, height)
        except ValueError as error:
            raise ValueError(f"{obj.name} ({record['role']}, {width}x{height}): {error}") from error
        properties = dict(record['properties'], sbsp_filled_luxels=filled,
                          sbsp_bake_raster_scale=scale,
                          sbsp_coverage_policy='covered_subpixels_four_neighbor_dilation_v1',
                           sbsp_pixel_digest=pixel_digest(np.frombuffer(pixels, np.float32)))
        if self.atlas_results:
            x, y, _, _ = record['rect']
            tile = np.asarray(pixels, np.float32).reshape(height, width, 4)
            record['output']['pixels'][y-2:y+height+2, x-2:x+width+2] = np.pad(
                tile, ((2, 2), (2, 2), (0, 0)), mode='edge')
            record['atlas_record'] = dict(rect=record['rect'],
                metadata={key[5:]: value for key, value in properties.items()},
                slot=properties['sbsp_style_slot'], style_id=properties['sbsp_style_id'],
                roles={record['role']: dict(offset=properties.get('sbsp_block_offset'),
                                           length=properties.get('sbsp_block_length'),
                                           digest=properties['sbsp_pixel_digest'])})
        else:
            image = record['image']
            image.pixels.foreach_set(pixels)
            image.update()
            for key, value in properties.items():
                image[key] = value
            image.pack()
        self.raster_scales[obj] = scale

    def _individual_receivers(self, records, bind, scratch):
        for record in records:
            obj, role = record['obj'], record['role']
            if 'image' not in record:
                width, height = self.sizes[obj]
                image = bpy.data.images.new('Source LM temporary surface', width=width, height=height,
                                            alpha=True, float_buffer=True, is_data=True)
                scratch['images'].append(image)
                record['image'] = image
            normal = self._receiver_normal(obj, role)
            materials = [bind(transport, record['image'], normal)[0] for transport in self.transport[obj]]
            self.state.materials(obj, materials)

    def _receiver_normal(self, obj, role):
        if role == 'base':
            return None
        if obj not in self.basis_cache:
            self.basis_cache[obj] = _world_basis(obj)
        return self.basis_cache[obj][ROLES.index(role) - 1]

    def _bake_uv(self, obj, original):
        import numpy as np
        if obj in self.uv_cache:
            return self.uv_cache[obj]
        mesh = obj.data
        uv = np.empty(len(mesh.loops) * 2, np.float32)
        mesh.uv_layers['lightmap_atlas'].data.foreach_get('uv', uv)
        uv = uv.reshape(-1, 2)
        if obj in self.remaps:
            remap = self.remaps[obj]
            scale, offset = remapped_uv_transform(original.size, remap.size, remap.scale,
                                                   original.get('sbsp_flip_v', False))
            uv *= scale
            uv += offset
        self.uv_cache[obj] = uv
        return uv

    def _initial_raster_scale(self, obj, original):
        if obj not in self.raster_scales:
            uv = self._bake_uv(obj, original)
            obj.data.calc_loop_triangles()
            triangles = [uv[list(triangle.loops)] for triangle in obj.data.loop_triangles]
            self.raster_scales[obj] = suggested_raster_scale(triangles, *self.sizes[obj])
        return self.raster_scales[obj]

    def _retry_record(self, record):
        obj = record['obj']
        scale = next_raster_scale(*self.sizes[obj], record['scale'])
        if scale is None:
            raise ValueError(f"{obj.name}: no covered luxels even with higher-resolution sampling; check lightmap UVs")
        record['scale'] = scale

    def _bake_individual(self, records, scratch):
        remapped = [record for record in records if record['obj'] in self.remaps]
        ordinary = [record for record in records if record['obj'] not in self.remaps]
        if ordinary:
            self._native_bake(ordinary)
        if remapped:
            name = 'SourceBakeGrid_' + self.job_id
            for record in remapped:
                obj = record['obj']
                layer = obj.data.uv_layers.new(name=name)
                scratch['uvs'].append((obj.data, layer))
                layer.data.foreach_set('uv', self._bake_uv(obj, record['original']).ravel())
            self._native_bake(remapped, name)
            for _ in remapped:
                mesh, layer = scratch['uvs'].pop()
                mesh.uv_layers.remove(layer)

    def _mergeable_receivers(self, records):
        excluded = merge_exclusions(self.context)
        if excluded is None:
            return ()
        groups = {}
        for record in records:
            obj = record['obj']
            mesh, materials = obj.data, self.transport[obj]
            if (len(mesh.polygons) != 1 or mesh.polygons[0].use_smooth or mesh.has_custom_normals
                    or len(materials) != 1 or not can_merge_object(obj, excluded)):
                continue
            material = materials[0]
            if material not in self.material_checks:
                self.material_checks[material] = can_merge_transport(material)
            if not self.material_checks[material]:
                continue
            matrix = obj.matrix_world
            basis = matrix.to_3x3()
            axes = [axis.normalized() for axis in basis.col]
            if basis.determinant() <= 0 or any(abs(axes[i].dot(axes[j])) > 1e-5
                                              for i in range(3) for j in range(i)):
                continue
            # Keep the shared local frame and active render UV. This avoids
            # rebasing vertices or changing implicit image/normal-map inputs.
            key = (tuple(tuple(row) for row in matrix),
                   tuple((layer.name, layer.active_render) for layer in mesh.uv_layers))
            groups.setdefault(key, []).append(obj)
        return [group for group in groups.values() if len(group) > 1]

    def _merged_receiver(self, records, uv_name, normal_name, cleanup, cached_meshes):
        first = records[0][0]['obj']
        key = tuple(record['obj'] for record, _, _, _ in records)
        mesh = cached_meshes.get(key)
        if mesh is None:
            mesh = self._merged_mesh(records, uv_name, normal_name)
            cached_meshes[key] = mesh
        elif records[0][2] is not None:
            mesh.attributes[normal_name].data.foreach_set('vector',
                [value for _, _, normal, _ in records for value in normal])
            mesh.update()

        receiver = bpy.data.objects.new('Source LM temporary merged receiver', mesh)
        cleanup.callback(bpy.data.objects.remove, receiver, do_unlink=True)
        self.context.scene.collection.objects.link(receiver)
        receiver.matrix_world = first.matrix_world
        # The merged faces supply both the primary sample and later transport.
        for record, _, _, _ in records:
            obj = record['obj']
            cleanup.callback(setattr, obj, 'hide_render', obj.hide_render)
            obj.hide_render = True
        return dict(records[0][0], obj=receiver)

    def _merged_mesh(self, records, uv_name, normal_name):
        import numpy as np
        first = records[0][0]['obj']
        vertices, faces, bake_uvs, normals, material_indices = [], [], [], [], []
        uv_layers = {layer.name: [] for layer in first.data.uv_layers}
        materials = {}
        for record, bake_uv, normal, material in records:
            source = record['obj'].data
            faces.append(tuple(len(vertices) + index for index in source.polygons[0].vertices))
            vertices.extend(tuple(vertex.co) for vertex in source.vertices)
            bake_uvs.append(bake_uv.ravel())
            if normal is not None:
                normals.extend(normal)
            material_indices.append(materials.setdefault(material, len(materials)))
            for name, buffers in uv_layers.items():
                uv = np.empty(len(source.loops) * 2, np.float32)
                source.uv_layers[name].data.foreach_get('uv', uv)
                buffers.append(uv)

        mesh = bpy.data.meshes.new('Source LM temporary merged mesh')
        self.atlas_resources.callback(bpy.data.meshes.remove, mesh)
        mesh.from_pydata(vertices, [], faces)
        for name, buffers in uv_layers.items():
            layer = mesh.uv_layers.new(name=name, do_init=False)
            layer.data.foreach_set('uv', np.concatenate(buffers))
        layer = mesh.uv_layers.new(name=uv_name, do_init=False)
        layer.data.foreach_set('uv', np.concatenate(bake_uvs))
        for source_layer in first.data.uv_layers:
            if source_layer.active_render:
                mesh.uv_layers[source_layer.name].active_render = True
                break
        for material in materials:
            mesh.materials.append(material)
        mesh.polygons.foreach_set('material_index', material_indices)
        if normals:
            attribute = mesh.attributes.new(name=normal_name, type='FLOAT_VECTOR', domain='FACE')
            attribute.data.foreach_set('vector', normals)
        mesh.update()
        return mesh

    def _atlas_receivers(self, records, scratch):
        """Batch ordinary and supersampled tiles within the scratch size limit."""
        gutter = DENOISE_GUTTER if self.denoise else 2
        rectangles = [(key, *(value * record['scale'] for value in self.sizes[record['obj']]))
                      for key, record in enumerate(records)]
        pages, placements = pack_rectangles(rectangles, page_size=self.batch_size, gutter=gutter)
        groups = [[] for _ in pages]
        for key, (page, rect) in placements.items():
            groups[page].append((records[key], rect))
        fallback, retries = [], []
        for group in groups:
            used_width = max(x + w + gutter for _, (x, y, w, h) in group)
            used_height = max(y + h + gutter for _, (x, y, w, h) in group)
            aw, ah = (1 << (value - 1).bit_length() for value in (used_width, used_height))
            if len(group) < 2 or max(aw, ah) > self.batch_size:
                fallback.extend(record for record, _ in group)
                continue
            try:
                retries.extend(self._bake_atlas_page(group, aw, ah, scratch))
            finally:
                for record, _ in group:
                    self.state.materials(record['obj'], self.transport[record['obj']])
                self._clear_scratch_layers(scratch)
        return fallback, retries

    def _bake_atlas_page(self, group, aw, ah, scratch):
        """Reuse the atlas, receiver graphs and merged meshes for RNM passes."""
        import numpy as np
        uv_name = 'SourceBakeUV_' + self.job_id
        normal_name = 'SourceBakeNormal_' + self.job_id
        key = (aw, ah, group[0][0]['role'] == 'base',
               tuple((record['obj'], record['scale'], rect) for record, rect in group))
        cached = self.atlas_cache.get(key)
        if cached is None:
            cached_pixels = sum(entry['image'].size[0] * entry['image'].size[1]
                                for entry in self.atlas_cache.values())
            if cached_pixels + aw * ah > self.batch_size ** 2:
                self._clear_atlas_cache()
            atlas = bpy.data.images.new('Source LM temporary bake atlas', width=aw, height=ah,
                                        alpha=True, float_buffer=True, is_data=True)
            self.atlas_resources.callback(bpy.data.images.remove, atlas)
            cached = dict(image=atlas, materials={}, meshes={})
            self.atlas_cache[key] = cached
        atlas = cached['image']
        materials_by_source = cached['materials']
        merge_groups = self._mergeable_receivers([record for record, _ in group])
        mergeable = {obj: index for index, objects in enumerate(merge_groups) for obj in objects}
        native_records, merged_records = [], [[] for _ in merge_groups]
        for record, rect in group:
            obj, role, mesh = record['obj'], record['role'], record['obj'].data
            x, y, width, height = rect
            uv = self._bake_uv(obj, record['original']).copy()
            uv *= (width / aw, height / ah)
            uv += (x / aw, y / ah)
            normal = self._receiver_normal(obj, role)
            materials = []
            for transport in self.transport[obj]:
                material = materials_by_source.get(transport)
                if material is None:
                    material = receiver_material(transport, atlas,
                        receiver_attribute=normal_name if role != 'base' else None)
                    self.atlas_resources.callback(bpy.data.materials.remove, material)
                    materials_by_source[transport] = material
                materials.append(material)
            native_record = dict(record, image=atlas, raster_size=(aw, ah))
            if obj in mergeable:
                merged_records[mergeable[obj]].append((native_record, uv, normal, materials[0]))
                continue
            temporary_uv = mesh.uv_layers.new(name=uv_name, do_init=False)
            scratch['uvs'].append((mesh, temporary_uv))
            temporary_uv.data.foreach_set('uv', uv.ravel())
            if normal is not None:
                attribute = mesh.attributes.new(name=normal_name, type='FLOAT_VECTOR', domain='FACE')
                scratch['attributes'].append((mesh, attribute))
                attribute.data.foreach_set('vector', list(normal) * len(mesh.polygons))
            self.state.materials(obj, materials)
            native_records.append(native_record)
        with ExitStack() as cleanup:
            merged = [self._merged_receiver(items, uv_name, normal_name, cleanup, cached['meshes'])
                      for items in merged_records]
            native_records[:0] = merged
            self.context.view_layer.update()
            self._native_bake(native_records, uv_name)
        buffer = np.empty(aw * ah * 4, np.float32)
        atlas.pixels.foreach_get(buffer)
        buffer = buffer.reshape(ah, aw, 4)
        retries = []
        for record, (x, y, width, height) in group:
            tile = buffer[y:y+height, x:x+width]
            if (tile[..., 3] > 0).any():
                self._store_pixels(record, tile.ravel())
            else:
                self._retry_record(record)
                retries.append(record)
        return retries

    def _clear_atlas_cache(self):
        self.atlas_resources.close()
        self.atlas_cache.clear()

    def step(self):
        if self.closed:
            raise RuntimeError("Bake job is already closed")
        if working_space() != self.working_space:
            raise ValueError('Working color space changed during the bake; cancel and rebake')
        if self.index == len(self.steps):
            return False
        started = perf_counter()
        page, targets = self.batches[self.batch_index]
        self.context.view_layer.update()
        for obj, _, _ in targets:
            if geometry_digest(obj) != self.geometry_digests[obj]:
                raise ValueError(f'{obj.name}: receiver changed during the bake; cancel and rebake')
        records = []
        bindings = ExitStack()
        bind = self.receiver_pool.bindings(bindings)
        scratch = dict(images=[], uvs=[], attributes=[])
        native_before = self.timings['native_bake']
        succeeded = False
        try:
            for obj, original, role in targets:
                record = dict(obj=obj, original=original, role=role,
                               properties=self._result_properties(obj, role, page, len(targets)),
                               scale=self._initial_raster_scale(obj, original))
                if not self.atlas_results:
                    record['image'] = self._new_image(obj, role, page, len(targets))
                records.append(record)
            outputs = self._page_outputs(page, records) if self.atlas_results else {}
            # Edited out-of-bounds charts, shared meshes and UV-layer limits
            # retain the original-object fallback. Thin charts share atlases.
            meshes = Counter(record['obj'].data for record in records)
            import numpy as np
            shareable = {record['obj'] for record in records
                         if self.atlas_results and meshes[record['obj'].data] == 1
                         and len(record['obj'].data.uv_layers) < 8
                         and np.all((self.uv_cache[record['obj']] >= 0)
                                    & (self.uv_cache[record['obj']] <= 1))}
            pending = records
            while pending:
                retries = []
                shared = [record for record in pending if record['obj'] in shareable]
                individual = [record for record in pending if record['obj'] not in shareable]
                if shared:
                    fallback, retries = self._atlas_receivers(shared, scratch)
                    individual.extend(fallback)
                if individual:
                    self._individual_receivers(individual, bind, scratch)
                    self._bake_individual(individual, scratch)
                for record in individual:
                    image, scale = record['image'], record['scale']
                    width, height = self.sizes[record['obj']]
                    pixels = np.empty(width * height * scale * scale * 4, np.float32)
                    image.pixels.foreach_get(pixels)
                    if np.any(pixels[3::4] > 0):
                        self._store_pixels(record, pixels)
                    else:
                        self._retry_record(record)
                        retries.append(record)
                # Release per-call UVs before a retry on the same mesh.
                self._clear_scratch_layers(scratch)
                pending = retries
            if self.atlas_results:
                self._finish_page_outputs(outputs, records)
            succeeded = True
        finally:
            for obj, _, _ in targets:
                self.state.materials(obj, self.transport[obj])
            bindings.close()
            self._clear_scratch_layers(scratch)
            for image in scratch['images']:
                bpy.data.images.remove(image)
            following = self.batches[self.batch_index + 1] if self.batch_index + 1 < len(self.batches) else None
            # Only RNM passes on this batch reuse resources; release the base
            # cache and completed pages immediately to keep memory bounded.
            if (not succeeded or following is None or following[0] != page
                    or targets[0][2] == 'base'):
                self._clear_atlas_cache()
            if not succeeded or following is None or following[0] != page:
                self.receiver_pool.clear()
            self.timings['prepare_and_store'] += perf_counter() - started - (self.timings['native_bake'] - native_before)
        self.index += len(targets)
        self.batch_index += 1
        return True

    @staticmethod
    def _clear_scratch_layers(scratch):
        for mesh, layer in scratch['uvs']:
            mesh.uv_layers.remove(layer)
        for mesh, attribute in scratch['attributes']:
            mesh.attributes.remove(attribute)
        scratch['uvs'].clear()
        scratch['attributes'].clear()

    def finish(self):
        if self.index != len(self.steps):
            raise RuntimeError("Cannot publish an incomplete bake job")
        if working_space() != self.working_space:
            raise ValueError('Working color space changed during the bake; pending images cannot be published')
        self.context.view_layer.update()
        if any(geometry_digest(obj) != digest for obj, digest in self.geometry_digests.items()):
            raise ValueError('Receiver geometry changed during the bake; pending images cannot be published')
        for image in self.page_images if self.atlas_results else self.images:
            image["sbsp_job_state"] = "complete"
            image['sbsp_bake_calls'] = self.bake_calls
        self.context.scene["sbsp_job_id"] = self.job_id
        owner = self.targets[0][0]
        for key in ('sbsp_import_id', 'sbsp_source_sha256', 'sbsp_source_path', 'sbsp_lighting_mode'):
            self.context.scene[key] = owner[key]
        for key in ('sbsp_mounted_map', 'sbsp_game_directory'):
            if key in owner:
                self.context.scene[key] = owner[key]
            elif key in self.context.scene:
                del self.context.scene[key]
        self.context.scene['sbsp_job_manifest'] = json.dumps({
            'job_id': self.job_id,
            'import_id': owner['sbsp_import_id'],
            'images': [[image['sbsp_lightofs'], image['sbsp_style_slot'], image['sbsp_role']]
                       for image in self.images]}, separators=(',', ':'))
        skipped = sum(self.skipped.values())
        summary = f'{len(self.targets)} brushes, {len(self.images)} lightmaps'
        if self.atlas_results:
            summary += f' in {len(self.page_images)} atlas images'
        if self.scope == 'IMPORT' or skipped:
            summary += f'; {skipped} skipped'
        if self.double_resolution:
            summary += f'; {len(self.remaps)} increased resolution'
        self.context.scene['sbsp_bake_summary'] = summary
        self.context.scene['sbsp_bake_skipped'] = json.dumps(self.skipped, sort_keys=True)
        self.context.scene['sbsp_bake_directional'] = self.directional
        self.context.scene['sbsp_bake_calls'] = self.bake_calls
        self.context.scene['sbsp_bake_batches'] = len(self.batches)
        self.context.scene['sbsp_bake_receiver_bakes'] = self.receiver_bakes
        self.context.scene['sbsp_bake_timings'] = json.dumps(dict(self.timings), sort_keys=True)
        print(f'[Source BSP] Bake: {self.bake_calls} calls, {self.receiver_bakes} receivers; '
              f'{self.timings["native_bake"]:.2f}s native, '
              f'{self.timings["scene_prepare"] + self.timings["prepare_and_store"]:.2f}s preparation/storage',
              flush=True)
        self.finished = True
        self.close()
        return self.images

    def close(self):
        if self.closed:
            return
        self.closed = True
        try:
            self.state.restore()
        finally:
            self._clear_atlas_cache()
            self.receiver_pool.clear()
            scene = self.context.scene
            set_bake_active(scene, False)
            remove_temporary_materials(self.materials)
            if not self.finished:
                for image in self.page_images if self.atlas_results else self.images:
                    if image.name in bpy.data.images:
                        bpy.data.images.remove(image)
        if self.context.scene.sbsp_lighting_preview != self.preview_mode:
            set_scene_lighting(self.context.scene)


def run_bake(context, directional=False, scope='SELECTED', *, batch=True):
    """Return atlas tile views, or individual images with batch=False."""
    job = BakeJob(context, directional, scope, batch=batch)
    try:
        while job.step():
            pass
        return job.finish()
    finally:
        job.close()


def preview(context, mode="BAKED"):
    """Display chosen original/base result; material names never identify samples."""
    pending = []
    original_index = original_image_index()
    job_id = context.scene.get("sbsp_job_id")
    results = {}
    if mode == 'BAKED' and job_id:
        for image in baked_images(job_id=job_id):
            if image.get('sbsp_role') == 'base' and image.get('sbsp_job_state') == 'complete':
                results.setdefault(_identity(image), []).append(image)
    for obj in context.selected_objects:
        if obj.type != 'MESH' or obj.get("sbsp_schema") != 1 or obj.get("sbsp_lightofs", -1) < 0:
            continue
        if mode == 'MATERIAL':
            base, normal = object_textures(obj)
            if base is None:
                continue
            original = _original_image(obj, index=original_index, allow_missing=True)
            if original is not None:
                pending.append((obj, original))
            continue
        original = _original_image(obj, index=original_index, allow_missing=True)
        if original is None:
            continue
        image = original
        if mode == "BAKED":
            images = results.get(_identity(obj), ())
            if not images:
                continue
            if len(images) != 1:
                raise ValueError(f"{obj.name}: no unique completed base image in the current bake job")
            image = images[0]
        pending.append((obj, image))
    if not pending:
        raise ValueError("Select imported lightmapped objects to preview")
    for obj, image in pending:
        base, normal = object_textures(obj)
        ssbump = next((slot.material.get('sbsp_ssbump_image') for slot in obj.material_slots
                       if slot.material and slot.material.get('sbsp_ssbump_image')), None)
        previous = {slot.material for slot in obj.material_slots}
        camera_only = next((old.get('sbsp_camera_only_glow') for old in previous
                            if old and 'sbsp_camera_only_glow' in old), True)
        material = preview_material(display_image(image))
        material['sbsp_camera_only_glow'] = bool(camera_only)
        wire_basic_material(material, base, normal, image, mode, ssbump=ssbump)
        if not obj.data.materials:
            obj.data.materials.append(None)
        for slot in obj.material_slots:
            slot.link = 'OBJECT'
            slot.material = material
        for old in previous:
            if old and old.get("sbsp_preview") and old.users == 0:
                bpy.data.materials.remove(old)
    return len(pending)
