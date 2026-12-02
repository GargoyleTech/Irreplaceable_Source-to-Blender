"""Render independent original and baked VertexLitGeneric previews with shared materials."""
import importlib
from pathlib import Path
import sys
import tempfile
import types

import bpy
from bpy_extras.object_utils import world_to_camera_view
from mathutils import Vector

ROOT = Path(__file__).resolve().parents[2] / 'addon'
package = types.ModuleType('source_bsp_vertex_preview_test'); package.__path__ = [str(ROOT)]
sys.modules[package.__name__] = package
vertex = importlib.import_module(package.__name__ + '.materials.vertexlit_material')
props = importlib.import_module(package.__name__ + '.models.prop_import')
bake = importlib.import_module(package.__name__ + '.baking.lightmap_bake')
bpy.ops.wm.read_factory_settings(use_empty=True)
bake_panels = importlib.import_module(package.__name__ + '.ui.bake_panels')
bake_panels.register()
scene = bpy.context.scene
material = bpy.data.materials.new('shared VertexLitGeneric')
vertex.build_vertex_material(material, parameters={'$color': '[0.5 1 1]'})
objects = []
for index in range(2):
    bpy.ops.mesh.primitive_plane_add(size=1.0, location=(index * 1.5, 0, 0))
    obj = bpy.context.object
    obj['sbsp_schema'] = 1; obj['sbsp_prop_index'] = index
    obj.data.materials.append(material)
    for name, value in (('SourcePropLighting', 0.2), ('SourcePropBakedLighting', 0.8)):
        attr = obj.data.color_attributes.new(name=name, type='FLOAT_COLOR', domain='POINT')
        attr.data.foreach_set('color', [value, value, value, 1] * len(obj.data.vertices))
    objects.append(obj)
props.set_prop_preview(objects[0], 'GAME')
for obj in bpy.context.selected_objects:
    obj.select_set(False)
objects[1].select_set(True)
bpy.context.view_layer.objects.active = objects[1]
assert bpy.ops.sbsp.preview_prop_vertices() == {'FINISHED'}
assert objects[0].material_slots[0].material != objects[1].material_slots[0].material
assert objects[0].material_slots[0].material['sbsp_use_game_lightmaps']
assert objects[1].material_slots[0].material[vertex.BAKED_PROPERTY]
# A prop with no imported VHV must stay Blender-lit in Game mode.
mesh_without_vhv = objects[0].data.copy()
for layer in list(mesh_without_vhv.color_attributes):
    mesh_without_vhv.color_attributes.remove(layer)
unlit = bpy.data.objects.new('prop without VHV', mesh_without_vhv)
scene.collection.objects.link(unlit)
unlit.location.x = 100
unlit['sbsp_schema'] = 1; unlit['sbsp_prop_index'] = 2
props.set_prop_preview(unlit, 'GAME')
assert not unlit.material_slots[0].material['sbsp_use_game_lightmaps']
# Materials created before the vertex shader update upgrade on first baked preview.
legacy_material = bpy.data.materials.new('legacy prop')
importlib.import_module(package.__name__ + '.assets.texture_import').wire_basic_material(legacy_material, None)
legacy_material['sbsp_prop_material'] = True
legacy_mesh = objects[0].data.copy()
legacy_mesh.materials.clear(); legacy_mesh.materials.append(legacy_material)
legacy = bpy.data.objects.new('legacy prop', legacy_mesh)
scene.collection.objects.link(legacy); legacy.location.x = 110
legacy['sbsp_schema'] = 1; legacy['sbsp_prop_index'] = 3
props.set_prop_preview(legacy, 'BAKED')
assert legacy.material_slots[0].material.get('sbsp_vertex_material_schema') == vertex.SCHEMA
assert legacy.material_slots[0].material[vertex.BAKED_PROPERTY]
for obj in objects:
    mat = obj.material_slots[0].material
    for curve in mat.node_tree.animation_data.drivers:
        assert curve.driver.variables[0].targets[0].id == mat

scene.render.engine = 'CYCLES'; scene.cycles.device = 'CPU'; scene.cycles.samples = 1
scene.cycles.use_denoising = False; scene.cycles.use_adaptive_sampling = False
scene.render.resolution_x = 300; scene.render.resolution_y = 120; scene.render.resolution_percentage = 100
scene.render.image_settings.file_format = 'OPEN_EXR'; scene.render.image_settings.color_depth = '32'
bpy.ops.object.camera_add(location=(0.75, 0, 5))
camera = bpy.context.object; camera.data.type = 'ORTHO'; camera.data.ortho_scale = 3
scene.camera = camera
bpy.context.view_layer.update()
with tempfile.TemporaryDirectory(dir=ROOT) as directory:
    scene.render.filepath = str(Path(directory) / 'vertices.exr')
    bpy.ops.render.render(write_still=True)
    rendered = bpy.data.images.load(scene.render.filepath, check_existing=False)
    pixels = rendered.pixels[:]; width, height = rendered.size
    for obj, lighting in zip(objects, (0.2, 0.8)):
        uv = world_to_camera_view(scene, camera, obj.location)
        offset = (int(uv.y*height)*width + int(uv.x*width))*4
        actual = pixels[offset:offset+3]
        expected = (lighting*0.5, lighting, lighting)
        assert max(abs(a-b) for a, b in zip(actual, expected)) < 1e-4, (actual, expected)
    bpy.data.images.remove(rendered)
    # Copies must keep their driver targets after save/reload.
    path = str(Path(directory) / 'vertex_preview.blend')
    bpy.ops.wm.save_as_mainfile(filepath=path)
    bpy.ops.wm.open_mainfile(filepath=path)
    restored = [obj for obj in bpy.context.scene.objects if 'sbsp_prop_index' in obj]
    assert len(restored) == 4
    for obj in restored:
        mat = obj.material_slots[0].material
        for curve in mat.node_tree.animation_data.drivers:
            assert curve.driver.variables[0].targets[0].id == mat
print('SOURCE_BSP_VERTEX_MATERIAL_PREVIEW_OK')
