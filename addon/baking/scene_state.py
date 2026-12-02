"""Save and restore Blender state shared by brush and prop bake jobs."""
from .bake_materials import (
    BAKE_MODE_ATTRIBUTE, TRANSPORT_MODE, diffuse_material, has_bake_modes, surface_transport_material,
)
from .bake_sampling import ADAPTIVE_MIN_SAMPLES


class BakeSceneState:
    """Only save settings we change; restore user data even after an exception."""

    def __init__(self, context):
        self.context = context
        self.settings = []
        self.objects = {}
        self.meshes = {}
        self.selection = list(context.selected_objects)
        self.active = context.view_layer.objects.active
        self.shader_mode_active = False
        self.previous_shader_mode = None

    def set(self, owner, name, value):
        previous = getattr(owner, name)
        if previous == value:
            return
        self.settings.append((owner, name, previous))
        setattr(owner, name, value)

    def use_cycles_lights(self):
        """Temporarily use each visible Eevee set's paired Cycles lights."""
        def visit(parent):
            children = list(parent.children)
            if parent.collection.get('sbsp_kind') == 'light_collection':
                variants = {child.collection.get('sbsp_light_engine'): child for child in children}
                cycles, eevee = variants.get('CYCLES'), variants.get('EEVEE')
                if cycles is not None and eevee is not None and cycles.exclude and not eevee.exclude:
                    self.set(eevee, 'exclude', True)
                    self.set(cycles, 'exclude', False)
            for child in children:
                visit(child)
        visit(self.context.view_layer.layer_collection)

    def use_cycles_sampling(self, *, ppl=False, denoise=False):
        scene = self.context.scene
        cycles = scene.cycles
        prefix = 'sbsp_ppl_bake' if ppl else 'sbsp_bake'
        self.set(cycles, 'samples', getattr(scene, 'sbsp_bake_samples', 64))
        adaptive = getattr(scene, prefix + '_adaptive', ppl) and cycles.samples > ADAPTIVE_MIN_SAMPLES
        self.set(cycles, 'use_adaptive_sampling', adaptive)
        if adaptive:
            self.set(cycles, 'adaptive_min_samples', ADAPTIVE_MIN_SAMPLES)
            self.set(cycles, 'adaptive_threshold', getattr(scene, prefix + '_noise_threshold', 0.02))
        self.set(cycles, 'use_denoising', denoise)
        if denoise:
            self.set(self.context.view_layer.cycles, 'use_denoising', True)

    def remember_object(self, obj):
        if obj in self.objects:
            return
        self.objects[obj] = {
            "slots": [(slot.link, slot.material) for slot in obj.material_slots],
            "active_material_index": obj.active_material_index,
            "hide_render": obj.hide_render,
            "hide_select": obj.hide_select,
        }
        if obj.type == 'MESH' and obj.data not in self.meshes:
            mesh = obj.data
            self.meshes[mesh] = (len(mesh.materials), mesh.uv_layers.active_index,
                                 [layer.active_render for layer in mesh.uv_layers])

    def material(self, obj, material):
        self.materials(obj, [material] * max(1, len(obj.material_slots)))

    def materials(self, obj, materials):
        self.remember_object(obj)
        if not obj.data.materials:
            obj.data.materials.append(None)
        for slot, material in zip(obj.material_slots, materials):
            slot.link = 'OBJECT'
            slot.material = material

    def bake_transport(self, source, reflectance, use_surface, temporary, *, mode=TRANSPORT_MODE):
        if use_surface and source is not None and not source.library and has_bake_modes(source):
            if not self.shader_mode_active:
                layer = self.context.view_layer
                self.previous_shader_mode = layer.get(BAKE_MODE_ATTRIBUTE)
                layer[BAKE_MODE_ATTRIBUTE] = mode
                self.shader_mode_active = True
                self.context.scene.update_tag()
            if hasattr(source.cycles, 'use_bump_map_correction'):
                self.set(source.cycles, 'use_bump_map_correction', False)
            return source
        material = (surface_transport_material(source, reflectance) if use_surface
                    else diffuse_material(reflectance))
        temporary.append(material)
        return material

    def restore(self):
        if self.shader_mode_active:
            layer = self.context.view_layer
            if self.previous_shader_mode is None:
                if BAKE_MODE_ATTRIBUTE in layer:
                    del layer[BAKE_MODE_ATTRIBUTE]
            else:
                layer[BAKE_MODE_ATTRIBUTE] = self.previous_shader_mode
            self.context.scene.update_tag()
            self.shader_mode_active = False
        for owner, name, value in reversed(self.settings):
            setattr(owner, name, value)
        for obj, state in self.objects.items():
            for slot, (link, material) in zip(obj.material_slots, state["slots"]):
                slot.link = link
                slot.material = material
            obj.active_material_index = state["active_material_index"]
            obj.hide_render = state["hide_render"]
            obj.hide_select = state["hide_select"]
        for mesh, (count, active_index, render_flags) in self.meshes.items():
            while len(mesh.materials) > count:
                mesh.materials.pop(index=len(mesh.materials) - 1)
            if mesh.uv_layers:
                mesh.uv_layers.active_index = active_index
                for layer, flag in zip(mesh.uv_layers, render_flags):
                    layer.active_render = flag
        for obj in self.context.view_layer.objects:
            obj.select_set(False)
        for obj in self.selection:
            obj.select_set(True)
        self.context.view_layer.objects.active = self.active


def merge_exclusions(context):
    """Return instanced objects, or None when the scene needs original receivers."""
    scene, space = context.scene, context.space_data
    if (scene.background_set or scene.render.use_motion_blur or scene.cycles.use_camera_cull
            or scene.cycles.use_distance_cull or (space and space.type == 'VIEW_3D' and space.local_view)):
        return None
    instanced = set()
    for obj in scene.objects:
        if obj.light_linking.receiver_collection or obj.light_linking.blocker_collection:
            return None
        if obj.instance_collection:
            instanced.update(obj.instance_collection.all_objects)
    return instanced


def can_merge_object(obj, excluded):
    if (obj.data.shape_keys or obj in excluded or obj.is_instancer or obj.particle_systems
            or obj.is_shadow_catcher or obj.is_holdout or obj.holdout_get() or obj.indirect_only_get()
            or obj.cycles.is_caustics_receiver or obj.cycles.is_caustics_caster or obj.cycles.ao_distance):
        return False
    return all((obj.visible_camera, obj.visible_diffuse, obj.visible_glossy,
                obj.visible_transmission, obj.visible_volume_scatter, obj.visible_shadow))
