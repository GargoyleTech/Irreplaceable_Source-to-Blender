"""Source sidebar controls for PPL bake, preview and export."""
from pathlib import Path

import bpy
from bpy.props import BoolProperty, FloatProperty, StringProperty
from bpy_extras.io_utils import ExportHelper

from ..baking.bake_sampling import ADAPTIVE_MIN_SAMPLES
from ..baking.prop_lightmap_bake import PropLightmapBakeJob, bake_selected_prop_lightmaps
from ..baking.prop_lightmap_export import export_selected_prop_lightmaps, selected_baked_prop_lightmaps


def _skipped_suffix(context):
    count = len(context.selected_objects) - len(selected_baked_prop_lightmaps(context))
    return f'; skipped {count} selected objects' if count else ''


class SBSP_OT_bake_prop_lightmaps(bpy.types.Operator):
    """Bake selected lightmapped props and fill every stored LOD"""
    bl_idname = 'sbsp.bake_prop_lightmaps'
    bl_label = 'Bake Selected Prop Lightmaps'
    bl_options = {'REGISTER'}
    _job = None
    _timer = None

    def execute(self, context):
        try:
            bake_selected_prop_lightmaps(context, report=self.report)
            return {'FINISHED'}
        except Exception as error:
            self.report({'ERROR'}, str(error))
            return {'CANCELLED'}

    def invoke(self, context, event):
        try:
            self._job = PropLightmapBakeJob(context)
            self._timer = context.window_manager.event_timer_add(.2, window=context.window)
            context.window_manager.progress_begin(0, len(self._job.steps))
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
            self.report({'INFO'}, 'PPL bake cancelled; previous results retained')
            return {'CANCELLED'}
        if event.type != 'TIMER':
            return {'RUNNING_MODAL'}
        try:
            pending = self._job.step()
            context.window_manager.progress_update(self._job.index)
            if not pending:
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


class SBSP_OT_preview_prop_lightmaps(bpy.types.Operator):
    bl_idname = 'sbsp.preview_prop_lightmaps'
    bl_label = 'Preview Selected PPL Bake'
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        from ..models.prop_import import set_prop_preview
        from ..lightmaps.lightmap_preview import is_bake_active
        if is_bake_active(context.scene):
            self.report({'ERROR'}, 'Wait for the active lighting bake to finish')
            return {'CANCELLED'}
        selected = selected_baked_prop_lightmaps(context)
        if not selected:
            self.report({'ERROR'}, 'Select props with a completed PPL bake')
            return {'CANCELLED'}
        for obj in selected:
            set_prop_preview(obj, 'PPL')
        self.report({'INFO'}, f'Showing baked PPL lighting on {len(selected)} prop objects{_skipped_suffix(context)}')
        return {'FINISHED'}


class SBSP_OT_export_prop_ppl(bpy.types.Operator):
    """Export loose PPL files for repacking into the source map's BSP"""
    bl_idname = 'sbsp.export_prop_ppl'
    bl_label = 'Export Selected PPL Files'
    directory: StringProperty(name='Output folder', subtype='DIR_PATH')

    def invoke(self, context, event):
        context.window_manager.fileselect_add(self)
        return {'RUNNING_MODAL'}

    def execute(self, context):
        try:
            if not self.directory:
                raise ValueError('Choose an output folder')
            output, count = export_selected_prop_lightmaps(context, self.directory)
            self.report({'INFO'}, f'Exported {count} PPL files to {output}{_skipped_suffix(context)}')
            return {'FINISHED'}
        except Exception as error:
            self.report({'ERROR'}, str(error))
            return {'CANCELLED'}


class SBSP_OT_export_prop_ppl_bsp(bpy.types.Operator, ExportHelper):
    """Replace the selected props' embedded lightmaps in a playable BSP copy"""
    bl_idname = 'sbsp.export_prop_ppl_bsp'
    bl_label = 'Export PPLs to BSP Copy'
    filename_ext = '.bsp'
    filter_glob: StringProperty(default='*.bsp', options={'HIDDEN'})

    def invoke(self, context, event):
        owner = context.active_object
        if owner is not None:
            path = Path(owner.get('sbsp_source_path', 'map.bsp'))
            self.filepath = (path.stem + '_ppl.bsp' if str(path).startswith('game:')
                             else str(path.parent / 'lm' / (path.stem + '_ppl.bsp')))
        return ExportHelper.invoke(self, context, event)

    def execute(self, context):
        try:
            output, count = export_selected_prop_lightmaps(context, self.filepath, bsp=True)
            self.report({'INFO'}, f'Exported {count} PPL files in {output}{_skipped_suffix(context)}')
            return {'FINISHED'}
        except Exception as error:
            self.report({'ERROR'}, str(error))
            return {'CANCELLED'}


class SBSP_PT_prop_lightmaps(bpy.types.Panel):
    bl_label = 'Prop Lightmaps (PPL)'
    bl_parent_id = 'SBSP_PT_lightmaps'
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_options = {'DEFAULT_CLOSED'}

    def draw(self, context):
        layout = self.layout
        scene = context.scene
        layout.operator_context = 'INVOKE_DEFAULT'
        settings = layout.column(align=True)
        settings.prop(scene, 'sbsp_ppl_bake_adaptive')
        threshold = settings.row()
        threshold.enabled = scene.sbsp_ppl_bake_adaptive and scene.sbsp_bake_samples > ADAPTIVE_MIN_SAMPLES
        threshold.prop(scene, 'sbsp_ppl_bake_noise_threshold')
        settings.prop(scene, 'sbsp_ppl_bake_denoise')
        settings.prop(scene, 'sbsp_ppl_bake_reuse_lod0')
        layout.operator('sbsp.bake_prop_lightmaps')
        layout.operator('sbsp.preview_prop_lightmaps')
        layout.separator()
        layout.operator('sbsp.export_prop_ppl_bsp')
        layout.operator('sbsp.export_prop_ppl')


CLASSES = (SBSP_OT_bake_prop_lightmaps, SBSP_OT_preview_prop_lightmaps,
           SBSP_OT_export_prop_ppl, SBSP_OT_export_prop_ppl_bsp, SBSP_PT_prop_lightmaps)


def register():
    bpy.types.Scene.sbsp_ppl_bake_adaptive = BoolProperty(
        name='Adaptive Sampling', default=True,
        description=f'Stop sampling clean texels early when the sample limit exceeds {ADAPTIVE_MIN_SAMPLES}')
    bpy.types.Scene.sbsp_ppl_bake_noise_threshold = FloatProperty(
        name='Noise Threshold', default=0.02, min=0.001, max=1.0, soft_max=0.1, precision=3,
        description='Lower values sample noisy texels for longer, up to the Samples setting')
    bpy.types.Scene.sbsp_ppl_bake_denoise = BoolProperty(
        name='Denoise', default=False,
        description='Use Cycles denoising to clean up noise, which can soften small shadows and UV seams')
    bpy.types.Scene.sbsp_ppl_bake_reuse_lod0 = BoolProperty(
        name='Reuse Matching LOD 0 Maps', default=True,
        description='Reuse the LOD 0 bake where the source PPL stores identical images at lower detail levels')
    for cls in CLASSES:
        bpy.utils.register_class(cls)


def unregister():
    for cls in reversed(CLASSES):
        bpy.utils.unregister_class(cls)
    del bpy.types.Scene.sbsp_ppl_bake_reuse_lod0
    del bpy.types.Scene.sbsp_ppl_bake_denoise
    del bpy.types.Scene.sbsp_ppl_bake_noise_threshold
    del bpy.types.Scene.sbsp_ppl_bake_adaptive
