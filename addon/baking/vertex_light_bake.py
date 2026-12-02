"""Cycles baking of per-instance static prop vertex lighting (preview-only)."""
from collections import Counter
from contextlib import ExitStack
from bisect import bisect_left, insort
from time import perf_counter
import json
import uuid

import bpy

from .scene_state import BakeSceneState, can_merge_object, merge_exclusions
from .bake_materials import (RECEIVER_MODE, can_merge_transport, has_bake_modes,
                             receiver_material, remove_temporary_materials)
from ..lightmaps.lightmap_preview import is_bake_active, set_bake_active
from ..models.prop_lighting import BAKED_ATTRIBUTE, BAKED_KEY, LIGHTING_ATTRIBUTE, PREVIEW_LAYER_BUDGET
from ..lightmaps.color_management import working_space


MAX_BATCH_CORNERS = 65_536


def _can_merge_transform(obj):
    basis = obj.matrix_world.to_3x3()
    lengths = [axis.length for axis in basis.col]
    axes = [axis.normalized() for axis in basis.col]
    return (basis.determinant() > 0 and max(lengths) - min(lengths) <= max(lengths) * 1e-5
            and all(abs(axes[i].dot(axes[j])) <= 1e-5 for i in range(3) for j in range(i)))


def _restore_properties(obj, properties):
    for key, value in properties.items():
        if value is None:
            if key in obj:
                del obj[key]
        else:
            obj[key] = value


def _restore_colors(mesh, name, previous):
    attr = mesh.color_attributes[name]
    if previous is None:
        mesh.color_attributes.remove(attr)
    else:
        attr.data.foreach_set('color', previous)


def _set_mesh(obj, mesh, slots):
    obj.data = mesh
    for slot, (link, material) in zip(obj.material_slots, slots):
        slot.link = link
        slot.material = material


def eligible_props(context):
    """Filter to editable prop receivers without changing the user's selection."""
    if context.mode != 'OBJECT':
        raise ValueError('Switch to Object Mode before baking prop lighting')
    selected = []
    for obj in context.selected_objects:
        if obj.type != 'MESH' or obj.get('sbsp_schema') != 1 or 'sbsp_prop_index' not in obj:
            continue
        if obj.get('sbsp_sky') or getattr(obj, 'sbsp_bake_exclude', False):
            continue
        if obj.hide_render or not obj.visible_get():
            continue
        if obj.modifiers:
            continue
        if not obj.data.polygons or not obj.data.vertices:
            continue
        if obj.data.library or obj.library:
            continue
        selected.append(obj)
    if not selected:
        raise ValueError('No eligible imported props selected for vertex baking')
    return selected


class VertexBakeJob:
    """Bake bounded groups and commit instance colors only after every group succeeds."""

    def __init__(self, context):
        self.context = context
        self.working_space = working_space()
        scene = context.scene
        if is_bake_active(scene):
            raise ValueError('A Source lighting bake is already running')
        self.steps = eligible_props(context)
        self.skipped_count = len(context.selected_objects) - len(self.steps)
        self.index = 0
        self.state = BakeSceneState(context)
        self.staged = []
        self.materials = []
        self.mergeable_materials = set()
        self.job_id = uuid.uuid4().hex
        self.closed = False
        self.timings = Counter()
        self.bake_calls = 0
        self.preview_mode = getattr(scene, 'sbsp_lighting_preview', None)
        batch_size = int(getattr(scene, 'sbsp_bake_batch_size', '2048'))
        self.max_batch_corners = MAX_BATCH_CORNERS * (batch_size // 1024) ** 2
        set_bake_active(scene, True)
        started = perf_counter()
        try:
            self._prepare()
            context.view_layer.update()
            batches = self._plan_batches()
            self.batch_count = len(batches)
            self.batches = iter(batches)
            self.timings['scene_prepare'] = perf_counter() - started
        except BaseException:
            self.close()
            raise

    def _prepare(self, *, receivers=None, target='VERTEX_COLORS', denoise=False):
        context = self.context
        scene = context.scene
        state = self.state
        was_eevee = scene.render.engine == 'BLENDER_EEVEE'
        state.set(scene.render, 'engine', 'CYCLES')
        if was_eevee:
            state.use_cycles_lights()
        state.set(scene.cycles, 'device', getattr(scene, 'sbsp_bake_device', 'CPU'))
        state.use_cycles_sampling(ppl=target == 'IMAGE_TEXTURES', denoise=denoise)
        state.set(scene.cycles, 'sample_clamp_direct', 0.0)
        state.set(scene.cycles, 'sample_clamp_indirect', 0.0)
        self.bounces = getattr(scene, 'sbsp_bake_bounces', 2)
        state.set(scene.cycles, 'max_bounces', self.bounces)
        state.set(scene.cycles, 'diffuse_bounces', self.bounces)
        state.set(scene.cycles, 'seed', 0)
        state.set(scene.cycles, 'use_animated_seed', False)
        for name, value in (('target', target), ('use_selected_to_active', False),
                            ('use_clear', True), ('margin', 0)):
            state.set(scene.render.bake, name, value)
        state.set(context.view_layer, 'material_override', None)
        transport_cache, receiver_cache = {}, {}
        receivers = set(self.steps if receivers is None else receivers)
        self.transport_mode = getattr(scene, 'sbsp_bake_transport', 'MATERIALS')
        for obj in scene.objects:
            if obj.type != 'MESH':
                continue
            if getattr(obj, 'sbsp_bake_exclude', False) or obj.get('sbsp_sky'):
                state.remember_object(obj)
                obj.hide_render = True
                continue
            if obj.get('sbsp_schema') != 1:
                continue  # User geometry retains its own material.
            reflectance = (tuple(obj.sbsp_bake_reflectance)
                           if getattr(obj, 'sbsp_bake_use_reflectance', False)
                           else (getattr(scene, 'sbsp_bake_reflectance', 0.5),) * 3)
            materials = []
            for source in ([slot.material for slot in obj.material_slots] or [None]):
                use_surface = (self.transport_mode == 'MATERIALS'
                               and not getattr(obj, 'sbsp_bake_use_reflectance', False))
                key = (source if use_surface else None, reflectance)
                transport = transport_cache.get(key)
                if transport is None:
                    transport = state.bake_transport(source, reflectance, use_surface, self.materials,
                                                     mode=RECEIVER_MODE)
                    transport_cache[key] = transport
                material = transport
                if obj in receivers:
                    material = receiver_cache.get(key)
                    if material is None:
                        material = transport
                        if not has_bake_modes(transport):
                            material = receiver_material(transport)
                            self.materials.append(material)
                        receiver_cache[key] = material
                        if can_merge_transport(transport, world_space=True):
                            self.mergeable_materials.add(material)
                materials.append(material)
            state.materials(obj, materials)
            for name in ('shadow_terminator_offset', 'shadow_terminator_geometry_offset'):
                if hasattr(obj.cycles, name):
                    state.set(obj.cycles, name, 0.0)

    @property
    def progress(self):
        return self.index / len(self.steps)

    def _plan_batches(self):
        excluded = merge_exclusions(self.context) if len(self.steps) > 1 else None
        if excluded is None:
            return [(obj,) for obj in self.steps]
        groups, batches = {}, []
        for obj in self.steps:
            mesh = obj.data
            if (len(mesh.loops) > self.max_batch_corners or not can_merge_object(obj, excluded)
                    or not _can_merge_transform(obj)
                    or any(slot.material not in self.mergeable_materials for slot in obj.material_slots)):
                batches.append((obj,))
                continue
            uv_layout = tuple((layer.name, layer.active_render) for layer in mesh.uv_layers)
            groups.setdefault(uv_layout, []).append(obj)
        for group in groups.values():
            # Fill the gaps around large props instead of closing a batch as
            # soon as the next prop does not fit. Keep the same memory budget.
            packed, available = [], []
            for obj in sorted(group, key=lambda item: len(item.data.loops), reverse=True):
                count = len(obj.data.loops)
                slot = bisect_left(available, (count, -1))
                if slot == len(available):
                    index, remaining = len(packed), self.max_batch_corners
                    packed.append([])
                else:
                    remaining, index = available.pop(slot)
                packed[index].append(obj)
                insort(available, (remaining - count, index))
            batches.extend(packed)
        return batches

    @staticmethod
    def _merged_mesh(batch, mesh, origin):
        import numpy as np

        first = batch[0].data
        uv_layers = {layer.name: [] for layer in first.uv_layers}
        vertices, edges, loops, loop_edges, starts, totals = [], [], [], [], [], []
        normals, smooth, material_indices, sharp_edges = [], [], [], []
        materials, source_cache = {}, {}
        offset = loop_offset = edge_offset = 0
        for obj in batch:
            source = obj.data
            cached = source_cache.get(source)
            if cached is None:
                def read(collection, attribute, shape, dtype=np.float32):
                    values = np.empty(shape, dtype)
                    collection.foreach_get(attribute, values.ravel())
                    return values
                cached = dict(
                    positions=read(source.vertices, 'co', (len(source.vertices), 3)),
                    edges=read(source.edges, 'vertices', (len(source.edges), 2), np.int32),
                    sharp=read(source.edges, 'use_edge_sharp', len(source.edges), np.bool_),
                    loops=read(source.loops, 'vertex_index', len(source.loops), np.int32),
                    loop_edges=read(source.loops, 'edge_index', len(source.loops), np.int32),
                    starts=read(source.polygons, 'loop_start', len(source.polygons), np.int32),
                    totals=read(source.polygons, 'loop_total', len(source.polygons), np.int32),
                    smooth=read(source.polygons, 'use_smooth', len(source.polygons), np.bool_),
                    slots=read(source.polygons, 'material_index', len(source.polygons), np.int32),
                    normals=read(source.corner_normals, 'vector', (len(source.loops), 3)),
                    uvs={name: read(source.uv_layers[name].data, 'uv', len(source.loops) * 2)
                         for name in uv_layers})
                source_cache[source] = cached
            transform = np.asarray(obj.matrix_world, dtype=np.float64)
            basis = transform[:3, :3]
            vertices.append(cached['positions'] @ basis.T + (transform[:3, 3] - origin))
            edges.append(cached['edges'] + offset)
            sharp_edges.append(cached['sharp'])
            loops.append(cached['loops'] + offset)
            loop_edges.append(cached['loop_edges'] + edge_offset)
            starts.append(cached['starts'] + loop_offset)
            totals.append(cached['totals'])
            smooth.append(cached['smooth'])
            slots = [materials.setdefault(slot.material, len(materials)) for slot in obj.material_slots]
            source_slots = cached['slots']
            material_indices.append(np.asarray(slots, np.int32)[
                np.where(source_slots < len(slots), source_slots, 0)])
            rotation = basis / np.linalg.norm(basis[:, 0])
            normals.append(cached['normals'] @ rotation.T)
            for name, buffers in uv_layers.items():
                buffers.append(cached['uvs'][name])
            offset += len(source.vertices)
            loop_offset += len(source.loops)
            edge_offset += len(source.edges)

        mesh.vertices.add(offset)
        mesh.vertices.foreach_set('co', np.concatenate(vertices).astype(np.float32).ravel())
        mesh.edges.add(edge_offset)
        mesh.edges.foreach_set('vertices', np.concatenate(edges).ravel())
        mesh.edges.foreach_set('use_edge_sharp', np.concatenate(sharp_edges))
        mesh.loops.add(loop_offset)
        mesh.loops.foreach_set('vertex_index', np.concatenate(loops))
        mesh.loops.foreach_set('edge_index', np.concatenate(loop_edges))
        mesh.polygons.add(sum(len(values) for values in starts))
        mesh.polygons.foreach_set('loop_start', np.concatenate(starts))
        mesh.polygons.foreach_set('loop_total', np.concatenate(totals))
        mesh.polygons.foreach_set('use_smooth', np.concatenate(smooth))
        for material in materials:
            mesh.materials.append(material)
        mesh.polygons.foreach_set('material_index', np.concatenate(material_indices))
        mesh.update()
        for name, buffers in uv_layers.items():
            layer = mesh.uv_layers.new(name=name, do_init=False)
            layer.data.foreach_set('uv', np.concatenate(buffers))
            if first.uv_layers[name].active_render:
                layer.active_render = True
        mesh.normals_split_custom_set(np.concatenate(normals).tolist())
        mesh.update()

    def _native_bake(self, obj):
        import numpy as np

        context, mesh = self.context, obj.data
        attr = mesh.color_attributes.new(name='Source temporary vertex bake', type='FLOAT_COLOR', domain='POINT')
        mesh.color_attributes.active_color = attr
        for other in context.selected_objects:
            other.select_set(False)
        obj.hide_select = False
        obj.select_set(True)
        context.view_layer.objects.active = obj
        started = perf_counter()
        try:
            result = bpy.ops.object.bake(type='DIFFUSE', pass_filter={'DIRECT', 'INDIRECT'},
                                         use_clear=True, margin=0, use_selected_to_active=False)
        finally:
            self.timings['native_bake'] += perf_counter() - started
            self.bake_calls += 1
        if result != {'FINISHED'}:
            raise RuntimeError(f'{obj.name}: Cycles vertex lighting bake was cancelled')
        values = np.empty(len(mesh.vertices) * 4, np.float32)
        attr.data.foreach_get('color', values)
        if not np.isfinite(values).all() or np.any(values < 0):
            raise ValueError(f'{obj.name}: Cycles returned invalid vertex lighting values')
        return values

    def _bake_individual(self, obj):
        original = obj.data
        materials = [slot.material for slot in obj.material_slots]
        scratch = original.copy()
        try:
            obj.data = scratch
            self.state.materials(obj, materials)
            return self._native_bake(obj)
        finally:
            obj.data = original
            self.state.materials(obj, materials)
            bpy.data.meshes.remove(scratch)

    def _bake_merged(self, batch):
        import numpy as np

        with ExitStack() as cleanup:
            mesh = bpy.data.meshes.new('Source temporary vertex receiver')
            cleanup.callback(bpy.data.meshes.remove, mesh)
            origin = np.asarray(batch[0].matrix_world.translation, dtype=np.float64)
            self._merged_mesh(batch, mesh, origin)
            receiver = bpy.data.objects.new(mesh.name, mesh)
            cleanup.callback(bpy.data.objects.remove, receiver, do_unlink=True)
            self.context.scene.collection.objects.link(receiver)
            receiver.location = origin
            for obj in batch:
                cleanup.callback(setattr, obj, 'hide_render', obj.hide_render)
                obj.hide_render = True
            self.context.view_layer.update()
            return self._native_bake(receiver)

    def step(self):
        if self.closed:
            raise RuntimeError('Vertex lighting bake is already closed')
        if working_space() != self.working_space:
            raise ValueError('Working color space changed during the vertex bake; cancel and rebake')
        if self.index == len(self.steps):
            return False
        started = perf_counter()
        native_before = self.timings['native_bake']
        batch = next(self.batches)
        try:
            values = self._bake_individual(batch[0]) if len(batch) == 1 else self._bake_merged(batch)
        finally:
            self.timings['prepare_and_store'] += perf_counter() - started - (self.timings['native_bake'] - native_before)
        offset = 0
        for obj in batch:
            size = len(obj.data.vertices) * 4
            self.staged.append((obj, obj.data, values[offset:offset + size]))
            offset += size
        self.index += len(batch)
        return True

    def finish(self):
        if self.closed or self.index != len(self.steps):
            raise RuntimeError('Cannot publish an incomplete vertex lighting bake')
        if working_space() != self.working_space:
            raise ValueError('Working color space changed during the vertex bake; pending colors cannot be published')
        staged = self.staged
        samples = self.context.scene.cycles.samples
        self.close()
        started = perf_counter()
        self._publish(staged, samples)
        self.timings['publish'] = perf_counter() - started
        scene = self.context.scene
        scene['sbsp_prop_bake_timings'] = json.dumps(dict(self.timings), sort_keys=True)
        scene['sbsp_prop_bake_calls'] = self.bake_calls
        scene['sbsp_prop_bake_batches'] = self.batch_count
        print(f'[Source BSP prop bake] {len(staged)} props, {self.bake_calls} native calls; '
              f'{self.timings["native_bake"]:.2f}s native, '
              f'{sum(self.timings.values()) - self.timings["native_bake"]:.2f}s preparation/storage',
              flush=True)
        return len(staged)

    def result_message(self, count):
        message = f'Baked vertex lighting on {count} prop objects'
        if self.skipped_count:
            message += f'; skipped {self.skipped_count} selected objects'
        return message

    def _publish(self, staged, samples):
        import numpy as np
        from ..models.prop_import import set_prop_preview

        owners = Counter((obj.data, obj[BAKED_KEY]) for obj in bpy.data.objects
                         if obj.type == 'MESH' and obj.get(BAKED_KEY))
        properties = dict(sbsp_prop_bake_job_id=self.job_id, sbsp_prop_bake_samples=samples,
                          sbsp_prop_bake_working_space=self.working_space,
                          sbsp_prop_bake_bounces=self.bounces, sbsp_prop_bake_transport=self.transport_mode,
                          sbsp_prop_bake_encoding='linear Cycles diffuse irradiance; uncalibrated')
        published, layer_counts = [], {}
        with ExitStack() as rollback:
            for index, (obj, mesh, values) in enumerate(staged):
                if obj.data != mesh or len(mesh.vertices) * 4 != len(values):
                    raise ValueError(f'{obj.name}: mesh changed during vertex lighting bake')
                old = obj.get(BAKED_KEY, '')
                attr = mesh.color_attributes.get(old) if old.startswith(BAKED_ATTRIBUTE + '_') else None
                if (attr and owners[mesh, old] == 1 and attr.domain == 'POINT'
                        and attr.data_type == 'FLOAT_COLOR'):
                    previous = np.empty_like(values)
                    attr.data.foreach_get('color', previous)
                else:
                    if mesh not in layer_counts:
                        prefixes = (BAKED_ATTRIBUTE + '_', LIGHTING_ATTRIBUTE + '_')
                        layer_counts[mesh] = sum(a.name in (BAKED_ATTRIBUTE, LIGHTING_ATTRIBUTE)
                                                 or a.name.startswith(prefixes) for a in mesh.color_attributes)
                    if layer_counts[mesh] >= PREVIEW_LAYER_BUDGET:
                        # Older imports or manually linked duplicates can exceed
                        # the display budget reserved by the current importer.
                        slots = [(slot.link, slot.material) for slot in obj.material_slots]
                        copy = mesh.copy()
                        rollback.callback(bpy.data.meshes.remove, copy)
                        rollback.callback(_set_mesh, obj, mesh, slots)
                        _set_mesh(obj, copy, slots)
                        mesh = copy
                    else:
                        layer_counts[mesh] += 1
                    name = f'{BAKED_ATTRIBUTE}_{self.job_id[:12]}_{index}'
                    attr = mesh.color_attributes.new(name=name, type='FLOAT_COLOR', domain='POINT')
                    previous = None
                rollback.callback(_restore_colors, mesh, attr.name, previous)
                attr.data.foreach_set('color', values)
                published.append((obj, mesh, attr.name))
            for obj, _, name in published:
                properties[BAKED_KEY] = name
                rollback.callback(_restore_properties, obj, {key: obj.get(key) for key in properties})
                for key, value in properties.items():
                    obj[key] = value
            for mesh in {mesh for _, mesh, _ in published}:
                mesh.update()
            rollback.pop_all()

        for obj, _, _ in staged:
            set_prop_preview(obj, None)

    def close(self):
        if self.closed:
            return
        self.closed = True
        started = perf_counter()
        try:
            self.state.restore()
        finally:
            self.staged = []
            try:
                remove_temporary_materials(self.materials)
            finally:
                set_bake_active(self.context.scene, False)
        if getattr(self.context.scene, 'sbsp_lighting_preview', None) != self.preview_mode:
            from ..lightmaps.lightmap_preview import set_scene_lighting
            set_scene_lighting(self.context.scene)
        self.timings['restore'] += perf_counter() - started


def bake_selected_vertex_lighting(context, *, report=None):
    """Blocking API for scripts; UI can step VertexBakeJob between events."""
    job = VertexBakeJob(context)
    try:
        while job.step():
            pass
        count = job.finish()
        if report is not None:
            report({'INFO'}, job.result_message(count))
        return count
    finally:
        job.close()

