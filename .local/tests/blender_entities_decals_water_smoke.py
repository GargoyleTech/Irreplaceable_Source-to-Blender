"""Exercise real TF2 control points, overlays, decals and water materials."""
import importlib.util
from pathlib import Path
import sys

import bpy

from sys import path as _sys_path
from pathlib import Path as _Path
_sys_path.insert(0, str(_Path(__file__).resolve().parent))
from _support import game_path

ROOT = Path(__file__).resolve().parents[2] / 'addon'
sys.path.insert(0, str(ROOT.parent))
args = sys.argv[sys.argv.index('--') + 1:] if '--' in sys.argv else []
game = Path(args[0] if args else game_path('TF2'))
spec = importlib.util.spec_from_file_location('sbsp_entities_test', ROOT / '__init__.py',
                                             submodule_search_locations=[str(ROOT)])
addon = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = addon
spec.loader.exec_module(addon)
addon.register()
bpy.ops.wm.read_factory_settings(use_empty=True)

document = addon.bsp.bsp_lightmap_io.read_document(game / 'maps' / 'ctf_2fort.bsp')
brushes, texinfos, lighting, faces, disps, dispverts = addon.bsp.bsp_io.parse_faces_and_lightmaps(document.path, document=document)
overlays = addon.bsp.overlay_data.parse_overlays(document.lump_bytes(45))
entities = addon.lighting.light_data.entities_from_blob(document.lump_bytes(0))
targets = {face for overlay in overlays[:12] for face in overlay.faces}
displacement_faces = {disp['map_face'] for disp in disps}
terrain_overlay = next((overlay for overlay in overlays
                        if displacement_faces.intersection(overlay.faces)), None)
if terrain_overlay:
    targets.update(terrain_overlay.faces)
for entity in [item for item in entities if item.get('classname') == 'infodecal'
               and not item.get('targetname')]:
    origin = addon.bsp.overlay_import._entity_origin(entity['origin'])
    hit = addon.bsp.overlay_import._nearest_decal_face(origin, faces, 1.0)
    if hit:
        targets.add(hit[1])
    # Include nearby terrain as well: its visible surface is displaced away
    # from the planar BSP face used by the helper above.
    for face_index in displacement_faces:
        vertices = faces[face_index].get('verts', ())
        if vertices and all(min(v[axis] for v in vertices) - 64 <= origin[axis]
                            <= max(v[axis] for v in vertices) + 64 for axis in range(3)):
            targets.add(face_index)
water = next(face for face in brushes if '/water/water_2fort_' in face.get('tex_name', '').lower())
targets.add(water['index'])
selected_brushes = [face for face in brushes if face['index'] in targets]
selected_disps = [disp for disp in disps if disp['map_face'] in targets]
metadata = dict(import_id='entity-decal-fixture', source_sha256=document.source_sha256,
                source_path=document.path, lighting_mode=document.mode)
cache = {'load_lightmap_images': True}
addon.lightmaps.lightmap_import.prepare_lightmap_atlases(selected_brushes, faces, selected_disps, dispverts, texinfos,
                               lighting, cache, metadata, False)
addon.lightmaps.lightmap_import.create_face_objects_with_lightmaps(bpy.context, selected_brushes, texinfos, lighting, cache,
                                        import_context=metadata)
addon.lightmaps.lightmap_import.create_displacement_objects(bpy.context, faces, selected_disps, dispverts, texinfos, lighting, cache,
                                  import_context=metadata)
mount = addon.assets.game_mount.GameMount(game)
receiver = next(obj for obj in bpy.context.scene.objects if obj.get('sbsp_face_index') == water['index'])
summary = addon.assets.texture_import.assign_vmt_textures_to_objects(game, [receiver], document=document, mount=mount)
water_mat = receiver.material_slots[0].material
assert water_mat.get('sbsp_water_material') and water_mat.get('sbsp_vmt_shader') == 'water', summary
assert water_mat['sbsp_normal_image'].packed_file
assert water_mat.node_tree.nodes['Source water'].inputs['Transmission Weight'].default_value == 1
assert water_mat.node_tree.nodes.get('Source Sine $curr')
bpy.context.scene.render.fps = 24
bpy.context.scene.frame_set(49)
assert abs(water_mat.node_tree.nodes['Source material time'].outputs[0].default_value - 2) < 1e-5
for mode in ('GAME', 'BLENDER'):
    bpy.context.scene.sbsp_lighting_preview = mode
    assert water_mat.node_tree.nodes.get('Source water')

result = addon.bsp.overlay_import.import_overlays(bpy.context, document, faces, texinfos, metadata, game,
                                               mount=mount, load_textures=True)
assert result['overlays'] >= 12, result
assert result['decals'] >= 10, result
decal_objects = [obj for obj in bpy.context.scene.objects if obj.get('sbsp_overlay')]
assert all(obj.parent and not obj.visible_shadow for obj in decal_objects)
assert all(obj.data.uv_layers.get('material') for obj in decal_objects)
if terrain_overlay:
    assert any(obj.parent.get('sbsp_is_displacement')
               and obj.get('sbsp_overlay_id') == terrain_overlay.overlay_id for obj in decal_objects)
assert any(obj.parent.get('sbsp_is_displacement') and obj.get('sbsp_entity_class') == 'infodecal'
           for obj in decal_objects)
assert any(slot.material.get('sbsp_base_image') and slot.material['sbsp_base_image'].packed_file
           for obj in decal_objects for slot in obj.material_slots)
lit_decal = next(obj for obj in decal_objects if obj.material_slots[0].material.node_tree
                 and obj.material_slots[0].material.node_tree.nodes.get('Use lightmap preview'))
for mode in ('GAME', 'BLENDER'):
    bpy.context.scene.sbsp_lighting_preview = mode
    assert lit_decal.material_slots[0].material['sbsp_use_game_lightmaps'] == (mode == 'GAME')
print('SOURCE_BSP_TF2_DECAL_WATER_OK', result['overlays'], result['decals'], flush=True)

bpy.ops.wm.read_factory_settings(use_empty=True)
document = addon.bsp.bsp_lightmap_io.read_document(game / 'maps' / 'cp_badlands.bsp')
metadata = dict(import_id='entity-fixture', source_sha256=document.source_sha256,
                source_path=document.path, lighting_mode=document.mode)
mesh = bpy.data.meshes.new('Capture brush fixture')
mesh.from_pydata([(760, 4080, -8), (776, 4080, -8), (776, 4112, -8)], [], [(0, 1, 2)])
brush = bpy.data.objects.new('Capture brush fixture', mesh)
bpy.context.scene.collection.objects.link(brush)
brush['sbsp_schema'], brush['sbsp_model_index'], brush['sbsp_import_id'] = 1, 5, metadata['import_id']
before = brush.matrix_world.copy()
result = addon.bsp.entity_import.import_entities(bpy.context, document, metadata, game,
                                              load_models=True, load_textures=True,
                                              mount=addon.assets.game_mount.GameMount(game))
roots = [obj for obj in bpy.context.scene.objects if obj.type == 'EMPTY'
         and obj.get('sbsp_entity_class') == 'team_control_point']
assert len(roots) == 5, len(roots)
assert all(root.get('sbsp_entity_model') for root in roots)
assert all(any(child.type in {'MESH', 'ARMATURE'} for child in root.children) for root in roots), result
assert any(obj.type == 'MESH' and obj.get('sbsp_entity_class') == 'prop_dynamic'
           for obj in bpy.context.scene.objects), result
bpy.context.view_layer.update()
assert brush.parent and brush.parent.get('sbsp_entity_class') == 'trigger_capture_area'
assert brush.matrix_world == before
print('SOURCE_BSP_TF2_ENTITIES_OK', result['entities'], result['models'], flush=True)
addon.unregister()
