"""Scene transforms shared by the BSP import workflow."""
import os

import bpy

from .bsp_io import METERS_PER_HAMMER_UNIT, UNITS_SCALE


def parent_import_to_meter_root(context, import_context):
    """Scale one import without changing its objects' local transforms or meshes."""
    import_id = import_context['import_id']
    objects = [obj for obj in context.scene.objects if obj.get('sbsp_import_id') == import_id]
    imported = set(objects)
    name = os.path.splitext(os.path.basename(import_context['source_path']))[0]
    root = bpy.data.objects.new(f'Source BSP - {name}', None)
    context.scene.collection.objects.link(root)
    root.empty_display_type = 'PLAIN_AXES'
    root.empty_display_size = 64.0
    for key, value in import_context.items():
        root['sbsp_' + key] = value
    root['sbsp_kind'] = 'map_root'
    root['sbsp_meters_per_hammer_unit'] = METERS_PER_HAMMER_UNIT
    # Respect the scene's unit scale without changing its settings.
    root_scale = METERS_PER_HAMMER_UNIT / (UNITS_SCALE * context.scene.unit_settings.scale_length)

    for obj in objects:
        if obj.parent not in imported:
            obj.parent = root
            obj.matrix_parent_inverse.identity()
        if (obj.type == 'LIGHT' and obj.get('sbsp_light_engine') in {'CYCLES', 'EEVEE'}
                and obj.data.type in {'POINT', 'SPOT'}):
            # Blender uses light radius in world units, ignoring object scale.
            obj.data.shadow_soft_size *= abs(root_scale)
        if obj.type == 'LIGHT' and obj.data.node_tree:
            node = (obj.data.node_tree.nodes.get('Source Light')
                    or obj.data.node_tree.nodes.get('Source Projector'))
            socket = node.inputs.get('Source Units per Blender Unit') if node else None
            if socket:
                # Light shaders measure world-space distances, while the mesh and
                # light positions remain in the original imported coordinates.
                driver = socket.driver_add('default_value').driver
                variable = driver.variables.new()
                variable.name = 'map_scale'
                variable.type = 'TRANSFORMS'
                target = variable.targets[0]
                target.id = root
                target.transform_type = 'SCALE_X'
                target.transform_space = 'WORLD_SPACE'
                driver.expression = f'1.0 / ({UNITS_SCALE!r} * max(abs(map_scale), 1e-9))'
        if obj.type == 'LIGHT' and obj.get('sbsp_light_engine') == 'EEVEE' and obj.data.type != 'SUN':
            # Native Eevee lights use inverse-square falloff in Blender units.
            # Preserve their Source-distance calibration when the root scales.
            for name, stored, expression in (
                    ('energy', 'sbsp_eevee_unscaled_power', 'value * map_scale * map_scale'),
                    ('cutoff_distance', 'sbsp_eevee_unscaled_cutoff', 'value * abs(map_scale)')):
                if stored not in obj.data:
                    continue
                driver = obj.data.driver_add(name).driver
                value = driver.variables.new(); value.name = 'value'; value.type = 'SINGLE_PROP'
                value.targets[0].id_type = 'LIGHT'; value.targets[0].id = obj.data
                value.targets[0].data_path = f'["{stored}"]'
                scale = driver.variables.new(); scale.name = 'map_scale'; scale.type = 'TRANSFORMS'
                scale.targets[0].id = root; scale.targets[0].transform_type = 'SCALE_X'
                scale.targets[0].transform_space = 'WORLD_SPACE'
                driver.expression = expression
        if obj.type == 'LIGHT_PROBE' and obj.get('sbsp_kind') == 'reflection_probe':
            # Eevee applies object scale to the influence volume, but reads
            # capture clip distances directly in world units.
            for name in ('clip_start', 'clip_end'):
                stored = 'sbsp_probe_unscaled_' + name
                driver = obj.data.driver_add(name).driver
                value = driver.variables.new(); value.name = 'value'; value.type = 'SINGLE_PROP'
                value.targets[0].id_type = 'LIGHT_PROBE'; value.targets[0].id = obj.data
                value.targets[0].data_path = f'["{stored}"]'
                scale = driver.variables.new(); scale.name = 'map_scale'; scale.type = 'TRANSFORMS'
                scale.targets[0].id = root; scale.targets[0].transform_type = 'SCALE_X'
                scale.targets[0].transform_space = 'WORLD_SPACE'
                driver.expression = 'max(1e-6, value * abs(map_scale))'

    root.scale = (root_scale,) * 3
    return root
