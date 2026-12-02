"""Controls and scene properties for lightmap and vertex baking."""
import bpy
from bpy.props import BoolProperty, EnumProperty, FloatProperty, FloatVectorProperty, IntProperty

from ..baking.bake_materials import has_bake_modes, install_bake_modes
from ..baking.bake_sampling import ADAPTIVE_MIN_SAMPLES
from ..baking.lightmap_bake import BakeJob, preview, run_bake
from ..lightmaps.lightmap_preview import is_bake_active, lighting_mode_updated


class SBSP_OT_bake_lightmaps(bpy.types.Operator):
    """Bake Source brushes with white first-hit receivers and scene-material bounces"""
    bl_idname = "sbsp.bake_lightmaps"
    bl_label = "Bake Source Lightmaps"
    bl_options = {'REGISTER'}

    directional: BoolProperty(name="Four passes (experimental)", default=False)
    scope: EnumProperty(items=[('SELECTED', 'Selected brushes', 'Bake the selected brush receivers'),
                               ('IMPORT', 'Map brushes', 'Bake all visible static brushes in this import; preserve displacements and unsupported styles')],
                        default='SELECTED')
    _job = None
    _timer = None

    def execute(self, context):
        try:
            run_bake(context, self.directional, self.scope)
        except Exception as error:
            self.report({'ERROR'}, str(error))
            return {'CANCELLED'}
        self.report({'INFO'}, context.scene['sbsp_bake_summary'])
        return {'FINISHED'}

    def invoke(self, context, event):
        try:
            self._job = BakeJob(context, self.directional, self.scope)
            self._timer = context.window_manager.event_timer_add(0.2, window=context.window)
            context.window_manager.progress_begin(0, len(self._job.steps))
            context.window_manager.modal_handler_add(self)
            return {'RUNNING_MODAL'}
        except Exception as error:
            if self._job:
                self._job.close()
            self.report({'ERROR'}, str(error))
            return {'CANCELLED'}

    def _cleanup(self, context):
        if self._job:
            self._job.close()
        if self._timer:
            context.window_manager.event_timer_remove(self._timer)
            self._timer = None
        context.window_manager.progress_end()

    def modal(self, context, event):
        if event.type == 'ESC':
            self._cleanup(context)
            self.report({'WARNING'}, "Bake cancelled; pending images discarded and scene restored")
            return {'CANCELLED'}
        if event.type != 'TIMER':
            return {'RUNNING_MODAL'}
        try:
            self._job.step()
            context.window_manager.progress_update(self._job.index)
            if self._job.index == len(self._job.steps):
                self._job.finish()
                self._cleanup(context)
                self.report({'INFO'}, context.scene['sbsp_bake_summary'])
                return {'FINISHED'}
        except Exception as error:
            self._cleanup(context)
            self.report({'ERROR'}, str(error))
            return {'CANCELLED'}
        return {'RUNNING_MODAL'}

    def cancel(self, context):
        self._cleanup(context)


class SBSP_OT_preview_lightmaps(bpy.types.Operator):
    """Preview original or the current completed base lightmaps"""
    bl_idname = "sbsp.preview_lightmaps"
    bl_label = "Preview Lightmaps"
    bl_options = {'REGISTER', 'UNDO'}
    mode: EnumProperty(items=[('ORIGINAL', "Original", "Original raw lightmaps"),
                              ('BAKED', "Baked", "Current completed bake job"),
                              ('MATERIAL', "Textures", "Base color and normal map under scene lighting")])

    def execute(self, context):
        try:
            count = preview(context, self.mode)
        except Exception as error:
            self.report({'ERROR'}, str(error))
            return {'CANCELLED'}
        skipped = len(context.selected_objects) - count
        suffix = f'; skipped {skipped} selected objects' if skipped else ''
        self.report({'INFO'}, f"Showing {self.mode.lower()} lightmaps on {count} objects{suffix}")
        return {'FINISHED'}


class SBSP_OT_bake_prop_vertices(bpy.types.Operator):
    """Bake Cycles lighting into selected static-prop vertex colors"""
    bl_idname = "sbsp.bake_prop_vertices"
    bl_label = "Bake Selected Prop Vertex Lighting"
    bl_options = {'REGISTER'}
    _job = None
    _timer = None
    _count = 0
    _total = 0

    def execute(self, context):
        from ..baking.vertex_light_bake import bake_selected_vertex_lighting
        try:
            bake_selected_vertex_lighting(context, report=self.report)
        except Exception as error:
            self.report({'ERROR'}, str(error))
            return {'CANCELLED'}
        return {'FINISHED'}

    def invoke(self, context, event):
        from ..baking.vertex_light_bake import VertexBakeJob
        try:
            self._job = VertexBakeJob(context)
            self._total = len(self._job.steps)
            self._count = 0
            self._timer = context.window_manager.event_timer_add(0.2, window=context.window)
            context.window_manager.progress_begin(0, self._total)
            context.window_manager.modal_handler_add(self)
            return {'RUNNING_MODAL'}
        except Exception as error:
            self._cleanup(context)
            self.report({'ERROR'}, str(error))
            return {'CANCELLED'}

    def _cleanup(self, context):
        if self._job is not None:
            self._job.close()
            self._job = None
        if self._timer is not None:
            context.window_manager.event_timer_remove(self._timer)
            self._timer = None
        context.window_manager.progress_end()

    def modal(self, context, event):
        if event.type == 'ESC':
            self._cleanup(context)
            self.report({'WARNING'}, 'Vertex bake cancelled; previous lighting preserved')
            return {'CANCELLED'}
        if event.type != 'TIMER':
            return {'RUNNING_MODAL'}
        try:
            self._job.step()
            self._count = self._job.index
            context.window_manager.progress_update(self._count)
            if self._count == self._total:
                count = self._job.finish()
                message = self._job.result_message(count)
                self._cleanup(context)
                self.report({'INFO'}, message)
                return {'FINISHED'}
        except Exception as error:
            self._cleanup(context)
            self.report({'ERROR'}, str(error))
            return {'CANCELLED'}
        return {'RUNNING_MODAL'}

    def cancel(self, context):
        self._cleanup(context)


class SBSP_OT_preview_prop_vertices(bpy.types.Operator):
    """Show the latest baked vertex-lighting attributes on selected props"""
    bl_idname = "sbsp.preview_prop_vertices"
    bl_label = "Preview Selected Prop Vertex Bake"
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        from ..models.prop_import import set_prop_preview
        from ..models.prop_lighting import BAKED_ATTRIBUTE, BAKED_KEY, prop_color_attribute
        try:
            if is_bake_active(context.scene):
                raise ValueError('Wait for the active lighting bake to finish')
            selected = []
            for obj in context.selected_objects:
                if obj.type != 'MESH' or 'sbsp_prop_index' not in obj:
                    continue
                attribute = prop_color_attribute(obj, BAKED_KEY, BAKED_ATTRIBUTE)
                if attribute is None or attribute.domain != 'POINT' or attribute.data_type != 'FLOAT_COLOR':
                    continue
                if not obj.material_slots or any(slot.material is None or not slot.material.get('sbsp_prop_material')
                                                 for slot in obj.material_slots):
                    continue
                selected.append(obj)
            if not selected:
                raise ValueError('Select imported props with baked vertex lighting')
            for obj in selected:
                set_prop_preview(obj, 'BAKED')
        except Exception as error:
            self.report({'ERROR'}, str(error))
            return {'CANCELLED'}
        skipped = len(context.selected_objects) - len(selected)
        suffix = f'; skipped {skipped} selected objects' if skipped else ''
        self.report({'INFO'}, f"Showing baked vertex lighting on {len(selected)} prop objects{suffix}")
        return {'FINISHED'}


class SBSP_OT_upgrade_bake_materials(bpy.types.Operator):
    """Add reusable bake modes to the imported materials already in this scene"""
    bl_idname = 'sbsp.upgrade_bake_materials'
    bl_label = 'Upgrade Bake Materials'
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        return context.scene is not None and not is_bake_active(context.scene)

    def execute(self, context):
        materials = {slot.material for obj in context.scene.objects
                     if obj.type == 'MESH' and obj.get('sbsp_schema') == 1
                     for slot in obj.material_slots if slot.material is not None}
        eligible = sorted((material for material in materials if not material.library and any(
            key in material for key in ('sbsp_preview_schema', 'sbsp_prop_material', 'sbsp_vmt_shader'))),
            key=lambda material: material.name)
        upgraded = 0
        wm = context.window_manager
        wm.progress_begin(0, max(1, len(eligible)))
        try:
            for index, material in enumerate(eligible, 1):
                upgraded += install_bake_modes(material)
                if index % 64 == 0 or index == len(eligible):
                    wm.progress_update(index)
        finally:
            wm.progress_end()
        ready = sum(has_bake_modes(material) for material in eligible)
        self.report({'INFO'}, f'Upgraded {upgraded} materials for baking. {ready} imported materials use bake modes.')
        return {'FINISHED'}


class SBSP_PT_lightmaps(bpy.types.Panel):
    bl_label = "Source BSP"
    bl_idname = "SBSP_PT_lightmaps"
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = "Source"

    def draw(self, context):
        layout, scene = self.layout, context.scene
        layout.prop(scene, "sbsp_materials_dir", text="Game / Materials")
        col = layout.column(align=True)
        col.operator("import_scene.tf2_bsp_faces_lightmaps", text="Import BSP", icon='IMPORT')
        col.operator("sbsp.browse_mounted_maps", text="Browse Mounted Maps", icon='FILE_FOLDER')
        layout.operator("sbsp.select_skybox_camera", text="Select 3D Skybox Camera")


class SBSP_PT_lighting_preview(bpy.types.Panel):
    bl_label = "Lighting Preview"
    bl_parent_id = "SBSP_PT_lightmaps"
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'

    def draw(self, context):
        layout, scene = self.layout, context.scene
        row = layout.row(align=True)
        row.enabled = not is_bake_active(scene)
        row.prop(scene, 'sbsp_lighting_preview', expand=True)
        if scene.sbsp_lighting_preview == 'GAME':
            layout.label(text=scene.get('sbsp_lighting_status', 'Uses original imported lightmaps'))
            if scene.get('sbsp_shadow_setup_version'):
                layout.prop(scene, 'sbsp_dynamic_shadows')
                layout.label(text='Shadows appear in Cycles final renders.', icon='INFO')
        if context.space_data.shading.type in {'SOLID', 'WIREFRAME'}:
            layout.label(text='Use Material Preview or Rendered view.', icon='INFO')


class SBSP_PT_bake_settings(bpy.types.Panel):
    bl_label = "Bake Settings"
    bl_parent_id = "SBSP_PT_lightmaps"
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_options = {'DEFAULT_CLOSED'}

    def draw(self, context):
        layout, scene = self.layout, context.scene
        layout.label(text="Uses Blender lights and World.", icon='INFO')
        layout.prop(scene, 'sbsp_bake_transport')
        layout.prop(scene, "sbsp_bake_reflectance", text=(
            'Fallback reflectance' if scene.sbsp_bake_transport == 'MATERIALS' else 'Transport reflectance'))
        layout.prop(scene, "sbsp_bake_samples")
        layout.prop(scene, 'sbsp_bake_adaptive')
        threshold = layout.row()
        threshold.enabled = scene.sbsp_bake_adaptive and scene.sbsp_bake_samples > ADAPTIVE_MIN_SAMPLES
        threshold.prop(scene, 'sbsp_bake_noise_threshold')
        layout.prop(scene, "sbsp_bake_bounces")
        layout.prop(scene, "sbsp_bake_device")
        layout.prop(scene, 'sbsp_bake_batch_size')
        layout.operator('sbsp.upgrade_bake_materials')


class SBSP_PT_bake_object(bpy.types.Panel):
    bl_label = "Active Object"
    bl_parent_id = "SBSP_PT_bake_settings"
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'

    @classmethod
    def poll(cls, context):
        obj = context.object
        return obj is not None and obj.type == 'MESH'

    def draw(self, context):
        layout, obj = self.layout, context.object
        layout.label(text=obj.name, icon='OBJECT_DATA')
        layout.prop(obj, "sbsp_bake_exclude")
        if obj.get("sbsp_schema") == 1:
            layout.prop(obj, "sbsp_bake_use_reflectance")
            if obj.sbsp_bake_use_reflectance:
                layout.prop(obj, "sbsp_bake_reflectance")


class SBSP_PT_brush_bake(bpy.types.Panel):
    bl_label = "Brush Lightmaps"
    bl_parent_id = "SBSP_PT_lightmaps"
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'

    def draw(self, context):
        layout, scene = self.layout, context.scene
        layout.operator_context = 'INVOKE_DEFAULT'
        controls = layout.column(align=True)
        controls.enabled = not is_bake_active(scene)
        controls.prop(scene, 'sbsp_bake_double_resolution')
        controls.prop(scene, 'sbsp_bake_denoise')
        op = controls.operator("sbsp.bake_lightmaps", text="Bake Selected: Base")
        op.directional = False
        op.scope = 'SELECTED'
        op = controls.operator("sbsp.bake_lightmaps", text="Bake Selected: 4 Passes")
        op.directional = True
        op.scope = 'SELECTED'
        op = controls.operator('sbsp.bake_lightmaps', text='Bake Map: 4 Passes')
        op.directional = True
        op.scope = 'IMPORT'
        if scene.get('sbsp_bake_summary'):
            layout.label(text=scene['sbsp_bake_summary'])
        layout.operator("sbsp.preview_lightmaps", text="Preview Selected Bake").mode = 'BAKED'
        layout.label(text="4-pass baking is experimental.", icon='INFO')


class SBSP_PT_prop_bake(bpy.types.Panel):
    bl_label = "Prop Vertex Lighting"
    bl_parent_id = "SBSP_PT_lightmaps"
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_options = {'DEFAULT_CLOSED'}

    def draw(self, context):
        layout = self.layout
        layout.operator_context = 'INVOKE_DEFAULT'
        layout.operator("sbsp.bake_prop_vertices", text="Bake Selected Props")
        layout.operator("sbsp.preview_prop_vertices", text="Preview Selected Bake")


class SBSP_PT_lightmap_export(bpy.types.Panel):
    bl_label = "Export"
    bl_parent_id = "SBSP_PT_lightmaps"
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_options = {'DEFAULT_CLOSED'}

    def draw(self, context):
        layout = self.layout
        layout.operator_context = 'INVOKE_DEFAULT'
        op = layout.operator("tf2.export_lightmaps_to_bsp", text="Validate / Export BSP Copy")
        op.replacement_mode = 'RAW_RNM' if context.scene.get('sbsp_bake_directional') else 'BASE'
        layout.label(text="Directional export is experimental.", icon='INFO')


CLASSES = (SBSP_OT_bake_lightmaps, SBSP_OT_preview_lightmaps, SBSP_OT_bake_prop_vertices,
           SBSP_OT_preview_prop_vertices, SBSP_OT_upgrade_bake_materials, SBSP_PT_lightmaps, SBSP_PT_lighting_preview,
           SBSP_PT_bake_settings, SBSP_PT_bake_object, SBSP_PT_brush_bake,
           SBSP_PT_prop_bake, SBSP_PT_lightmap_export)


def register():
    bpy.types.Scene.sbsp_lighting_preview = EnumProperty(
        name='Lighting', items=[('BLENDER', 'Blender-lit', 'Use Blender lights and world lighting'),
                                ('GAME', 'Game lightmaps', 'Use original game lightmaps, including directional data when available')],
        default='BLENDER', update=lighting_mode_updated)
    bpy.types.Scene.sbsp_materials_dir = bpy.props.StringProperty(name="Game / Materials Folder", subtype='DIR_PATH', default="")
    bpy.types.Scene.sbsp_bake_reflectance = FloatProperty(name="Transport reflectance", default=0.5, min=0.0, max=1.0)
    bpy.types.Scene.sbsp_bake_transport = EnumProperty(
        name='Bounce materials',
        items=[('MATERIALS', 'Surface materials', 'Use surface colors, textures and shaders after the white first hit; suppress stored-lighting previews'),
               ('NEUTRAL', 'Uniform diffuse', 'Use controlled constant reflectance for imported surfaces')],
        default='MATERIALS')
    bpy.types.Scene.sbsp_bake_samples = IntProperty(name="Samples", default=64, min=1, max=65536)
    bpy.types.Scene.sbsp_bake_adaptive = BoolProperty(
        name='Adaptive Sampling', default=False,
        description=f'Stop sampling converged brush luxels and prop vertices early above {ADAPTIVE_MIN_SAMPLES} samples')
    bpy.types.Scene.sbsp_bake_noise_threshold = FloatProperty(
        name='Noise Threshold', default=0.02, min=0.001, max=1.0, soft_max=0.1, precision=3,
        description='Lower values sample noisy brush luxels and prop vertices for longer')
    bpy.types.Scene.sbsp_bake_denoise = BoolProperty(
        name='Denoise', default=True,
        description='Use Cycles denoising for brush lightmaps, which can soften fine shadows or change small tiles')
    bpy.types.Scene.sbsp_bake_double_resolution = BoolProperty(
        name="2× lightmap resolution (experimental)", default=False,
        description="Bake up to twice the luxel density on supported brush faces for BSP copy export")
    bpy.types.Scene.sbsp_bake_bounces = IntProperty(name="Diffuse bounces", default=4, min=0, max=32)
    bpy.types.Scene.sbsp_bake_device = EnumProperty(name="Device", items=[('CPU', "CPU", "CPU baking"),
                                                                   ('GPU', "GPU", "Uses configured Cycles devices")], default='CPU')
    bpy.types.Scene.sbsp_bake_batch_size = EnumProperty(
        name='Batch size', default='2048',
        description='Larger brush and prop batches reduce bake setup calls at the cost of memory; output resolution is unchanged',
        items=[('1024', 'Small', 'Lower temporary memory use'),
               ('2048', 'Medium', 'Group more receivers to reduce bake setup time'),
               ('4096', 'Large', 'Largest batches; uses more temporary memory')])
    bpy.types.Object.sbsp_bake_exclude = BoolProperty(name="Exclude from bake", default=False)
    bpy.types.Object.sbsp_bake_use_reflectance = BoolProperty(name="Custom transport color", default=False)
    bpy.types.Object.sbsp_bake_reflectance = FloatVectorProperty(name="Diffuse reflectance", subtype='COLOR',
                                                               size=3, default=(0.5, 0.5, 0.5), min=0.0, max=1.0)
    for cls in CLASSES:
        bpy.utils.register_class(cls)


def unregister():
    for cls in reversed(CLASSES):
        bpy.utils.unregister_class(cls)
    for owner, names in ((bpy.types.Scene, ("sbsp_lighting_preview", "sbsp_materials_dir", "sbsp_bake_transport",
                                         "sbsp_bake_reflectance", "sbsp_bake_samples", "sbsp_bake_adaptive",
                                         "sbsp_bake_noise_threshold", "sbsp_bake_denoise", "sbsp_bake_double_resolution",
                                         "sbsp_bake_bounces", "sbsp_bake_device", "sbsp_bake_batch_size")),
                         (bpy.types.Object, ("sbsp_bake_exclude", "sbsp_bake_use_reflectance", "sbsp_bake_reflectance"))):
        for name in names:
            delattr(owner, name)
