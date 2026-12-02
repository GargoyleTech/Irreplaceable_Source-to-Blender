"""Add editable Source-style lights from Blender's Light menu."""

import math

import bpy
from bpy.props import EnumProperty, FloatProperty
from bpy_extras.object_utils import AddObjectHelper, add_object_align_init

from ..lighting.light_data import ProjectedLight, SourceLight
from ..lighting.light_import import create_projected_light, create_source_light


def _selected_map_scale(context):
    """Reuse the selected map's scale, or that of a manually added light."""
    obj = context.active_object
    while obj is not None:
        if obj.get('sbsp_kind') == 'map_root':
            scale = abs(obj.matrix_world.to_scale().x)
            if math.isfinite(scale) and scale > 1.0e-9:
                return scale
            break
        obj = obj.parent
    obj = context.active_object
    if obj is not None and obj.type == 'LIGHT' and obj.get('sbsp_light_source') == 'manual':
        tree = obj.data.node_tree
        node = (tree.nodes.get('Source Light') or tree.nodes.get('Source Projector')) if tree else None
        socket = node.inputs.get('Source Units per Blender Unit') if node else None
        units = socket.default_value if socket else obj.get('sbsp_units_per_blender_unit', 1.0)
        if math.isfinite(units) and units > 1.0e-9:
            return 1.0 / units
    return 1.0


class SBSP_OT_add_source_light(bpy.types.Operator, AddObjectHelper):
    """Create a Source-style light at the 3D cursor"""
    bl_idname = 'object.sbsp_add_source_light'
    bl_label = 'Add Source Light'
    bl_options = {'REGISTER', 'UNDO'}

    kind: EnumProperty(
        name='Type',
        items=(
            ('POINT', 'Point', 'Source light'),
            ('SPOT', 'Spot', 'Source light_spot'),
            ('SUN', 'Sun', 'Direct sunlight from light_environment'),
            ('PROJECTED', 'Projected', 'Source env_projectedtexture'),
        ),
        default='POINT',
    )
    units_per_blender_unit: FloatProperty(
        name='Source Units per Blender Unit',
        description='Source distance units in one Blender unit; inferred from the selected map or Source light',
        default=1.0,
        min=1.0e-9,
        soft_max=1000.0,
    )

    @classmethod
    def poll(cls, context):
        return context.scene is not None and context.scene.library is None and context.mode == 'OBJECT'

    def execute(self, context):
        if not self.properties.is_property_set('units_per_blender_unit'):
            self.units_per_blender_unit = 1.0 / _selected_map_scale(context)
        units_scale = 1.0 / self.units_per_blender_unit
        collection = context.collection

        if self.kind == 'PROJECTED':
            light = ProjectedLight(
                origin=(0.0, 0.0, 0.0), angles=(90.0, 0.0, 0.0), intensity=(1.0, 1.0, 1.0),
                fov=45.0, near=4.0, far=750.0, texture='', enabled=True, shadows=True,
                name='Source Projected Light', entity_index=-1,
            )
            # Give each new projector its own editable image node and group.
            image = bpy.data.images.new('Source Projector Texture', width=1, height=1)
            image.generated_color = (1.0, 1.0, 1.0, 1.0)
            obj = create_projected_light(light, collection, {}, image, {}, units_scale, 'CYCLES')
            obj['sbsp_light_source'] = obj.data['sbsp_light_source'] = 'manual'
        else:
            light = SourceLight(
                self.kind, name=f'Source {self.kind.title()}', source='manual',
                intensity=(1.0, 1.0, 1.0) if self.kind == 'SUN' else (10000.0,) * 3,
                constant=0.0, quadratic=1.0,
                inner_cos=math.cos(math.radians(30.0)), outer_cos=math.cos(math.radians(45.0)),
            )
            obj = create_source_light(light, collection, {}, units_scale, normalize_direction=True)

        obj['sbsp_units_per_blender_unit'] = self.units_per_blender_unit
        # Follow Blender's usual Add Object placement, selection and local-view behavior.
        obj.matrix_world = add_object_align_init(context, self)
        for selected in context.selected_objects:
            selected.select_set(False)
        obj.select_set(True)
        context.view_layer.objects.active = obj
        space = context.space_data
        if space and space.type == 'VIEW_3D' and space.local_view:
            obj.local_view_set(space, True)
        if context.scene.render.engine != 'CYCLES':
            self.report({'INFO'}, 'Source light shaders use Cycles; Eevee does not use their Source controls')
        return {'FINISHED'}


def menu_func_light_add(self, _context):
    layout = self.layout
    layout.separator()
    for kind, label, icon in (
        ('POINT', 'Source Point', 'LIGHT_POINT'),
        ('SUN', 'Source Sun', 'LIGHT_SUN'),
        ('SPOT', 'Source Spot', 'LIGHT_SPOT'),
        ('PROJECTED', 'Source Projected Light', 'LIGHT_SPOT'),
    ):
        layout.operator(SBSP_OT_add_source_light.bl_idname, text=label, icon=icon).kind = kind


def register():
    bpy.utils.register_class(SBSP_OT_add_source_light)
    bpy.types.VIEW3D_MT_light_add.append(menu_func_light_add)


def unregister():
    bpy.types.VIEW3D_MT_light_add.remove(menu_func_light_add)
    bpy.utils.unregister_class(SBSP_OT_add_source_light)
