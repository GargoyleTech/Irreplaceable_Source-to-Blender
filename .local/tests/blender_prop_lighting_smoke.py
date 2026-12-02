"""VHV byte import, PC shader reconstruction, rendering and legacy repair.

Run in Blender with --background --factory-startup --python-exit-code 1.
No game files are needed for these lighting checks.
"""
import importlib
from pathlib import Path
import sys
import tempfile
import types

import bpy
import numpy as np
from bpy_extras.object_utils import world_to_camera_view

ROOT = Path(__file__).resolve().parents[2] / 'addon'
package = types.ModuleType('sbsp_vhv_conversion_test'); package.__path__ = [str(ROOT)]
sys.modules[package.__name__] = package
lighting = importlib.import_module(package.__name__ + '.models.prop_lighting')
vertex = importlib.import_module(package.__name__ + '.materials.vertexlit_material')
props = importlib.import_module(package.__name__ + '.models.prop_import')
bpy.ops.wm.read_factory_settings(use_empty=True)
scene = bpy.context.scene


def read(attr, space='color'):
    values = np.empty(len(attr.data) * 4, np.float32)
    attr.data.foreach_get(space, values)
    return values.reshape(-1, 4)


def legacy(mesh):
    encoded = read(mesh.color_attributes[lighting.RAW_ATTRIBUTE], 'color_srgb')
    encoded[:, :3] **= 2.2
    mesh.color_attributes[lighting.LIGHTING_ATTRIBUTE].data.foreach_set('color', encoded.ravel())
    mesh['sbsp_prop_lighting_encoding'] = lighting.OLD_ENCODING
    del mesh['sbsp_prop_lighting_schema']


# Every source byte, including alpha, roundtrips without Blender sRGB altering it.
mesh = bpy.data.meshes.new('all VHV bytes')
mesh.from_pydata([(i, 0, 0) for i in range(256)], [], [])
source = np.array([(i, 255-i, i, (i*7) % 256) for i in range(256)], np.uint8)
lighting.add_vertex_lighting(mesh, source.tobytes())
raw = read(mesh.color_attributes[lighting.RAW_ATTRIBUTE], 'color_srgb')
np.testing.assert_array_equal(np.rint(raw * 255).astype(np.uint8), source[:, [2, 1, 0, 3]])
expected = raw.copy(); expected[:, :3] = (expected[:, :3] * 2) ** 2.2
np.testing.assert_allclose(read(mesh.color_attributes[lighting.LIGHTING_ATTRIBUTE]), expected, rtol=2e-6)
assert expected[:, :3].max() > 4.59  # No HDR clipping to [0,1].
baked = mesh.color_attributes.new(name=vertex.BAKED_ATTRIBUTE, type='FLOAT_COLOR', domain='POINT')
baked.data.foreach_set('color', [7, 6, 5, 0.4] * 256)
mesh.color_attributes.active_color = baked
baked_before = read(baked).copy()
legacy(mesh)
lighting.register()
assert mesh['sbsp_prop_lighting_schema'] == lighting.SCHEMA
np.testing.assert_allclose(read(mesh.color_attributes[lighting.LIGHTING_ATTRIBUTE]), expected, rtol=2e-6)
np.testing.assert_array_equal(read(baked), baked_before)
np.testing.assert_array_equal(read(mesh.color_attributes[lighting.RAW_ATTRIBUTE], 'color_srgb'), raw)
assert mesh.color_attributes.active_color == baked
assert lighting.upgrade_vertex_lighting_meshes() == 0  # Idempotent; no cumulative brightening.

# Render actual imported bytes through the original VertexLitGeneric branch.
objects = []
bpy.ops.mesh.primitive_plane_add(size=1)
template = bpy.context.object
material = bpy.data.materials.new('Shared VHV surface')
vertex.build_vertex_material(material, parameters={'$color': '[0.5 1 0.25]'})
template.data.materials.append(material)
for index, encoded in enumerate((32, 64, 128, 255)):
    obj = template.copy()
    scene.collection.objects.link(obj)
    obj.location.x = index * 1.3
    obj['sbsp_prop_index'] = index
    obj[lighting.LIGHTING_KEY], obj[lighting.RAW_KEY] = lighting.add_vertex_lighting(
        obj.data, bytes((encoded, encoded, encoded, 255)) * 4, instance=index)
    props.set_prop_preview(obj, 'GAME')
    objects.append((obj, encoded))
bpy.data.objects.remove(template, do_unlink=True)
assert len({obj.data for obj, _ in objects}) == 1
assert all(obj.material_slots[0].link == 'OBJECT' for obj, _ in objects)
scene.render.engine = 'CYCLES'; scene.cycles.device = 'CPU'; scene.cycles.samples = 1
scene.cycles.use_denoising = False; scene.cycles.use_adaptive_sampling = False
scene.render.resolution_x = 520; scene.render.resolution_y = 120; scene.render.resolution_percentage = 100
scene.render.image_settings.file_format = 'OPEN_EXR'; scene.render.image_settings.color_depth = '32'
bpy.ops.object.camera_add(location=(1.95, 0, 5))
camera = bpy.context.object; camera.data.type = 'ORTHO'; camera.data.ortho_scale = 5.2
scene.camera = camera
bpy.context.view_layer.update()
with tempfile.TemporaryDirectory(dir=ROOT) as directory:
    scene.render.filepath = str(Path(directory) / 'vhv.exr')
    bpy.ops.render.render(write_still=True)
    rendered = bpy.data.images.load(scene.render.filepath, check_existing=False)
    pixels = rendered.pixels[:]; width, height = rendered.size
    for obj, encoded in objects:
        uv = world_to_camera_view(scene, camera, obj.location)
        offset = (int(uv.y*height)*width + int(uv.x*width))*4
        actual = pixels[offset:offset+3]
        value = (2 * encoded / 255) ** 2.2
        target = (0.5*value, value, 0.25*value)
        assert max(abs(a-b) for a, b in zip(actual, target)) < 1e-4, (encoded, actual, target)
    bpy.data.images.remove(rendered)
    # A scene saved by the old importer repairs itself on load, even if not viewed yet.
    legacy(mesh)
    mesh.use_fake_user = True
    path = str(Path(directory) / 'old_vhv.blend')
    bpy.ops.wm.save_as_mainfile(filepath=path)
    bpy.ops.wm.open_mainfile(filepath=path)
    restored = bpy.data.meshes['all VHV bytes']
    assert restored['sbsp_prop_lighting_schema'] == lighting.SCHEMA
    np.testing.assert_allclose(read(restored.color_attributes[lighting.LIGHTING_ATTRIBUTE]), expected, rtol=2e-6)
    np.testing.assert_array_equal(read(restored.color_attributes[vertex.BAKED_ATTRIBUTE]), baked_before)
lighting.unregister()
assert not any(getattr(h, 'sbsp_vertex_lighting_handler', False) for h in bpy.app.handlers.load_post)
print('SOURCE_BSP_VHV_LIGHTING_CONVERSION_OK')
