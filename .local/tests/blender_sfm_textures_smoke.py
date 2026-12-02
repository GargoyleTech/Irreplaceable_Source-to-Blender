"""Real loose SFM asset integration; run with Blender --background --python.

Optional -- <game tf directory> <BSP basename> <artifact directory>.
The fixture assets remain in the user's SFM installation and are never edited.
"""
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import sys
import time

import bpy

from sys import path as _sys_path
from pathlib import Path as _Path
_sys_path.insert(0, str(_Path(__file__).resolve().parent))
from _support import game_path

ROOT = Path(os.environ.get('SBSP_ADDON_ROOT', Path(__file__).resolve().parents[2] / 'addon'))
sys.path.insert(0, str(ROOT.parent))
arguments = sys.argv[sys.argv.index('--') + 1:] if '--' in sys.argv else []
game = Path(arguments[0] if arguments else game_path('SFM_TF'))
map_name = arguments[1] if len(arguments) > 1 else 'itemtest.bsp'
artifacts = Path(arguments[2]) if len(arguments) > 2 else None
spec = importlib.util.spec_from_file_location('source_bsp_sfm_test', ROOT / '__init__.py', submodule_search_locations=[str(ROOT)])
addon = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = addon
spec.loader.exec_module(addon)
addon.register()
from source_bsp_sfm_test.assets import texture_import as textures
from source_bsp_sfm_test.assets import vtf_texture as adapter
from source_bsp_sfm_test.assets import texture_data
from source_bsp_sfm_test.baking import lightmap_bake as baking
from source_bsp_sfm_test.bsp import bsp_io
from source_bsp_sfm_test.bsp import bsp_lightmap_io
from source_bsp_sfm_test.bsp import displacement_normals
from source_bsp_sfm_test.lightmaps import lightmap_export
from mathutils import Vector
import math

bpy.ops.wm.read_factory_settings(use_empty=True)
scene = bpy.context.scene
foreign_mesh = bpy.data.meshes.new('Unrelated mesh')
foreign_mesh.from_pydata([(0, 0, 0), (1, 0, 0), (0, 1, 0)], [], [(0, 1, 2)])
foreign = bpy.data.objects.new('Unrelated existing object', foreign_mesh)
scene.collection.objects.link(foreign)
foreign['vmt_name'] = 'concrete/concretefloor004'
foreign_material = bpy.data.materials.new('Unrelated material')
foreign_mesh.materials.append(foreign_material)
foreign_count = len(foreign_material.node_tree.nodes)
path = game / 'maps' / map_name
before = hashlib.sha256(path.read_bytes()).hexdigest()
result = bpy.ops.import_scene.tf2_bsp_faces_lightmaps(filepath=str(path), auto_load_textures=True, tf_materials_dir=str(game), load_static_props=False)
assert result == {'FINISHED'}, result
assert foreign.material_slots[0].material == foreign_material
assert len(foreign_material.node_tree.nodes) == foreign_count
assert not foreign_material.get('sbsp_base_image')
import_id = scene['sbsp_import_id']
objects = [obj for obj in scene.objects if obj.get('sbsp_import_id') == import_id]
imported_lights = [obj for obj in objects if obj.type == 'LIGHT' and obj.get('sbsp_light_engine') == 'CYCLES']
assert imported_lights
assert all(obj.data.node_tree.nodes.get('Source Light') for obj in imported_lights)
assert len([obj for obj in objects if obj.type == 'LIGHT' and obj.get('sbsp_light_engine') == 'EEVEE']) == len(imported_lights)
assert all(not obj.visible_shadow and obj.get('sbsp_sky_light_passthrough')
           for obj in objects if obj.type == 'MESH' and obj.get('sbsp_sky'))
displacements = [obj for obj in objects if obj.get('sbsp_is_displacement')]
if map_name == 'itemtest.bsp':
    assert len(displacements) == 20
assert all(poly.use_smooth for obj in displacements for poly in obj.data.polygons)
assert all(obj.data.has_custom_normals for obj in displacements)
assert all(not poly.use_smooth for obj in objects if not obj.get('sbsp_is_displacement')
           and obj.type == 'MESH'
           for poly in obj.data.polygons)
document = bsp_lightmap_io.read_document(path)
infos, _ = bsp_io.parse_dispinfo_and_verts(document.lump_bytes(26), b'')
by_index = {obj['sbsp_displacement_index']: obj for obj in displacements}
actual_normals = {}
raw_normals = {}
for index, obj in by_index.items():
    raw_normals[index] = displacement_normals.grid_normals([v.co[:] for v in obj.data.vertices], infos[index]['power'])
    actual_normals[index] = {loop.vertex_index: normal.vector.copy()
                             for loop, normal in zip(obj.data.loops, obj.data.corner_normals)}
angles_before, angles_after = [], []
expected_normals = displacement_normals.stitch_displacement_normals({
    index: dict(power=infos[index]['power'], positions=[v.co[:] for v in obj.data.vertices],
                edge_neighbors=infos[index]['edge_neighbors'], corner_neighbors=infos[index]['corner_neighbors'])
    for index, obj in by_index.items()}).normals
max_expected_delta = 0.0
max_storage_error = 0.0
for index, obj in by_index.items():
    for edge, neighbors in enumerate(infos[index]['edge_neighbors']):
        for neighbor in neighbors:
            if neighbor is None or neighbor['index'] not in by_index:
                continue
            other = neighbor['index']
            pairs = displacement_normals.shared_edge_vertices(infos[index]['power'], edge, infos[other]['power'], neighbor)
            if any((obj.data.vertices[a].co - by_index[other].data.vertices[b].co).length > 0.1 for a, b in pairs):
                continue
            for a, b in pairs:
                angles_before.append(Vector(raw_normals[index][a]).angle(Vector(raw_normals[other][b])))
                angles_after.append(actual_normals[index][a].angle(actual_normals[other][b]))
                max_expected_delta = max(max_expected_delta, (Vector(expected_normals[index][a])-Vector(expected_normals[other][b])).length)
                max_storage_error = max(max_storage_error,
                                        (actual_normals[index][a]-Vector(expected_normals[index][a])).length,
                                        (actual_normals[other][b]-Vector(expected_normals[other][b])).length)
if displacements:
    assert angles_after
    print('DISPLACEMENT_NORMAL_PRECISION', {'expected_delta': max_expected_delta, 'storage_error': max_storage_error,
                                          'seam_degrees': math.degrees(max(angles_after))})
    assert max_expected_delta < 1e-7, max_expected_delta
    assert max_storage_error < 0.002, max_storage_error
    assert max(angles_after) < math.radians(0.15), math.degrees(max(angles_after))
textured = [obj for obj in objects if textures.object_textures(obj)[0] is not None]
assert len(textured) > 10, len(textured)
images = list({image for obj in textured for image in (*textures.object_textures(obj),
                 *(slot.material.get('sbsp_ssbump_image') for slot in obj.material_slots if slot.material))
               if image is not None})
assert all(image.packed_file is not None for image in images)
dds_images = [image for image in images if image['sbsp_texture_encoding'] == 'DDS_ORIGINAL_MIPS']
assert len(dds_images) > 0
assets = addon.lighting.skybox_assets.MaterialAssets(document, game)
try:
    for image in dds_images:
        source_path = image['sbsp_texture_path']
        if source_path.startswith(('bsp://', 'game://')):
            reference = source_path.split('/materials/', 1)[1]
            asset = assets.find(reference, '.vtf', cache_data=False)
            assert asset and asset.source.casefold() == source_path.casefold()
            source = asset.data
        else:
            source = Path(source_path).read_bytes()
        width, height, mips = texture_data.stored_vtf_mips(source, image['sbsp_vtf_format'])
        packed = bytes(image.packed_file.data)
        assert packed == texture_data.wrap_dds(width, height, image['sbsp_vtf_format'], mips)
        assert tuple(image.size) == (width, height)
        assert image.colorspace_settings.name == ('sRGB' if image['sbsp_texture_role'] == 'base' else 'Non-Color')
finally:
    assets.close()

# The screenshot's exact pair is loaded and wired even if the chosen map lacks it.
loader = adapter.TextureLoader()
folder = game / 'materials' / 'concrete'
base = loader.load(folder / 'concretefloor004.vtf', 'base')
normal = loader.load(folder / 'concretefloor004_normal.vtf', 'normal')
assert base['sbsp_texture_encoding'] == normal['sbsp_texture_encoding'] == 'DDS_ORIGINAL_MIPS'
assert base['sbsp_vtf_mips'] == normal['sbsp_vtf_mips'] == 11
assert loader.load(folder / 'concretefloor004.vtf', 'base') == base
mat = bpy.data.materials.new('Screenshot concrete material')
mat.use_fake_user = True
textures.wire_basic_material(mat, base, normal)
assert mat.node_tree.nodes['Source basic diffuse'].inputs['Color'].is_linked
assert mat.node_tree.nodes['Source basic diffuse'].inputs['Normal'].is_linked

# Original/Baked preview must keep the texture references and the normal branch.
obj = next(obj for obj in textured if obj.get('sbsp_lightofs', -1) >= 0)
for other in bpy.context.selected_objects:
    other.select_set(False)
obj.select_set(True)
bpy.context.view_layer.objects.active = obj
expected = textures.object_textures(obj)
for mode in ('ORIGINAL', 'MATERIAL'):
    assert baking.preview(bpy.context, mode) == 1
    assert textures.object_textures(obj) == expected
    assert obj.material_slots[0].material['sbsp_use_game_lightmaps'] is (mode != 'MATERIAL')
assert hashlib.sha256(path.read_bytes()).hexdigest() == before
# The sidebar switch operates with no selection and reuses its graphs/images.
for selected in bpy.context.selected_objects:
    selected.select_set(False)
bpy.context.view_layer.objects.active = None
image_count = len(bpy.data.images)
material_count = len(bpy.data.materials)
start = time.perf_counter()
scene.sbsp_lighting_preview = 'GAME'
toggle_seconds = {'GAME': time.perf_counter()-start}
paths = {}
for source_obj in objects:
    material = source_obj.material_slots[0].material if source_obj.material_slots else None
    if material:
        kind = material.get('sbsp_game_lightmap_path', 'UNAVAILABLE')
        paths[kind] = paths.get(kind, 0) + 1
        switch = material.node_tree.nodes.get('Use lightmap preview')
        if switch:
            assert material['sbsp_use_game_lightmaps'] is True
assert paths.get('RNM', 0) + paths.get('SSBUMP', 0) > 0
assert not foreign_material.get('sbsp_preview_schema')
for mode in ('BLENDER', 'GAME', 'BLENDER'):
    start = time.perf_counter()
    scene.sbsp_lighting_preview = mode
    toggle_seconds[mode] = time.perf_counter()-start
assert len(bpy.data.images) == image_count
assert len(bpy.data.materials) == material_count
replacements, _ = lightmap_export.collect_replacements(document, import_id, 'ORIGINAL')
assert not replacements
report = {'map': map_name, 'objects': len(objects), 'textured_objects': len(textured),
          'imported_lights': len(imported_lights),
          'game_lighting_paths': paths,
          'toggle_seconds': toggle_seconds,
          'smooth_displacements': len(displacements),
          'shared_normal_samples': len(angles_after),
          'max_seam_degrees_before': math.degrees(max(angles_before, default=0)),
          'max_seam_degrees_after': math.degrees(max(angles_after, default=0)),
          'texture_images': len(images), 'dds_images': len(dds_images), 'blender': bpy.app.version_string,
          'concrete_base_format': base['sbsp_vtf_format'], 'concrete_normal_format': normal['sbsp_vtf_format']}
if artifacts:
    artifacts.mkdir(parents=True, exist_ok=True)
    # Verify that packed DDS and image ID properties survive save/reload.
    identity = base.name
    payload_hash = hashlib.sha256(base.packed_file.data).hexdigest()
    blend = artifacts / 'sfm-textures-validation.blend'
    bpy.ops.wm.save_as_mainfile(filepath=str(blend))
    bpy.ops.wm.open_mainfile(filepath=str(blend))
    reloaded = bpy.data.images[identity]
    assert hashlib.sha256(reloaded.packed_file.data).hexdigest() == payload_hash
    assert tuple(reloaded.size) == (1024, 1024)
    assert any(material.get('sbsp_base_image') == reloaded for material in bpy.data.materials)
    assert all(obj.data.has_custom_normals for obj in bpy.context.scene.objects if obj.get('sbsp_is_displacement'))
    (artifacts / 'sfm-textures-report.json').write_text(json.dumps(report, indent=2))
print('SOURCE_BSP_SFM_TEXTURES_OK', json.dumps(report))
addon.unregister()
